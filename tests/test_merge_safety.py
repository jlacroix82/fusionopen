"""Merges into the user's checkout: conflicts, protected files and a project that moved."""
import os
import subprocess
import sys

import pytest

from fusionopen import audit, config, engine, ledger, policy, readiness, worktree
from fusionopen.cli import main
from fusionopen.orchestrator import Plan

from .conftest import write_config


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, **files):
    for name, body in files.items():
        (repo / name).write_text(body, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "owner change")


@pytest.fixture
def run(fo_home, repo, tmp_path):
    """Run one worker whose edits are the given Python source, in a project with these settings."""
    def go(body, test="", auto=False):
        script = tmp_path / "agent.py"
        script.write_text("import os, pathlib, subprocess\nREPO = " + repr(str(repo)) + "\n" + body, encoding="utf-8")
        write_config(fo_home, {"w": {"type": "cli", "command": [sys.executable, str(script)], "enabled": True}})
        main(["project", "add", str(repo), "--name", "demo", *(["--test", test] if test else []),
              *(["--auto-merge"] if auto else [])])
        cfg = config.load()
        return cfg, engine.execute(cfg, Plan("code", "single", ["w"], "standard", "rules"),
                                   cfg.projects["demo"], "edit")
    return go


# An owner commit that lands in the real checkout while the agent is still working.
MEANWHILE = ("pathlib.Path(REPO, {name!r}).write_text({text!r}, encoding='utf-8')\n"
             "subprocess.run(['git', '-C', REPO, 'add', '-A'], check=True)\n"
             "subprocess.run(['git', '-C', REPO, 'commit', '-qm', 'meanwhile'], check=True)\n")
PASS = f'"{sys.executable}" -c "pass"'


def assert_untouched(repo, head):
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == ""
    assert "<<<<<<<" not in (repo / "app.txt").read_text()


def test_conflicting_accept_leaves_checkout_and_run_alone(run, repo):
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')")
    commit(repo, **{"app.txt": "owner\n"})
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(RuntimeError, match="(?s)left as it was.*CONFLICT.*app.txt"):
        engine.accept(cfg, out.run_id)
    assert_untouched(repo, head)
    assert [r["id"] for r in ledger.inbox()] == [out.run_id]


def test_failed_merge_keeps_unrelated_uncommitted_edits(run, repo):
    commit(repo, **{"notes.txt": "a\n"})
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')")
    commit(repo, **{"app.txt": "owner\n"})
    (repo / "notes.txt").write_text("still editing\n")
    with pytest.raises(RuntimeError):
        engine.accept(cfg, out.run_id)
    assert (repo / "notes.txt").read_text() == "still editing\n"
    assert (repo / "app.txt").read_text() == "owner\n"


def test_accept_never_aborts_the_owners_own_merge(run, repo):
    cfg, out = run("pathlib.Path('new.txt').write_text('agent\\n')")
    git(repo, "checkout", "-qb", "side")
    commit(repo, **{"app.txt": "side\n"})
    git(repo, "checkout", "-q", "main")
    commit(repo, **{"app.txt": "main\n"})
    subprocess.run(["git", "-C", str(repo), "merge", "side"], capture_output=True)
    with pytest.raises(RuntimeError, match="middle of another merge"):
        engine.accept(cfg, out.run_id)
    assert git(repo, "rev-parse", "MERGE_HEAD") == git(repo, "rev-parse", "side")


def test_accept_works_without_a_git_identity(run, repo, monkeypatch, tmp_path):
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')")
    for key in ("user.name", "user.email"):
        git(repo, "config", "--unset", key)
    git(repo, "config", "user.useConfigOnly", "true")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    engine.accept(cfg, out.run_id)
    assert git(repo, "log", "-1", "--format=%an") == "FusionOpen"


def test_auto_merge_conflict_stays_in_inbox(run, repo):
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')\n"
                   + MEANWHILE.format(name="app.txt", text="owner\n"), test=PASS, auto=True)
    assert out.status == "ready" and "not auto-merged" in out.summary and "CONFLICT" in out.summary
    assert [r["id"] for r in ledger.inbox()] == [out.run_id]
    assert_untouched(repo, git(repo, "rev-parse", "HEAD"))
    assert git(repo, "branch", "--list", "fo/*").count("fo/") == 1  # no scratch branch left behind


@pytest.mark.parametrize("owner,status", [("Y = 2\n", "ready"), ("Y = 0\n", "merged")])
def test_auto_merge_tests_combined_code_when_project_moved(run, repo, owner, status):
    commit(repo, **{"a.py": "X = 1\n", "b.py": "Y = 1\n", "check.py": "from a import X\nfrom b import Y\nassert X + Y < 4\n"})
    cfg, out = run("pathlib.Path('a.py').write_text('X = 2\\n')\n"
                   + MEANWHILE.format(name="b.py", text=owner), test=f'"{sys.executable}" -B check.py', auto=True)
    assert out.status == status
    assert (repo / "a.py").read_text() == ("X = 2\n" if status == "merged" else "X = 1\n")
    tested = [r for r in audit.tail(run_id=out.run_id) if r["event"] == "combined_tests"]
    assert [r["passed"] for r in tested] == [status == "merged"]


def test_auto_merge_gives_up_if_project_keeps_moving(run, repo, monkeypatch):
    def moved(*a, **k):
        raise worktree.HeadMoved("moved")
    monkeypatch.setattr(worktree, "merge", moved)
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')", test=PASS, auto=True)
    assert out.status == "ready" and "kept changing" in out.summary


def test_merge_refuses_a_moved_head(run, repo):
    cfg, out = run("pathlib.Path('new.txt').write_text('agent\\n')")
    old = git(repo, "rev-parse", "HEAD")
    commit(repo, **{"app.txt": "owner\n"})
    with pytest.raises(worktree.HeadMoved):
        worktree.merge(cfg.projects["demo"], out.branch, expect=old)
    assert not (repo / "new.txt").exists()


@pytest.mark.parametrize("before,body,hit", [
    (".env", "os.rename('.env', 'settings.txt')", ".env"),
    ("settings.txt", "os.rename('settings.txt', '.env')", ".env"),
    ("secrets/prod.json", "open('secrets/prod.json', 'a').write('x')", "secrets/prod.json"),
    ("app/secrets/prod.json", "os.rename('app/secrets/prod.json', 'prod.json')", "app/secrets/prod.json"),
    ("cl\u00e9.key", "open('cl\\u00e9.key', 'a').write('x')", "cl\u00e9.key"),
    ("Secrets/Prod.PEM", "open('Secrets/Prod.PEM', 'a').write('x')", "Secrets/Prod.PEM"),
    (".github/workflows/ci.yml", "os.remove('.github/workflows/ci.yml')", ".github/workflows/ci.yml"),
])
def test_protected_files_block_auto_merge(run, repo, before, body, hit):
    path = repo / before
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("value = 1\n" * 5, encoding="utf-8")
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-qm", "seed")
    head = git(repo, "rev-parse", "HEAD")
    cfg, out = run(body, test=PASS, auto=True)
    assert out.status == "blocked" and hit in out.summary
    assert git(repo, "rev-parse", "HEAD") == head


def test_newly_approved_protection_blocks_pending_rename(run, repo):
    cfg, out = run("os.rename('app.txt', 'moved.txt')")
    assert out.status == "ready"
    head = git(repo, "rev-parse", "HEAD")
    answers = {"protected": ["APP.TXT"]}
    preview = readiness.preview("demo", answers)
    readiness.apply("demo", preview["approval"], answers)

    with pytest.raises(RuntimeError, match="project protections"):
        engine.accept(cfg, out.run_id)
    assert git(repo, "rev-parse", "HEAD") == head
    assert (repo / "app.txt").is_file() and not (repo / "moved.txt").exists()
    assert ledger.get_run(out.run_id)["status"] == "ready"


def test_moving_a_folder_is_not_a_mass_deletion(run, repo):
    (repo / "old").mkdir()
    for i in range(40):
        (repo / "old" / f"{i}.txt").write_text(f"file {i}\n" * 9)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    cfg, out = run("os.rename('old', 'new')")
    s = policy.stats(cfg.projects["demo"], out.branch)
    assert out.status == "ready" and not s.deleted and s.changed_lines == 0 and len(s.files) == 80


def test_unreadable_diff_is_an_error_not_an_empty_diff(run):
    cfg, out = run("pathlib.Path('app.txt').write_text('agent\\n')")
    with pytest.raises(RuntimeError, match="merge-base"):
        policy.check_floors(cfg, cfg.projects["demo"], "no-such-branch")

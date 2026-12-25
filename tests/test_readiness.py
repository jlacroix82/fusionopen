"""Project discovery and guidance use disposable registrations, no real agents."""
import json
import subprocess
import threading
import urllib.error
import urllib.request

import pytest
import yaml

from fusionopen import cli, config, dashboard, engine, policy, project_guide as guide, readiness, scope, studio_work


@pytest.fixture()
def project(fo_home, repo):
    obj = config.Project("demo", repo, test="private-test-command")
    config.save_projects({"demo": obj})
    return obj


def approve(**answers):
    plan = readiness.preview("demo", answers)
    return readiness.apply("demo", plan["approval"], answers)


def test_discovery_is_read_only_and_private(project, monkeypatch):
    root = project.path
    (root / "project.godot").write_text("fake metadata")
    (root / "ship.gd").touch()
    (root / "package.json").write_text('{"scripts":{"test":"sensitive"},"dependencies":{"react":"*"}}')
    (root / ".env").write_text("sensitive")
    (root / ".claude").mkdir()
    (root / ".claude/settings.json").write_text("sensitive")
    (root / "node_modules").mkdir()
    (root / "node_modules/go.mod").touch()
    (root / "AGENTS.md").write_bytes(b"sensitive" * 1000)
    (root / "CLAUDE.md").write_text("Owner notes")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("execution during scan"))
    audit = readiness.audit("demo")
    assert audit["state"] == "unconfigured" and "approval" not in audit
    assert audit["languages"] == {"GDScript": 1}
    assert audit["manifests"] == ["package.json", "project.godot"]
    assert audit["frameworks"] == ["Godot", "Node.js + React"]
    assert audit["settings"] == [".claude/settings.json"]
    assert "npm test" in audit["answers"]["verify"]
    assert any("differ" in gap for gap in audit["gaps"])
    assert any("Long instructions" in gap for gap in audit["gaps"])
    preview = readiness.preview("demo")
    assert all(x not in json.dumps(preview) for x in ["private-test-command", "sensitive", "Owner notes"])
    assert not (root / ".fusionopen").exists() and not guide.receipt_path(project).exists()
    assert guide.context(project) is None
    assert not (root / ".claude/rules").exists()
    with pytest.raises(ValueError, match="registered"):
        readiness.audit(str(root))


def test_approval_is_bound_to_project_inputs_and_files(project, tmp_path):
    root = project.path
    token = readiness.preview("demo")["approval"]
    with pytest.raises(ValueError, match="stale"):
        readiness.apply("demo", token, {"platform": "Mobile"})
    config.save_projects({"demo": project, "alias": config.Project("alias", root, test=project.test)})
    with pytest.raises(ValueError, match="stale"):
        readiness.apply("alias", token)
    (root / "Cargo.toml").touch()
    with pytest.raises(ValueError, match="stale"):
        readiness.apply("demo", token)
    token = readiness.preview("demo")["approval"]
    (root / "AGENTS.md").touch()
    with pytest.raises(ValueError, match="stale"):
        readiness.apply("demo", token)
    assert not guide.receipt_path(project).exists()
    assert not (root / ".fusionopen").exists()


def test_portable_profile_still_requires_local_review(project, capsys, monkeypatch, tmp_path):
    approve(platform="Linux")
    monkeypatch.setenv("FUSIONOPEN_HOME", str(tmp_path / "second"))
    config.init_home()
    config.save_projects({"demo": project})
    assert not guide.context(project)
    args = ["demo", "--answers", str(project.path / ".fusionopen/project.yaml")]
    cli.main(["readiness", "preview", *args])
    token = json.loads(capsys.readouterr().out)["approval"]
    assert token and not guide.context(project)
    cli.main(["readiness", "apply", *args, "--approve", token])
    assert not json.loads(capsys.readouterr().out)["written"]
    assert guide.context(project)["platform"] == "Linux"


def test_in_place_edits_held_after_approval(project):
    from fusionopen.orchestrator import Plan
    project.isolation = "none"
    config.save_projects({"demo": project})
    approve()
    out = engine.execute(config.load(), Plan("edit", "sequential", [], "low", "rules"), project, "Edit")
    assert out.status == "failed" and "isolation" in out.summary


def test_refresh_idempotence_and_manual_edits(project):
    root = project.path
    (root / "AGENTS.md").write_bytes(b"owner\r\n")
    (root / "CLAUDE.md").write_bytes(b"owner")
    assert len(approve(purpose="New brief")["written"]) == 7
    assert (root / "AGENTS.md").read_bytes() == b"owner\r\n"
    assert (root / "CLAUDE.md").read_bytes() == b"owner"
    assert readiness.audit("demo")["state"] == "current"
    assert not approve()["written"]
    (root / "pyproject.toml").touch()
    assert readiness.audit("demo")["state"] == "drift"
    assert not approve()["written"]
    assert approve(verify="Review test results")["written"] == [
        ".fusionopen/project.yaml", ".fusionopen/verification.yaml"]
    assert config.load_projects()["demo"].test == "private-test-command"
    file = root / ".fusionopen/project.yaml"
    assert yaml.safe_load(file.read_bytes())["purpose"] == "New brief"
    file.write_bytes(b"untrusted")
    assert readiness.audit("demo")["state"] == "blocked"
    assert not readiness.preview("demo")["approval"]
    with pytest.raises(ValueError):
        readiness.apply("demo", None)
    assert guide.context(project)["purpose"] == "New brief"
    assert file.read_bytes() == b"untrusted"


def test_link_and_oversized_targets_never_written(project, tmp_path):
    root = project.path
    (root / "AGENTS.md").write_bytes(b"a" * 65537)
    assert readiness.audit("demo")["conflicts"] == ["AGENTS.md"]
    target = tmp_path / "elsewhere"
    target.mkdir()
    try:
        (root / ".fusionopen").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    assert ".fusionopen/project.yaml" in readiness.audit("demo")["conflicts"]
    assert not list(target.iterdir())


@pytest.mark.parametrize("answers", [
    {"platform": "a\nb"}, {"protected": ["../keys"]}, {"rules": {"/etc/**": "x"}},
    {"verify": " "}, {"allow_shell": True}, {"protected": "*.cpp"}, {"rules": ["x"]},
])
def test_invalid_questionnaire(project, answers):
    with pytest.raises(ValueError):
        readiness.preview("demo", answers)


def test_publication_failure_restores_files(project, monkeypatch):
    approve(purpose="Old")
    path = project.path / ".fusionopen/project.yaml"
    old = path.read_bytes()
    replace = guide._replace

    def fail(file, *args):
        if file.name == "CLAUDE.md":
            raise OSError("no space")
        replace(file, *args)

    monkeypatch.setattr(guide, "_replace", fail)
    with pytest.raises(OSError, match="no space"):
        approve(purpose="New")
    assert path.read_bytes() == old
    assert readiness.audit("demo")["state"] == "current"
    assert guide.context(project)["purpose"] == "Old"


def test_scoping_in_engine_studio_and_cli(project, monkeypatch, capsys):
    from fusionopen.orchestrator import Plan
    approve(purpose="Demo", rules={"ui/**": "Compare captures", "api/**": "Check schemas"})
    cli.main(["readiness", "context", "demo", "--file", "ui/menu.gd", "--agent", "hermes"])
    context = json.loads(capsys.readouterr().out)
    assert context["rules"] == {"ui/**": "Compare captures"} and context["agent"] == "hermes"
    assert all(guide.context(project, agent=name)["handoff"] for name in guide.AGENTS)
    with pytest.raises(ValueError):
        guide.context(project, ["../escape"])
    monkeypatch.setattr(engine, "_readonly", lambda cfg, plan, p, task, rid: task)
    prompt = engine.execute(config.load(), Plan("ask", "sequential", [], "low", "rules"), project, "Explain")
    assert "Demo" in prompt and "Compare captures" not in prompt
    monkeypatch.setattr(studio_work, "_context", lambda *args: {})
    monkeypatch.setattr(studio_work, "_discover", lambda *args: args[-1])
    data = studio_work._attempt(None, project, {}, {"deadline": 1e12, "gate": None},
                                {"role": "scout", "worker": "demo"}, {"files": ["api/f.py"]})
    assert data["project_guide"]["rules"] == {"api/**": "Check schemas"}


def test_additive_protections_cover_rename_and_existing_policy(project):
    cfg = config.load()
    approve(protected=["private/**"])
    for path in ["private/source.txt", ".env", ".fusionopen/project.yaml", "AGENTS.md"]:
        with pytest.raises(ValueError, match="protected"):
            scope.authorize(cfg, project, [path])
    assert scope.authorize(cfg, project, ["src/ui.py"]) == ["src/ui.py"]
    def git(*args):
        subprocess.run(["git", "-C", str(project.path), *args], check=True)
    git("switch", "-c", "change")
    (project.path / "private").mkdir()
    git("mv", "app.txt", "private/source.txt")
    git("commit", "-m", "rename")
    git("switch", "main")
    assert "private/source.txt" in policy.check_floors(cfg, project, "change")[0]


def test_lessons_are_optional_and_advisory(project, monkeypatch):
    from fusionopen import learning
    monkeypatch.setattr(learning, "recall", lambda name: dict(
        report="verified", comparable=7,
        lessons=[dict(metric="time", direction="max", limit=16, unit="ms", regressions=3), dict(regressions=0)]))
    assert readiness.suggestions("demo")["suggestions"] == ["Check time (max 16 ms) after 3 measured regressions."]
    assert guide.context(project) is None


def test_owner_dashboard_and_mcp(project):
    from fusionopen import mcp_server
    assert "approval" not in mcp_server.project_readiness("demo")
    assert mcp_server.project_context("demo")["guidance"] is None
    with dashboard.make_server(0) as srv:
        url = f"http://127.0.0.1:{srv.server_port}"
        def post(action, token=dashboard.TOKEN, **kw):
            body = json.dumps(dict(project="demo", **kw)).encode()
            req = urllib.request.Request(url+"/api/readiness/"+action, data=body,
                                         headers={"x-fusionopen-token": token})
            with urllib.request.urlopen(req, timeout=10) as response:
                return json.load(response)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(url+"/readiness.js") as response:
                assert b"rd-apply" in response.read()
            with pytest.raises(urllib.error.HTTPError) as exc:
                post("audit", "wrong")
            assert exc.value.code == 403
            approval = post("preview")["approval"]
            assert post("apply", approval=approval)["written"]
            assert post("audit")["state"] == "current"
        finally:
            srv.shutdown()
            thread.join(5)
    assert mcp_server.project_context("demo")["guidance"]["agent"] == "hermes"

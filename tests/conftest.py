import subprocess
import sys
import textwrap

import pytest
import yaml

from fusionopen import config


@pytest.fixture
def fo_home(tmp_path, monkeypatch):
    h = tmp_path / "fohome"
    monkeypatch.setenv("FUSIONOPEN_HOME", str(h))
    config.init_home()
    return h


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(r), *args], check=True)
    (r / "app.txt").write_text("hello\n")
    subprocess.run(["git", "-C", str(r), "add", "."], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)
    return r


@pytest.fixture
def fake_agents(tmp_path):
    """Scripts standing in for agent CLIs: one edits a file, one does nothing, one hits a limit."""
    d = tmp_path / "bin"
    d.mkdir()
    scripts = {
        "edit": "open('app.txt','a').write('edited\\n'); print('done editing')",
        "noop": "print('nothing to do')",
        "limit": "import sys; print('Error: usage limit reached, try again in 3h', file=sys.stderr); sys.exit(1)",
        "answer": "import sys; print('answer: ' + sys.argv[-1][:20])",
    }
    paths = {}
    for name, body in scripts.items():
        p = d / f"{name}.py"
        p.write_text(textwrap.dedent(body))
        paths[name] = [sys.executable, str(p)]
    return paths


def write_config(home, workers, rules=None, extra=None):
    raw = yaml.safe_load((home / "config.yaml").read_text())
    raw["workers"] = workers
    if rules is not None:
        raw["rules"] = rules
    raw.update(extra or {})
    (home / "config.yaml").write_text(yaml.safe_dump(raw))

import json
import time

import pytest
from PIL import Image

from fusionopen import artifacts, companion as c, config, ledger, team
from fusionopen.cli import main


@pytest.fixture(autouse=True)
def projects(fo_home, tmp_path):
    from fusionopen import features
    features.change("media_sharing", True)
    config.save_projects({p: config.Project(p, tmp_path / p, isolation="none") for p in ("Demo", "Other")})


def browser(*scopes, project="Demo"):
    return c.login(c.issue(project, "tablet", "browser", scopes)["key"])[0]


@pytest.mark.parametrize("client,scopes,hours", [
    ("mcp", ["review"], 24), ("browser", ["admin"], 1), ("worker", [], 1),
    ("mcp", [], True), ("mcp", [], 0), ("browser", [], 721), ("browser", "media", 1)])
def test_invalid_permissions(client, scopes, hours):
    with pytest.raises(ValueError):
        c.issue("Demo", "test", client, scopes, hours)


def test_owner_key_file_is_private(tmp_path, capsys):
    key = tmp_path / "device.txt"
    args = ["companion", "issue", "Demo", "Phone", "--client", "mcp", "--file", str(key)]
    main(args)
    token = key.read_text()
    assert len(token) == 43
    out = capsys.readouterr().out
    assert token not in out
    with pytest.raises(SystemExit):
        main(args)
    assert key.read_text() == token
    main(["companion", "list", "Demo"])
    public = capsys.readouterr().out
    assert token not in public and c._digest(token) not in public
    assert token.encode() not in (config.home() / "ledger.sqlite").read_bytes()
    assert len(json.loads(public)["keys"]) == 1
    assert c.mcp_report(token, "status")["project"] == "Demo"
    main(["companion", "revoke", "Demo", json.loads(out)["id"]])
    with pytest.raises(PermissionError):
        c.mcp_report(token, "status")


def test_credentials_are_distinct_and_bounded():
    a = c.issue("Demo", "client", "browser", ["usage"])
    sid, age = c.login(a["key"])
    assert len(sid) == 43 and 0 < age <= 28800
    assert sid != a["key"] and "usage" in c.read(sid)
    for token in (a["key"], "", None):
        with pytest.raises(PermissionError):
            c.read(token)
    with pytest.raises(PermissionError):
        c.mcp_report(sid, "status")
    sid2, _ = c.login(a["key"])
    with pytest.raises(PermissionError):
        c.read(sid)
    c.logout(sid2)
    with pytest.raises(PermissionError):
        c.read(sid2)
    sid3, _ = c.login(a["key"])
    with ledger.db() as db:
        db.execute("update companion_keys set expires=0")
    with pytest.raises(PermissionError):
        c.read(sid3)
    with pytest.raises(PermissionError):
        c.login(a["key"])


def test_grants_do_not_follow_reassigned_paths(tmp_path):
    sid = browser("usage")
    config.save_projects({"Demo": config.Project("Demo", tmp_path / "different")})
    with pytest.raises(PermissionError):
        c.read(sid)
    config.save_projects({})
    with pytest.raises(PermissionError):
        c.read(sid)


def _result(project="Demo", parent=None):
    rid = team.draft(project, "probe", "Owner-only test input", "criteria")
    with ledger.db(write=True) as db:
        r = team._request(db, rid)
        team._transition(db, r, "review", evidence="worker <img src=x> report", parent=parent)
    return rid


def test_reports_project_scope_and_redaction():
    for p in ("Demo", "Other"):
        rid = ledger.new_run(p, "private task", "standard", "single", "test")
        ledger.update_run(rid, finished=time.time(), summary="private result", status="answered")
        _result(p)
    g = c.issue("Demo", "test", "mcp", ["usage"])
    view = c.mcp_report(g["key"], "status")
    assert view["reviews"] == 1 and len(view["recent"]) == 1
    for marker in ("Other", "private", "Owner-only", "criteria", "<img", "worker", g["key"]):
        assert marker not in json.dumps(view)
    assert "pending" not in c.read(browser())
    for scope in ("media", "review", "admin"):
        with pytest.raises(PermissionError):
            c.mcp_report(g["key"], scope)


@pytest.mark.parametrize("action,expected", [("accept", "complete"), ("decline", "declined")])
def test_atomic_review_stale_replay_and_parent_denied(action, expected):
    sid = browser("review")
    rid = _result()
    other = _result("Other")
    child = _result(parent=rid)
    pending = c.read(sid)["pending"]
    assert [r["id"] for r in pending] == [rid]
    version = pending[0]["version"]
    with pytest.raises(PermissionError):
        c.decide(browser(), rid, version, action)
    for request, choice in ((child, action), (other, action), (rid, "release"), (rid, "confirm-retry")):
        with pytest.raises(ValueError):
            c.decide(sid, request, version, choice)
    with ledger.db(write=True) as db:
        db.execute("update handoffs set evidence='modified' where id=?", (rid,))
    with pytest.raises(ValueError):
        c.decide(sid, rid, version, action)
    version = c.read(sid)["pending"][0]["version"]
    assert c.decide(sid, rid, version, action)["state"] == expected
    assert team.read(rid)["state"] == expected
    with pytest.raises(ValueError):
        c.decide(sid, rid, version, action)
    assert c.read(sid)["pending"] == []
    assert c.owner("Demo")["events"][0]["target"] == rid
    assert team.read(other)["state"] == team.read(child)["state"] == "review"
    assert team.events("Demo")[-1]["kind"] == "handoff." + expected


def test_explicit_publication_tampering_and_revocation(tmp_path):
    path = tmp_path / "private-name.png"
    Image.new("RGB", (10, 10)).save(path)
    sid = browser("media")
    for kind in ("asset", "build", "checkpoint"):
        with pytest.raises(ValueError):
            c.publish("Demo", artifacts.add("Demo", path, kind), "Hidden")
    aid = artifacts.add("Demo", path, "evidence")
    assert c.read(sid)["media"] == []
    with pytest.raises(ValueError):
        c.publish("Other", aid, "Unrelated")
    mid = c.publish("Demo", aid, "Shared still")["id"]
    assert "private-name" not in json.dumps(c.read(sid))
    assert c.capture(sid, mid)[1] == "image/png"
    with pytest.raises(PermissionError):
        c.capture(browser(), mid)
    with pytest.raises(ValueError):
        c.capture(browser("media", project="Other"), mid)
    with pytest.raises(ValueError):
        c.withdraw("Other", mid)
    with ledger.db() as db:
        stored = artifacts._blob(artifacts._root(db), artifacts.lookup(db, aid, "Demo")["digest"])
    stored.write_bytes(b"!" + stored.read_bytes()[1:])
    with pytest.raises(ValueError, match="verification"):
        c.capture(sid, mid)
    c.withdraw("Demo", mid)
    assert c.read(sid)["media"] == []


def test_no_extension_based_media_trust(tmp_path):
    path = tmp_path / "fake.mp4"
    path.write_bytes(b"<html>Not for preview</html>")
    with pytest.raises(ValueError):
        c.publish("Demo", artifacts.add("Demo", path, "evidence"), "Not a movie")

@pytest.mark.parametrize("scope", ["choices", "chat", "control", "directions"])
def test_mobile_scopes_exclude_mcp(scope):
    with pytest.raises(ValueError):
        c.issue("Demo", "api", "mcp", [scope])


def test_phone_frame_note_has_project_and_grant_boundary(tmp_path):
    from fusionopen import mobile
    path = tmp_path / "private-name.png"
    Image.new("RGB", (40, 24)).save(path)
    mid = c.publish("Demo", artifacts.add("Demo", path, "evidence"), "Harbor")["id"]
    sid = browser("directions", "media")
    data = dict(op="note", message="Reduce glare", nonce="first",
                anchor=dict(media=mid, ms=0, box=[100, 100, 9000, 8000]))
    with pytest.raises(PermissionError):
        mobile.act(browser("media"), data)
    with pytest.raises(PermissionError):
        mobile.act(browser("directions"), data)
    with pytest.raises(ValueError):
        mobile.act(browser("directions", "media", project="Other"), data)
    for patch in (dict(ms=1), dict(box=[1, 2, 3, 2]), dict(box=[0, 0, 1, 10001]), dict(file="path")):
        with pytest.raises(ValueError):
            mobile.act(sid, data | {"anchor": data["anchor"] | patch})
    saved = mobile.act(sid, data)
    assert mobile.act(sid, data) == saved
    assert len(mobile.inbox("Demo")) == 1
    assert mobile.frame("Demo", saved["id"]).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        mobile.frame("Other", saved["id"])
    assert not c.read(browser("directions"))["studio"]["messages"]
    assert "studio" not in c.read(browser())
    assert "private-name" not in json.dumps(mobile.inbox("Demo"))
    with pytest.raises(ValueError):
        mobile.reply("Other", saved["id"], "leak")
    mobile.reply("Demo", saved["id"], "Logged")
    assert not mobile.inbox("Demo")
    assert c.read(sid)["studio"]["messages"][0]["reply"] == "Logged"
    c.withdraw("Demo", mid)
    with pytest.raises(ValueError):
        mobile.act(sid, data | {"nonce": "next"})

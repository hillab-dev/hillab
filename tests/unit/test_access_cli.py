"""``hillab access`` (decision 0043): the access file from the command line, with no daemon."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import insert
from typer.testing import CliRunner

from hillab.cli import app
from hillab.home import Home
from hillab.service.auth import access_cli, transfer
from hillab.service.auth.access import AccessFile, Grant, Suspension, put_grant

pytestmark = pytest.mark.plugin("auth")

AUTH = """\
api: {{ listen: "127.0.0.1:8470" }}
auth:
  public_url: https://hl.example.net
  admins: {admins}
  providers:
    - name: github
      kind: github
      client_id: x
      client_secret: env:HL_S
      allow: {{ orgs: [acme] }}
    - name: corp
      kind: oidc
      issuer: https://login.example.com
      client_id: x
      client_secret: env:HL_S
      allow: {{ groups: [fw] }}
"""
PLACES = """\
repos:
  - url: https://github.com/acme/fw
  - url: https://github.com/acme/boot
labs:
  - id: bench
"""
OLD = """\
repos:
  - url: https://github.com/acme/fw
    # who may do what
    roles:
      maintainer: [github:alice, "github:@acme/leads"]
      viewer:
        - "*"   # everyone
        - github:Alice

    policy: { self_approve: true }
  - { url: https://github.com/acme/boot, roles: { developer: [github:bob] } }
labs:
  - admins: [github:carol]
    id: bench
  - id: spare
    admins: []
"""


@pytest.fixture
def h(tmp_path) -> Home:
    home = Home.resolve(tmp_path / "home").ensure()
    config(home)
    return home


def config(home: Home, places: str = PLACES, admins: str = "[github:root]") -> None:
    home.config_path.write_text(AUTH.format(admins=admins) + places)


def people(home: Home, *who: tuple[str, str]) -> None:
    """People who have logged in: (id, login) at GitHub."""
    from hillab.records.index import Index
    from hillab.service.auth.people import person_t

    idx = Index(home.index_location)
    with idx.engine.begin() as c:
        for i, login in who:
            c.execute(
                insert(person_t).values(
                    id=f"github:id/{i}",
                    provider="github",
                    subject=i,
                    login=login,
                    groups='[["acme/ops", "77"]]',
                    first_login_at=1.0,
                    last_login_at=1.0,
                )
            )
    idx.engine.dispose()


def hil(home: Home, *args: str, code: int = 0, input: str | None = None) -> str:
    cmd = ["access", args[0], "--home", str(home.root), *args[1:]]
    r = CliRunner().invoke(app, cmd, input=input)
    assert r.exit_code == code, r.output
    return r.output


def grants(home: Home) -> set[tuple[str, str, str]]:
    return {(g.subject, g.role, g.place[1]) for g in AccessFile.at(home).read().grants}


def events(home: Home) -> list[dict]:
    out = []
    for p in sorted(home.audit.glob("*.jsonl")):
        out += [json.loads(x) for x in p.read_text().splitlines()]
    return [e for e in out if e["kind"].startswith("access.")]


@pytest.fixture
def no_audit(monkeypatch):
    """The audit log can't be written."""
    from hillab import audit, plugins

    class Down:
        def write(self, event, required):
            if required:
                raise audit.AuditUnavailable("disk full")

    monkeypatch.setattr(plugins, "offline_audit_sink", lambda home: Down())


# ------------------------------------------------------------------ grant and revoke
def test_grant_replace_and_revoke_with_no_daemon(h):
    assert "first account that logs in as github:alice" in hil(
        h, "grant", "github:alice", "viewer", "--project", "fw"
    )
    assert "(was viewer)" in hil(h, "grant", "github:Alice", "maintainer", "--project", "fw")
    hil(h, "grant", "github:alice", "lab-admin", "--lab", "bench")
    assert grants(h) == {
        ("github:Alice", "maintainer", "fw"),
        ("github:alice", "lab-admin", "bench"),
    }
    # two roles: it asks which, and takes neither
    assert "more than one role" in hil(h, "revoke", "github:alice", code=2)
    assert len(grants(h)) == 2
    hil(h, "revoke", "github:alice", "--project", "fw")
    gid = AccessFile.at(h).read().grants[0].id
    hil(h, "revoke", gid)
    assert grants(h) == set()
    hil(h, "revoke", gid, code=1)
    assert [e["kind"] for e in events(h)] == ["access.granted"] * 3 + ["access.removed"] * 2
    assert events(h)[1]["details"]["replaces"] == "viewer"


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["github:a", "boss"], "no role"),
        (["github:a", "viewer"], "give --project"),
        (["github:a", "viewer", "--project", "fw", "--lab", "bench"], "not --lab"),
        (["github:a", "lab-admin", "--project", "fw"], "give --lab"),
        (["github:a", "admin", "--project", "fw"], "leave out"),
        (["github:a", "viewer", "--project", "fwx"], "no project 'fwx'"),
        (["github:a", "lab-admin", "--lab", "nope"], "no lab 'nope'"),
        (["gitlab:a", "viewer", "--project", "fw"], "not one of auth.providers"),
        (["corp:a", "viewer", "--project", "fw"], "isn't stable"),
        (["a@acme.com", "admin"], "never match on email"),
        (["*", "developer", "--project", "fw"], "only be a viewer"),
        (["*", "admin"], "only be a viewer"),
    ],
)
def test_a_wrong_grant_is_refused(h, args, why):
    assert why in hil(h, "grant", *args, code=2)
    assert not AccessFile.at(h).path.exists() and events(h) == []


def test_someone_who_logged_in_is_granted_by_id_in_place_of_their_name(h):
    """An imported grant names them by login: lowering their role must not leave it there."""
    hil(h, "grant", "github:alice", "maintainer", "--project", "fw")
    people(h, ("1", "alice"))
    assert "(was maintainer)" in hil(h, "grant", "github:alice", "viewer", "--project", "fw")
    (g,) = AccessFile.at(h).read().grants
    assert (g.subject, g.role, g.label) == ("github:id/1", "viewer", "github:alice")
    assert "already" in hil(h, "grant", "github:alice", "viewer", "--project", "fw")
    assert len(events(h)) == 2
    hil(h, "revoke", "github:alice", "--project", "fw")
    assert grants(h) == set()


def test_a_name_two_accounts_had_needs_an_id(h):
    people(h, ("1", "alice"))
    h.auth.mkdir(exist_ok=True)
    (h.auth / "pins.json").write_text('{"github:alice": "9"}')  # she was someone else before
    for args in (["grant", "github:alice", "admin"], ["suspend", "github:alice"]):
        out = hil(h, *args, code=2)
        assert "github:id/1" in out and "github:id/9" in out
    assert grants(h) == set() and AccessFile.at(h).read().suspended == []


def test_a_grant_that_cant_be_recorded_isnt_made(h, no_audit, tmp_path):
    assert "nothing was changed" in hil(h, "grant", "github:a", "admin", code=1)
    f = tmp_path / "a.yaml"
    f.write_text("admins: [github:a]\nprojects: {}\nlabs: {}\n")
    hil(h, "apply", str(f), "--yes", code=1)
    config(h, OLD)
    hil(h, "import", code=1)
    assert grants(h) == set()


def test_taking_away_goes_ahead_unrecorded_and_says_so(h, no_audit, tmp_path):
    with AccessFile.at(h).change(config_admins=True) as d:
        for n in ("a", "b"):
            put_grant(d, Grant(subject=f"github:{n}", role="admin", by="x", by_id="x"))
    assert "isn't in the audit log" in hil(h, "revoke", "github:a", code=1)
    assert grants(h) == {("github:b", "admin", "")}
    assert "isn't in the audit log" in hil(h, "suspend", "github:id/5", code=1)
    assert AccessFile.at(h).read().suspension("github:id/5")
    # giving it back is a grant
    hil(h, "restore", "github:id/5", code=1)
    assert AccessFile.at(h).read().suspension("github:id/5")
    f = tmp_path / "none.yaml"
    f.write_text("admins: []\nprojects: {}\nlabs: {}\n")
    hil(h, "apply", str(f), "--yes", code=1)
    assert grants(h) == set()


def test_the_last_admin_stays(h, tmp_path):
    config(h, admins="[]")
    people(h, ("1", "alice"))
    hil(h, "grant", "github:alice", "admin")
    f = tmp_path / "none.yaml"
    f.write_text("admins: []\nprojects: { fw: { viewer: [github:zoe] } }\nlabs: {}\n")
    before = events(h)
    for args in (["revoke", "github:alice"], ["suspend", "github:alice"], ["apply", str(f), "-y"]):
        assert "no admin" in hil(h, *args, code=1)
    assert grants(h) == {("github:id/1", "admin", "")}
    assert events(h) == before, "nothing happened, so nothing is recorded"


def test_a_damaged_file_is_never_overwritten(h):
    f = AccessFile.at(h)
    f.path.parent.mkdir(exist_ok=True)
    f.path.write_text("{")
    for args in (["list"], ["grant", "github:a", "admin"], ["suspend", "github:id/1"], ["export"]):
        assert "can't be read" in hil(h, *args, code=1)
    assert f.path.read_text() == "{"


def test_no_home_is_made_by_a_typo(tmp_path):
    r = CliRunner().invoke(app, ["access", "list", "--home", str(tmp_path / "typo")])
    assert r.exit_code == 2 and not (tmp_path / "typo").exists()


@pytest.mark.posix_only
def test_root_doesnt_write_into_another_users_home(h, monkeypatch):
    import os

    if os.getuid() == 0:
        pytest.skip("runs as root")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert "belongs to user" in hil(h, "grant", "github:a", "admin", code=2)


# ------------------------------------------------------------------ suspend and restore
def test_suspend_and_restore(h):
    people(h, ("1", "alice"), ("2", "bob"))
    hil(h, "suspend", "github:Alice", "--reason", "left")
    (s,) = AccessFile.at(h).read().suspended
    assert (s.person_id, s.label, s.reason) == ("github:id/1", "github:alice", "left")
    assert "already suspended" in hil(h, "suspend", "github:id/1")
    out = hil(h, "list")
    assert "Suspended" in out and "github:alice (github:id/1)" in out and "left" in out
    assert "isn't suspended" in hil(h, "restore", "github:bob", code=1)
    hil(h, "restore", "github:alice")
    assert AccessFile.at(h).read().suspended == []
    assert [e["kind"] for e in events(h)] == ["access.suspended", "access.restored"]


@pytest.mark.parametrize("who", ["github:zoe", "github:@acme/ops", "*", "zoe", "nope:id/1"])
def test_suspending_needs_one_known_person(h, who):
    people(h, ("1", "alice"))
    hil(h, "suspend", who, code=2)
    assert AccessFile.at(h).read().suspended == []


@pytest.mark.parametrize("admins", ["[github:alice]", '["github:id/1"]', '["github:@acme/ops"]'])
def test_an_admin_in_config_cant_be_suspended(h, admins):
    config(h, admins=admins)
    people(h, ("1", "alice"))
    assert "admin in config.yaml" in hil(h, "suspend", "github:id/1", code=1)
    assert AccessFile.at(h).read().suspended == []


def test_anyone_who_logged_in_can_be_suspended_by_id(h):
    """Even with an id that isn't a subject a role could name (it has an @)."""
    people(h, ("a@b", "alice"))
    hil(h, "suspend", "github:id/a@b")
    hil(h, "restore", "github:id/a@b")


def test_suspending_by_id_works_without_the_index(h, monkeypatch):
    monkeypatch.setenv("HILLAB_INDEX_URL", "postgresql+nodriver://nowhere/x")
    hil(h, "suspend", "github:id/1")
    assert "index can't be read" in hil(h, "suspend", "github:alice", code=2)


# ------------------------------------------------------------------ list
def test_list_filters_and_marks_what_config_no_longer_has(h):
    hil(h, "grant", "github:a", "viewer", "--project", "fw")
    hil(h, "grant", "github:b", "viewer", "--project", "boot")
    hil(h, "grant", "github:c", "admin")
    config(h, PLACES.replace("  - url: https://github.com/acme/boot\n", ""))
    data = json.loads(hil(h, "list", "--json"))["data"]
    assert {g["subject"]: g["known"] for g in data["grants"]} == {
        "github:a": True,
        "github:b": False,
        "github:c": True,
    }
    assert data["config_admins"] == [{"subject": "github:root", "path": "auth.admins[0]"}]
    fw = json.loads(hil(h, "list", "--project", "fw", "--json"))["data"]
    assert [g["subject"] for g in fw["grants"]] == ["github:c", "github:a"]
    assert "gives nothing" in hil(h, "list", "--project", "boot")
    hil(h, "list", "--project", "typo", code=2)


# ------------------------------------------------------------------ import
def test_import_copies_once_and_leaves_config_alone(h):
    config(h, OLD)
    before = h.config_path.read_bytes()
    with AccessFile.at(h).change(config_admins=True) as d:
        put_grant(
            d, Grant(subject="github:bob", role="maintainer", project="boot", by="x", by_id="x")
        )
    out = hil(h, "import", "--dry-run")
    assert "would add" in out and len(grants(h)) == 1 and events(h) == []
    out = hil(h, "import")
    assert "kept" in out and "higher than developer" in out
    want = {
        ("github:alice", "maintainer", "fw"),  # not also the viewer's github:Alice
        ("github:@acme/leads", "maintainer", "fw"),
        ("*", "viewer", "fw"),
        ("github:bob", "maintainer", "boot"),
        ("github:carol", "lab-admin", "bench"),
    }
    assert grants(h) == want
    assert {g.via for g in AccessFile.at(h).read().grants} == {"manual", "import"}
    assert [e["kind"] for e in events(h)] == ["access.imported"]
    raw = AccessFile.at(h).path.read_bytes()
    again = hil(h, "import")
    assert "already" in again and "roles:" in again, "the lines still have to go"
    assert AccessFile.at(h).path.read_bytes() == raw and len(events(h)) == 1
    assert h.config_path.read_bytes() == before


def test_import_raises_a_lower_role(h):
    config(h, OLD)
    with AccessFile.at(h).change(config_admins=True) as d:
        put_grant(d, Grant(subject="github:bob", role="viewer", project="boot", by="x", by_id="x"))
    assert "(was viewer)" in hil(h, "import")
    assert ("github:bob", "developer", "boot") in grants(h) and len(grants(h)) == 5


def test_import_checks_everything_before_it_writes(h):
    config(h, OLD.replace("github:bob", "corp:bob").replace("github:carol", "nope:carol"))
    out = hil(h, "import", code=2)
    assert "repos[1].roles.developer[0]" in out and "labs[0].admins[0]" in out
    assert grants(h) == set()


def test_the_lines_to_delete_are_the_right_ones(h):
    """Deleting just those leaves a config that says the same, less the roles."""
    from hillab.util.yamlio import load_yaml

    config(h, OLD)
    text = h.config_path.read_text()
    fw, boot, bench = transfer.cuts(text)
    assert fw.whole and fw.lines[0] == "    roles:"
    assert fw.lines[-1] == "        - github:Alice", "not the blank line or policy: after it"
    assert not boot.whole and boot.lines == ("roles: { developer: [github:bob] }",)
    assert not bench.whole and bench.lines == ("admins: [github:carol]",)
    lines = text.split("\n")
    lines[bench.first - 1] = lines[bench.first - 1].replace(bench.lines[0], "")
    lines[boot.first - 1] = lines[boot.first - 1].replace(", " + boot.lines[0], "")
    del lines[fw.first - 1 : fw.last]
    want = load_yaml(text).data
    del want["repos"][0]["roles"], want["repos"][1]["roles"], want["labs"][0]["admins"]
    after = "\n".join(lines)
    got = load_yaml(after.replace("  - \n    id: bench", "  - id: bench")).data
    assert got == want and transfer.cuts(after) == []
    # `admins: []` under spare gives nobody anything, so it can stay


def test_nothing_to_import(h):
    assert "no roles to import" in hil(h, "import")


# ------------------------------------------------------------------ export and apply
def fill(h: Home) -> None:
    with AccessFile.at(h).change(config_admins=True) as d:
        for kw in (
            {"subject": "github:id/1", "label": "github:x\nadmins: [github:evil]", "role": "admin"},
            {"subject": "corp:id/a#b:'c\"", "role": "lab-admin", "lab": "bench"},
            {"subject": "*", "role": "viewer", "project": "fw"},
            {"subject": "github:@acme/fw", "role": "developer", "project": "fw"},
            {"subject": "github:b", "role": "maintainer", "project": "no"},  # gone from config
        ):
            put_grant(d, Grant.model_validate({**kw, "by": "x", "by_id": "x"}))
        d.suspended.append(Suspension(person_id="github:id/7", label="z", by="x", by_id="x"))


def test_an_export_applies_with_no_changes(h, tmp_path):
    with AccessFile.at(h).change(config_admins=True) as d:
        put_grant(d, Grant(subject="corp:id/a#b", role="admin", by="x", by_id="x"))
    fill(h)
    text = hil(h, "export")
    assert "z" not in [x.strip("- ") for x in text.splitlines()]
    f = tmp_path / "a.yaml"
    f.write_text(text)
    raw = AccessFile.at(h).path.read_bytes()
    assert "No changes" in hil(h, "apply", str(f), "--yes")
    assert "No changes" in hil(h, "apply", "-", "--yes", input=text)
    assert AccessFile.at(h).path.read_bytes() == raw
    # the order grants were made in doesn't show
    with AccessFile.at(h).change(config_admins=True) as d:
        d.grants.reverse()
    assert hil(h, "export") == text


def test_apply_shows_asks_and_touches_only_grants(h, tmp_path):
    fill(h)
    f = tmp_path / "a.yaml"
    f.write_text(
        "admins: [github:id/1]\n"
        "projects:\n  fw:\n    maintainer: ['github:@acme/fw']\n    viewer: [github:new]\n"
        "labs: {}\n"
    )
    before = AccessFile.at(h).path.read_bytes()
    out = hil(h, "apply", str(f), "--dry-run")
    assert "1 to add, 1 to change, 3 to remove" in out and "developer -> maintainer" in out
    hil(h, "apply", str(f), input="n\n", code=1)
    hil(h, "apply", str(f), input="", code=1)  # nobody there to answer
    hil(h, "apply", "-", input=f.read_text(), code=2)
    assert AccessFile.at(h).path.read_bytes() == before and events(h) == []
    old = AccessFile.at(h).read()
    hil(h, "apply", str(f), input="y\n")
    data = AccessFile.at(h).read()
    assert grants(h) == {
        ("github:id/1", "admin", ""),
        ("github:@acme/fw", "maintainer", "fw"),
        ("github:new", "viewer", "fw"),
    }
    assert data.suspended == old.suspended
    kept = data.grant(old.grants[0].id)
    assert kept == old.grants[0], "an unchanged grant keeps its id, giver and time"
    assert sorted(e["kind"] for e in events(h)) == ["access.applied"] + ["access.removed"] * 3
    [applied] = [e for e in events(h) if e["kind"] == "access.applied"]
    gave = {(g["who"], g["role"], g["was"]) for g in applied["details"]["grants"]}
    assert gave == {("github:@acme/fw", "maintainer", "developer"), ("github:new", "viewer", None)}


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "admins: missing"),
        ("admins: []\nprojects: {}\n", "labs: missing"),
        ("admins: []\nprojects: {}\nlabs: {}\nsuspended: []\n", "suspended: unknown key"),
        ("admins: []\nprojects: { fw: { boss: [] } }\nlabs: {}\n", "projects.fw.boss: unknown"),
        ("admins: []\nprojects: { fx: { viewer: [] } }\nlabs: {}\n", "no project fx"),
        ("admins: []\nprojects: { fx: { viewer: [github:a] } }\nlabs: {}\n", "no project fx"),
        ("admins: []\nprojects: {}\nlabs: { b: [github:a] }\n", "no lab b"),
        ("admins: [corp:bob]\nprojects: {}\nlabs: {}\n", "isn't stable"),
        ("admins: ['*']\nprojects: {}\nlabs: {}\n", "only be a viewer"),
        ("admins: [1]\nprojects: {}\nlabs: {}\n", "not a person"),
        ("admins: github:a\nprojects: {}\nlabs: {}\n", "expected a list"),
        (
            "admins: []\nlabs: {}\n"
            "projects: { fw: { viewer: [github:a], developer: [github:A] } }\n",
            "one role in each place",
        ),
        ("- a\n", "expected admins"),
        ("admins: [\n", ""),
    ],
)
def test_a_wrong_file_changes_nothing(h, tmp_path, text, why):
    fill(h)
    before = AccessFile.at(h).path.read_bytes()
    f = tmp_path / "a.yaml"
    f.write_text(text)
    assert why in hil(h, "apply", str(f), "--yes", code=2)
    assert AccessFile.at(h).path.read_bytes() == before


def test_apply_makes_only_the_changes_it_showed(h, tmp_path, monkeypatch):
    """Someone is granted a role on the dashboard while the question is open."""
    f = tmp_path / "a.yaml"
    f.write_text("admins: [github:a]\nprojects: {}\nlabs: {}\n")

    def ask(_):
        with AccessFile.at(h).change(config_admins=True) as d:
            put_grant(d, Grant(subject="github:b", role="admin", by="x", by_id="x"))
        return True

    monkeypatch.setattr(access_cli.typer, "confirm", ask)
    assert "meanwhile" in hil(h, "apply", str(f), code=1)
    assert grants(h) == {("github:b", "admin", "")}

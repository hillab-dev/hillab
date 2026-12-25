"""What the Admin page works out by itself about people and their roles (access.js)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ACCESS = Path(__file__).parents[2] / "src/hillab/integrations/dashboard/static/access.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

GRANTS = [
    {"id": "g1", "subject": "github:id/2", "role": "maintainer", "project": "fw"},
    {"id": "g2", "subject": "github:Bo", "role": "viewer", "project": "fw"},
    {"id": "g3", "subject": "github:@acme/fw", "role": "developer", "project": "fw"},
    {"id": "g4", "subject": "github:id/2", "role": "lab-admin", "lab": "fw"},
]


def person(login: str = "github:bo", ident: str = "github:id/2", **more: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "person": login,
        "name": "Bo Larsen",
        "state": "active",
        "may_log_in": True,
        "roles": [],
        "pinned_to_another": [],
    } | more


def role(name: str, *sources: dict[str, Any], **place: str) -> dict[str, Any]:
    return {"role": name, **place, "from": list(sources)}


def js(expression: str, **values: Any) -> Any:
    """``expression`` with ``values`` as constants, in the page's own script."""
    given = "".join(f"const {k} = {json.dumps(v)};\n" for k, v in values.items())
    script = f"const auth = {{ person: null }};\n{ACCESS.read_text(encoding='utf-8')}\n{given}"
    out = subprocess.run(
        ["node", "-e", f"{script}console.log(JSON.stringify({expression}) ?? 'null');"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(out.stdout)


def own(p: dict[str, Any], place: str = "project:fw") -> list[str]:
    return js("ownGrants(p, grants, place).map((g) => g.id)", p=p, grants=GRANTS, place=place)


def test_a_persons_own_grants_name_them_by_id_or_login_and_no_team() -> None:
    """Taking a role away removes all of these: one left out would leave them with access."""
    assert own(person()) == ["g1", "g2"]
    assert own(person(), "lab:fw") == ["g4"]  # a lab and a project may have one name


def test_a_login_pinned_to_another_account_isnt_theirs() -> None:
    """Someone took the login of an account seen before: the grant is still the other one's."""
    new = person(ident="github:id/9", pinned_to_another=["github:bo"])
    assert own(new) == []


def test_what_is_left_after_a_removal_is_said() -> None:
    def left(p: dict[str, Any], gone: list[str]) -> str:
        return js(
            "whatsLeft(p, grants.filter((g) => gone.includes(g.id)), 'project:fw', { grants })",
            p=p,
            gone=gone,
            grants=GRANTS,
        )

    mine, team = {"grant": "g1", "subject": "github:id/2"}, {"grant": "g3"}
    p = person(roles=[role("maintainer", mine, project="fw")])
    assert "another role of their own" in left(p, ["g1"])  # g2 names them too
    assert "They stay viewer" in left(p, ["g1"])
    assert "another role of their own" not in left(p, ["g1", "g2"])
    both = person(roles=[role("developer", team | {"subject": "github:@acme/fw"}, project="fw")])
    assert "through github:@acme/fw" in left(both, ["g1", "g2"])
    conf = person(roles=[role("maintainer", mine, {"path": "x"}, project="fw")])
    assert "config.yaml says so too" in left(conf, ["g1", "g2"])


def test_the_list_is_filtered_by_words_place_role_and_state() -> None:
    def shown(p: dict[str, Any], **at: str) -> bool:
        return js("peopleMatch(p, at)", p=p, at={"q": "", "in": "", "role": "", "state": ""} | at)

    bo = person(roles=[role("viewer", project="fw")])
    assert shown(bo, q="larsen BO")
    assert shown(bo, q="id/2") and not shown(bo, q="bo dana")
    assert shown(bo, **{"in": "project:fw"}) and not shown(bo, **{"in": "lab:fw"})
    assert not shown(bo, role="admin")
    admin = person(roles=[role("admin")])
    assert shown(admin, **{"in": "lab:fw"})  # an admin has access everywhere
    gone = person(state="suspended", may_log_in=False, last_login_at=None)
    assert shown(gone, state="suspended") and not shown(gone, state="out")
    assert shown(person(may_log_in=False), state="out")


def test_what_is_typed_is_sent_as_a_known_persons_id() -> None:
    def read(text: str) -> dict[str, Any]:
        people = [person(), person("github:twice", "github:id/7")]
        people.append(person("github:twice", "github:id/8"))
        return js("readSubject(text, people)", text=text, people=people)

    assert read(" GitHub:BO ")["subject"] == "github:id/2"
    assert read("bo")["subject"] == "github:id/2"
    assert read("github:@acme/fw")["subject"] == "github:@acme/fw"
    assert read("github:new")["subject"] == "github:new"
    assert read("github:twice")["subject"] == "github:twice"  # two accounts: the API asks which
    assert "github:someone" in read("someone")["error"]
    assert "error" in read("  ")


def test_a_team_links_to_github_and_to_nothing_unsafe() -> None:
    def href(subject: str, *providers: dict[str, str]) -> str | None:
        return js("teamHref(subject, access)", subject=subject, access={"providers": providers})

    assert href("github:@acme/fw") == "https://github.com/orgs/acme/teams/fw"
    assert href("github:@acme") == "https://github.com/orgs/acme/people"
    assert href("corp:@fw") is None
    ghe = {"name": "work", "kind": "github", "web": "https://git.example.com/"}
    assert href("work:@acme/a b", ghe) == "https://git.example.com/orgs/acme/teams/a%20b"
    assert href("work:@acme", ghe | {"web": "javascript:alert(1)"}) is None
    assert href("github:@acme", {"name": "github", "kind": "oidc"}) is None


def test_names_nobody_matches_leave_out_someone_suspended_and_forgotten() -> None:
    """Their grants match no login, but they're in the list, from their suspension."""
    d = {
        "people": {
            "people": [person("github:old", "github:id/77", last_login_at=None)],
            "unmatched": [
                {"grant": None, "path": "auth.admins[0]", "subject": "github:zoe"},
                {"grant": "a", "path": None, "subject": "github:zoe"},
                {"grant": "b", "path": None, "subject": "github:id/77"},
            ],
        },
        "access": {"grants": [{"id": "a", "subject": "github:zoe", "role": "admin"}]},
    }
    got = js("notSeen(d)", d=d)
    assert [(u["subject"], u["path"], len(u["grants"])) for u in got] == [
        ("github:zoe", "auth.admins[0]", 1)
    ]

"""A coordinator that is only its people: the real dashboard files over data shaped as decision
0043's section 4 says, for the dashboard's tests and for looking at the Admin page in a browser.

    uv run python -m tests.helpers.access_lab --scenario busy --port 8499

Scenarios: ``normal`` (a few people, every awkward case), ``busy`` (200 people, 40 projects),
``star`` (everyone may view one project), ``maintainer`` (you maintain two projects and are no
admin), ``viewer`` (you may only see one), ``empty`` (nobody at all), ``norole`` (you have no role), ``stale`` (your login is too old),
``out`` (you aren't logged in). Grants, suspensions and the last admin's guard are the real
``AccessFile``'s; what a role lets someone do is told in a few words, not worked out.

``POST /_test/<what>`` does what someone else might meanwhile: ``role`` gives you one, ``other``
changes Bo's role in bootloader, ``remove`` takes it away, ``stale`` ages your login, ``expire`` puts every invitation past its time. ``noaudit``,
``unreadable`` turn the audit log's and the access file's failures on and off.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from hillab.api.tokens import CreatedBy, TokenEntry, TokenRegistry
from hillab.home import AllowConfig, ApiConfig, AuthConfig, Config, ProviderConfig, auth_days
from hillab.integrations.dashboard.routes import router
from hillab.policy import DELEGATED
from hillab.principal import Principal
from hillab.service.auth import invites
from hillab.service.auth.access import (
    AccessData,
    AccessError,
    AccessFile,
    Admission,
    Grant,
    Invite,
    Suspension,
    admins_there,
    check_admin_left,
    take_grant,
)

LEVEL = {"viewer": 1, "developer": 2, "maintainer": 3}
CAN = {
    1: "See runs, records and consoles in {}",
    2: "Start and cancel runs in {}",
    3: "Approve forks' commits in {}",
}
EVERYTHING = "Do everything, in every project and lab, and manage people's access"
LONG = "a-login-of-39-characters-is-the-longest"  # GitHub's limit
LOST = "Some groups may be missing: only those this person is directly in could be read."
OIDC = "corp:id/auth0|5f7c8ec7c33c6c004bbafe82/eu-west"  # an id with a "/" and a "|"


def ago(**delta: float) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).isoformat().replace("+00:00", "Z")


class AccessLab:
    """The state behind the routes. ``me``: the caller's person id."""

    def __init__(self, root: Path, scenario: str = "normal"):
        self.scenario = scenario
        self.file = AccessFile(root / "access.json")
        self.tokens = TokenRegistry(root / "tokens.json")
        self.me = "github:id/1"
        self.logged_in = scenario != "out"
        self.fresh = scenario != "stale"
        self.audit_down = self.unreadable = False
        self.slow = 0.0
        self.config_admins = ["github:alice"]
        self.projects = [
            self.project("firmware"),
            self.project("bootloader"),
            self.project("a-project-with-a-name-that-goes-on-and-on-gateway"),
        ]
        self.labs: list[dict[str, Any]] = [
            {"id": "bench-a", "projects": "public"},
            {"id": "guest-bench", "projects": ["firmware", "bootloader"]},
        ]
        self.people: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.person("github:id/1", "github:alice", "Alice Ito", days=0.01)
        if scenario == "empty":
            self.people.clear()
            return
        if scenario in ("norole", "maintainer", "viewer"):
            self.config_admins = ["github:zoe"]
        self.person("github:id/2", "github:bo", "Bo Larsen", ["github:@acme/firmware"], days=0.2)
        self.person("github:id/3", "github:" + LONG, "Wolfeschlegelsteinhausenbergerdorff", days=1)
        self.person("github:id/4", "github:noname", None, days=3)
        self.person(OIDC, "corp:auth0-5f7c8ec7c33c6c004bbafe82", "Chidi O'Neil", days=2)
        teams = ["github:@acme/firmware", "github:@acme/fw-leads", "github:@acme"]
        self.person("github:id/6", "github:dana", "Dana Scully", teams, days=5)
        self.person("github:id/7", "github:gone", "Eve Suspended", days=20)
        for n in (9, 10):  # a login given up and taken by someone else
            self.person(f"github:id/{900 + n}", "github:twice", f"Account {n}", days=40 + n)
        self.person(
            "github:id/8", "github:left-the-org", "Former Colleague", days=90, allowed=False
        )
        with self.file.change(config_admins=True) as data:
            self.seed(data)
        self.seed_tokens()
        if scenario == "busy":
            self.crowd()
        self.event("github:id/2", "run.cancelled", {"kind": "run", "id": "r-0001"})
        self.event("github:id/1", "access.granted", {"kind": "person", "id": "github:id/2"})
        self.event("github:id/6", "station.drained", {"kind": "station", "id": "bench-a/nrf-1"})

    @staticmethod
    def project(name: str) -> dict[str, Any]:
        policy = {"approve": ["maintainer"], "override": ["maintainer"], "self_approve": False}
        return {"id": name, "url": f"https://github.com/acme/{name}", "policy": policy}

    def person(
        self,
        ident: str,
        login: str,
        name: str | None,
        teams: list[str] | None = None,
        *,
        days: float,
        allowed: bool = True,
    ) -> None:
        self.people[ident] = {
            "id": ident,
            "person": login,
            "name": name,
            "teams": teams or [],
            "first_login_at": ago(days=days + 30),
            "last_login_at": ago(days=days),
            "may_log_in": allowed,
            "groups_missing": LOST if login.startswith("corp:") else None,
            "sessions": 0 if days > 1 else 2,
        }

    def seed(self, data: AccessData) -> None:
        by = {"by": "github:alice", "by_id": "github:id/1"}

        def give(subject: str, role: Any, label: str | None = None, days: float = 9, **kw: Any):
            data.grants.append(
                Grant(subject=subject, role=role, label=label, at=ago(days=days), **{**by, **kw})
            )

        give("github:@acme/firmware", "developer", project="firmware", via="import")
        give("github:@acme/fw-leads", "maintainer", project="firmware")
        if self.scenario == "star":  # then nobody waits: everyone may see something
            give("*", "viewer", project="bootloader")
        give("github:id/2", "maintainer", "github:bo", project="bootloader", via="invite:i1")
        give("github:id/7", "developer", "github:gone", project="firmware")
        give("github:id/8", "maintainer", "github:left-the-org", project="firmware")
        give("github:id/6", "lab-admin", "github:dana", lab="guest-bench")
        give("github:id/2", "developer", "github:bo", project="an-old-project")
        give("github:not-yet-here", "viewer", project="firmware")
        if self.scenario == "maintainer":
            zoe = {"by": "github:zoe", "by_id": "github:id/99"}
            for project in ("firmware", "bootloader"):
                give(self.me, "maintainer", "github:alice", project=project, **zoe)
        if self.scenario == "viewer":
            give(self.me, "viewer", "github:alice", project="firmware")
        # suspended so long ago that who they were is forgotten: only the suspension is left
        old = Suspension(person_id="github:id/77", label="github:long-gone", at=ago(days=700), **by)
        data.suspended.append(old)
        data.suspended.append(
            Suspension(person_id="github:id/7", label="github:gone", reason="Left on Friday", **by)
        )
        data.admitted.append(Admission(person_id="github:id/2", label="github:bo", invite="i1"))

        for n, (role, place, note, days) in enumerate(
            [
                ("developer", {"project": "firmware"}, "Sam, for the summer", 1),
                ("lab-admin", {"lab": "guest-bench"}, None, 6.6),
                ("viewer", {"project": "an-old-project"}, "Dr. " + "Wolfeschlegel" * 8, 3),
            ]
        ):
            made = {"created_at": ago(days=days), "expires_at": ago(days=days - 7)}
            data.invites.append(
                Invite(id=f"inv_{n}", sha256=f"{n}", role=role, note=note, **place, **made, **by)  # type: ignore[arg-type]
            )

    def token(self, n: int, name: str, scopes: list[str], by: str | None, **kw: Any) -> TokenEntry:
        """One already there. ``by``: a person's id, ``token:<id>``, or None (not known).
        ``left``: days until it expires."""
        left, used, age = kw.pop("left", None), kw.pop("used", None), kw.pop("age", 40)
        who = self.people.get(by or "", {}).get("person") or "jo"
        for t in self.tokens.list():
            who = t.name if by == f"token:{t.id}" else who
        return TokenEntry(
            id=f"tok_example_{n:03}",
            name=name,
            scopes=scopes,
            sha256=f"example {n}",
            created_at=ago(days=age),
            created_by=CreatedBy(name=who, id=by) if by else None,
            expires_at=ago(days=-left) if left is not None else None,
            last_used_at=ago(days=used) if used is not None else None,
            **kw,
        )

    def add_token(self, *args: Any, **kw: Any) -> None:
        entry = self.token(*args, **kw)
        with self.tokens._change() as data:
            data.tokens.append(entry)

    def seed_tokens(self) -> None:
        me, bo, gone, add = "github:id/1", "github:id/2", "github:id/7", self.add_token
        add(1, "ci-firmware", ["read", "submit"], me, projects=["firmware"], left=3.5, used=0.01)
        add(2, "bench-pi", ["agent"], "local:501", labs=["bench-a"], used=0.001)
        add(3, "old-laptop", ["read"], bo, left=-12, used=13)
        add(4, "provisioning", ["admin"], me, left=200, used=2)
        add(5, "made-by-provisioning-1", ["read"], "token:tok_example_004", left=60, used=1)
        add(6, "made-by-provisioning-2", ["agent"], "token:tok_example_004", left=60)
        add(7, "from-before", ["read", "submit", "lab"], None, age=700, used=300)
        add(8, "eves-script", ["read", "submit"], gone, left=80, used=0.02)
        long = "a-token-whose-name-goes-on-and-on-" * 2 + "gateway"
        both = {"projects": ["bootloader", self.projects[2]["id"]], "labs": ["guest-bench"]}
        add(9, long, ["lab", "read", "submit"], bo, left=30, **both)

        mine = {"owner": CreatedBy(name="github:alice", id=me)}
        add(10, "laptop", ["read", "submit"], me, left=9, used=0.1, **mine)
        add(11, "notebook", ["read"], me, left=70, projects=["firmware"], **mine)
        add(12, "old-script", ["read"], me, left=-3, used=5, **mine)
        # expired, but one it made still works: revoking the first takes the second
        add(14, "old-provisioning", ["admin"], gone, left=-8, used=9)
        add(15, "bench-gateway", ["agent"], "token:tok_example_014", left=60, used=0.1)
        his = {"owner": CreatedBy(name="github:bo", id=bo)}
        add(13, "bos-notebook", ["read", "submit"], bo, left=40, used=3, **his)

    def principal(self) -> Principal:
        p = self.people.get(self.me, {"person": "github:alice"})
        return Principal(kind="person", id=self.me, name=p["person"], roles=("admin",))

    def crowd(self) -> None:
        for n in range(20, 211):
            every = {
                "left": None if n % 9 == 1 else n % 9 * 20 - 5,
                "used": n / 9 if n % 4 else None,
            }
            by = f"github:id/{n % 5 + 1}" if n % 5 != 4 else "local:501"
            scopes = [["read"], ["agent"], ["read", "submit"]][n % 3]
            self.add_token(n, f"machine-{n}", scopes, by, age=n, **every)
        self.projects += [self.project(f"product-{n:02}") for n in range(1, 38)]
        with self.file.change(config_admins=True) as data:
            for n in range(10, 202):
                ident, login = f"github:id/{n}", f"github:engineer-{n}"
                self.person(ident, login, f"Engineer Number {n}", days=n / 4)
                if n % 5:
                    data.grants.append(
                        Grant(
                            subject=ident,
                            label=login,
                            role=("viewer", "developer", "maintainer")[n % 3],  # type: ignore[arg-type]
                            project=f"product-{n % 37 + 1:02}",
                            by="github:alice",
                            by_id="github:id/1",
                        )
                    )

    # ---------------------------------------------------------------- who may do what
    def known(self, g: Grant) -> bool:
        kind, name = g.place
        return kind == "all" or any(
            x["id"] == name for x in (self.projects if kind == "project" else self.labs)
        )

    def matches(self, p: dict[str, Any], subject: str) -> bool:
        s = subject.lower()
        return s in ("*", p["id"].lower(), p["person"].lower(), *(t.lower() for t in p["teams"]))

    def names(self, g: Grant, person: str) -> bool:
        """Does a grant name this person themselves, by id or by login?"""
        p = self.people.get(person)
        return g.subject == person or (p is not None and g.subject.lower() == p["person"].lower())

    def put(self, data: AccessData, new: Grant) -> list[Grant]:
        """Someone known is stored by id, in place of every grant there that names them."""
        for p in self.people.values():
            if new.subject.lower() == p["person"].lower():
                new.subject, new.label = p["id"], p["person"]
        old = [g for g in data.grants if g.place == new.place and self.names(g, new.subject)]
        data.grants[:] = [g for g in data.grants if g not in old] + [new]
        return sorted(old, key=lambda g: -LEVEL.get(g.role, 0))

    def roles(self, p: dict[str, Any], data: AccessData) -> list[dict[str, Any]]:
        def source(g: Grant) -> dict[str, Any]:
            group = ":@" in g.subject
            return {"grant": g.id, "path": None, "subject": g.subject, "group": group} | {
                "by": g.by,
                "at": g.at,
            }

        mine = [g for g in data.grants if self.known(g) and self.matches(p, g.subject)]
        admin = [
            {"grant": None, "path": f"auth.admins[{i}]", "subject": s, "group": False}
            | {"by": None, "at": None}
            for i, s in enumerate(self.config_admins)
            if self.matches(p, s)
        ] + [source(g) for g in mine if g.role == "admin"]
        if admin:
            return [{"role": "admin", "project": None, "lab": None, "from": admin}]
        out = []
        for place in dict.fromkeys(g.place for g in mine):
            here = [g for g in mine if g.place == place]
            top = max(here, key=lambda g: LEVEL.get(g.role, 0)).role
            out.append(
                {"role": top, "project": here[0].project, "lab": here[0].lab}
                | {"from": [source(g) for g in here if g.role == top]}
            )
        return out

    def role_in(self, p: dict[str, Any], data: AccessData, g: Grant) -> str | None:
        """Someone's role where ``g`` is, by ``data``. An admin's is admin everywhere."""
        for r in self.roles(p, data):
            if r["role"] == "admin" or (r["project"], r["lab"]) == (g.project, g.lab):
                return r["role"]
        return None

    def people_json(self) -> dict[str, Any]:
        data = self.file.read()
        out = []
        for p in sorted(self.people.values(), key=lambda p: p["last_login_at"], reverse=True):
            roles, gone = self.roles(p, data), data.suspension(p["id"])
            waiting = p["may_log_in"] and not roles
            out.append(
                {k: v for k, v in p.items() if k != "teams"}
                | {
                    "roles": roles,
                    "pinned_to_another": [],
                    "state": "suspended" if gone else "waiting" if waiting else "active",
                    "suspension": gone and {"by": gone.by, "at": gone.at, "reason": gone.reason},
                    "config_admin": any(self.matches(p, s) for s in self.config_admins),
                }
            )
        out += [
            {"id": s.person_id, "person": s.label, "name": None}
            | {"first_login_at": None, "last_login_at": None, "sessions": 0, "may_log_in": False}
            | {"state": "suspended", "config_admin": False, "roles": [], "pinned_to_another": []}
            | {"suspension": {"by": s.by, "at": s.at, "reason": s.reason}}
            for s in data.suspended
            if s.person_id not in self.people
        ]
        subjects = [(None, f"auth.admins[{i}]", s) for i, s in enumerate(self.config_admins)]
        subjects += [(g.id, None, g.subject) for g in data.grants]
        seen = [
            {"grant": grant, "path": path, "subject": s}
            for grant, path, s in subjects
            if s != "*" and not any(self.matches(p, s) for p in self.people.values())
        ]
        return {"at": ago(), "people": out, "unmatched": seen}

    def access_json(self) -> dict[str, Any]:
        if not self.is_admin():
            mine = self.maintained()
            here = [g for g in self.file.read().grants if g.project in mine]
            return {
                "all": False,
                "roles": ["viewer", "developer"],
                "grants": [
                    g.model_dump() | {"known": True, "changeable": g.role in DELEGATED}
                    for g in here
                ],
                "projects": [p for p in self.projects if p["id"] in mine],
                "labs": [],
                "config_admins": [],
                "groups": sorted({g.subject for g in here if ":@" in g.subject}),
            }
        return {
            "all": True,
            "roles": ["viewer", "developer", "maintainer", "lab-admin", "admin"],
            "grants": [
                g.model_dump() | {"known": self.known(g), "changeable": True}
                for g in self.file.read().grants
            ],
            "projects": self.projects,
            "labs": self.labs,
            "config_admins": [
                {"subject": s, "path": f"auth.admins[{i}]"}
                for i, s in enumerate(self.config_admins)
            ],
            "groups": sorted({t for p in self.people.values() for t in p["teams"]}),
        }

    def my_roles(self) -> list[dict[str, Any]]:
        if self.scenario == "empty":
            return [{"role": "admin", "project": None, "lab": None}]
        return self.roles(self.people[self.me], self.file.read())

    def is_admin(self) -> bool:
        return any(r["role"] == "admin" for r in self.my_roles())

    def maintained(self) -> list[str]:
        return [r["project"] for r in self.my_roles() if r["role"] == "maintainer"]

    def may_give(self, role: str, project: str | None) -> bool:
        return self.is_admin() or (role in DELEGATED and project in self.maintained())

    def sessions_json(self) -> list[dict[str, Any]]:
        return [
            {
                "id": f"s{n}-{p['id'].rsplit('/', 1)[-1]}",
                "person": p["person"],
                "person_id": p["id"],
                "kind": "cli" if n else "web",
                "client_addr": "192.0.2.17",
                "client_agent": "Mozilla/5.0",
                "authenticated_at": p["last_login_at"],
                "last_seen_at": ago(minutes=3),
                "expires_at": ago(hours=-9),
            }
            for p in self.people.values()
            for n in range(p["sessions"])
        ]

    def event(self, actor: str, kind: str, subject: dict[str, str], **details: Any) -> None:
        p = self.people.get(actor, {"person": actor})
        self.events.append(
            {
                "id": f"e{len(self.events)}",
                "at": ago(),
                "kind": kind,
                "actor": {"id": actor, "name": p["person"], "kind": "person"},
                "subject": subject,
                "outcome": "ok",
                "project": None,
                "lab": None,
                "details": details,
            }
        )

    # ---------------------------------------------------------------- changes
    def grant(self, body: dict[str, Any]) -> Grant:
        subject = body["subject"]
        at: dict[str, Any] = {k: body.get(k) for k in ("project", "lab")}
        if subject.startswith("corp:") and not subject.startswith(("corp:id/", "corp:@")):
            raise AccessError(
                "unstable_login",
                f"{subject!r} is a login at OpenID Connect provider 'corp', which isn't stable; "
                "use corp:id/<sub> (the ID token's sub) or a group, corp:@<group>",
            )
        same = [p["id"] for p in self.people.values() if p["person"].lower() == subject.lower()]
        if len(same) > 1:
            raise AccessError(
                "ambiguous_person",
                f"{subject} is more than one account here: {', '.join(sorted(same))}. Use the id "
                "of the one you mean",
            )
        me = self.people[self.me]
        label = self.people[subject]["person"] if subject in self.people else None
        g = Grant(
            subject=subject, role=body["role"], label=label, by=me["person"], by_id=self.me, **at
        )
        if not self.known(g):
            raise AccessError(
                f"unknown_{g.place[0]}", f"config.yaml has no {g.place[0]} {g.place[1]!r}"
            )
        return g

    def preview(self, body: dict[str, Any]) -> dict[str, Any]:
        new, now = self.grant(body), self.file.read()
        then = now.model_copy(update={"grants": list(now.grants)})
        old = self.put(then, new)
        p = self.people.get(new.subject) or {"id": new.subject, "person": new.subject, "teams": []}

        def can(data: AccessData) -> set[str]:
            out: set[str] = set()
            for r in self.roles(p, data):
                if r["role"] == "admin":
                    return {EVERYTHING}
                if r["role"] == "lab-admin":
                    out |= {f"Drain, undrain and requalify stations in {r['lab']}"}
                for n in range(1, LEVEL.get(r["role"], 0) + 1):
                    out.add(CAN[n].format(r["project"]))
            return out

        had, has = can(now), can(then)
        still = [
            f"Still {r['role']} of {new.project}, through {f['subject']}"
            for r in self.roles(p, then)
            if new.project and r["project"] == new.project and LEVEL[r["role"]] > LEVEL[new.role]
            for f in r["from"]
        ]
        return {
            "suspended": now.suspension(new.subject) is not None if self.is_admin() else None,
            "gains": sorted(has - had),
            "loses": sorted(had - has) if EVERYTHING not in has else [],
            "replaces": old[0].model_dump() if old else None,
            "replaces_all": [g.model_dump() for g in old],
            "still": still,
        }


def app(root: Path, scenario: str = "normal") -> FastAPI:
    """The dashboard's own routes, and 0043's over an ``AccessLab`` (``app.state.lab``)."""
    lab = AccessLab(root, scenario)
    provider = ProviderConfig(
        name="github",
        kind="github",
        client_id="x",
        client_secret="x",
        allow=AllowConfig(orgs=["acme"]),
    )
    auth = AuthConfig(
        public_url="https://hil.example.com", admins=["github:alice"], providers=[provider]
    )
    config = Config(api=ApiConfig(listen="127.0.0.1:8499"), auth=auth)
    api = FastAPI()
    api.state.lab = lab
    api.include_router(
        router(
            SimpleNamespace(
                config=config,
                home=SimpleNamespace(root=root),
            )
        )
    )

    @api.exception_handler(HTTPException)
    async def _http(_: Request, e: HTTPException) -> JSONResponse:
        body = e.detail if isinstance(e.detail, dict) else {"error": e.detail}
        return JSONResponse(body, status_code=e.status_code)

    gone = dict.fromkeys(("no_grant", "no_person", "not_suspended", "no_invite"), 404)
    status_of = gone | {"last_admin": 409, "config_admin": 409, "audit_unavailable": 503}

    @api.exception_handler(AccessError)
    async def _access(_: Request, e: AccessError) -> JSONResponse:
        status = status_of.get(e.code, 422)
        return JSONResponse({"error": str(e), "code": e.code}, status_code=status)

    def mine() -> list[dict[str, Any]]:
        if not lab.logged_in or (lab.me not in lab.people and lab.scenario != "empty"):
            raise HTTPException(401, "not logged in")
        if lab.scenario != "empty" and lab.file.read().suspension(lab.me):
            raise HTTPException(401, "not logged in")
        return lab.my_roles()

    def forbidden(why: str) -> HTTPException:
        return HTTPException(403, {"error": why, "code": "forbidden"})

    def manage(action: str = "access.manage") -> None:
        """``access.project``: a maintainer too. ``tokens.own``: anyone with a role."""
        mine()
        ok = {"access.project": lab.maintained, "tokens.own": mine}.get(action, lambda: False)
        if not (lab.is_admin() or ok()):
            raise forbidden(f"github:alice may not {action}")
        if not lab.fresh:
            raise HTTPException(401, "log in again: access.manage needs a login from the last 1h")

    def recorded() -> None:
        """For a change that isn't made unless it's in the audit log."""
        if lab.audit_down:
            raise AccessError("audit_unavailable", "audit_unavailable: nothing changed: disk full")

    def done(what: str, answer: dict[str, Any]) -> Any:
        """For one that's made anyway."""
        if not lab.audit_down:
            return answer
        error = f"audit_unavailable: {what}, but that isn't in the audit log: disk full"
        more = {k: v for k, v in answer.items() if k != "ok"}
        return JSONResponse({"error": error, "code": "not_recorded"} | more, status_code=503)

    @api.get("/auth/session")
    def session() -> dict[str, Any]:
        words = [
            r["role"] + (f":{r['project'] or r['lab']}" if r["role"] != "admin" else "")
            for r in mine()
        ]
        return {"kind": "person", "id": lab.me, "name": "github:alice", "roles": words} | {
            "display_name": "Alice Ito",
            "session_id": "s0-1",
            "session_kind": "web",
            "csrf": "c",
        }

    @api.post("/auth/logout")
    def logout() -> dict[str, Any]:
        lab.logged_in = False
        return {"ok": True}

    @api.get("/me")
    def me() -> dict[str, Any]:
        roles = mine()
        if not roles:
            raise HTTPException(403, "github:alice may not read")
        admin = {"any": lab.is_admin(), "projects": None, "labs": None}
        may = dict.fromkeys(
            ("access.manage", "sessions.manage", "tokens.manage", "audit.read", "submit"), admin
        )
        may["rerun"] = may["station.operate"] = admin
        every = None if lab.is_admin() else [r["project"] for r in roles if r["project"]]
        may["tokens.own"] = {"any": True, "projects": every, "labs": None if every is None else []}
        kept = None if lab.is_admin() else lab.maintained()
        may["access.project"] = {"any": kept is None or bool(kept), "projects": kept, "labs": None}
        if any(r["role"] in ("developer", "maintainer") for r in roles):
            may["submit"] = may["rerun"] = {"any": True, "projects": every, "labs": None}
        if kept:
            may["audit.read"] = may["access.project"]
        return {
            "kind": "person",
            "name": "github:alice",
            "may": may,
            "report": False,
            "version": "0",
            "days": auth_days(config),
        }

    @api.get("/stations")
    def stations() -> list[Any]:
        return []

    @api.get("/events")
    def events() -> StreamingResponse:
        if not mine():
            raise HTTPException(403, "github:alice may not read")

        def stream():
            status = {"stations": {}, "agents": {}, "queue": [], "running": [], "leases": []}
            data = json.dumps({"status": status, "runs": [], "jobs": {}})
            yield f"event: snapshot\ndata: {data}\n\n"
            while lab.logged_in and lab.scenario != "closing":
                time.sleep(0.5)
                yield ": still here\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @api.get("/auth/people")
    def people() -> dict[str, Any]:
        manage()
        return lab.people_json()

    @api.get("/auth/sessions")
    def sessions() -> list[dict[str, Any]]:
        manage()
        return lab.sessions_json()

    @api.delete("/auth/sessions/{ident}")
    def end(ident: str) -> dict[str, Any]:
        manage()
        for p in lab.people.values():
            if ident.endswith("-" + p["id"].rsplit("/", 1)[-1]):
                p["sessions"] = max(0, p["sessions"] - 1)
        return {"ok": True}

    @api.get("/audit")
    def audit(kind: str = "", actor: str = "") -> dict[str, Any]:
        manage("access.project")
        found = [
            e
            for e in reversed(lab.events)
            if (not actor or actor in (e["actor"]["id"], e["actor"]["name"]))
            and (not kind or e["kind"].startswith(kind.rstrip("*")))
        ]
        return {"events": found, "next": None}

    @api.get("/access")
    def access() -> Any:
        manage("access.project")
        if lab.unreadable:
            why = "the coordinator can't read or write its access file: see its log"
            return JSONResponse({"error": why, "code": "access_unreadable"}, status_code=503)
        return lab.access_json()

    @api.post("/access/preview")
    def preview(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        manage("access.project")
        if not lab.may_give(body["role"], body.get("project")):
            raise forbidden(f"only an admin can give the role {body['role']} or take it away")
        return lab.preview(body)

    @api.post("/access/grants", status_code=201)
    def give(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        manage("access.project")
        if not lab.may_give(body["role"], body.get("project")):
            raise forbidden(f"only an admin can give the role {body['role']} or take it away")
        new = lab.grant(body)
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            lab.put(data, new)
            recorded()
        lab.event(lab.me, "access.granted", {"kind": "person", "id": new.subject}, role=new.role)
        return new.model_dump()

    @api.delete("/access/grants/{ident}")
    def take(ident: str, also: list[str] = Query([]), dry_run: bool = False) -> Any:  # noqa: B008
        manage("access.project")
        now, ids = lab.file.read(), [ident, *also]
        for at in filter(None, map(now.grant, ids)):
            if not lab.may_give(at.role, at.project):
                raise forbidden(f"there's no grant {at.id} that github:alice may take away")
        then = now.model_copy(update={"grants": list(now.grants)})
        taken = [take_grant(then, x) for x in ids]
        g = taken[0]
        changed, tokens = [], []
        for p in lab.people.values():
            was, left = (lab.role_in(p, data, g) for data in (now, then))
            if was != left:
                changed.append({"id": p["id"], "person": p["person"], "was": was, "now": left})
                tokens += lab.tokens.made_by(p["id"]).left if was == "admin" else []
        more: dict[str, Any] = {"ok": True, "tokens": [t.brief() for t in tokens]}
        if dry_run:
            if not lab.config_admins:
                check_admin_left(admins_there(now, None), then, None)
            team = ":@" in g.subject and lab.is_admin()
            return more | {"people": changed if team else [] if lab.is_admin() else None}
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            for x in ids:
                take_grant(data, x)
        lab.event(lab.me, "access.removed", {"kind": "person", "id": g.subject}, role=g.role)
        same = [x for x in lab.file.read().grants if x.place == g.place and lab.names(x, g.subject)]
        more["still"] = [f"They're still {x.role} there, given to {x.subject}." for x in same]
        return done(f"{g.label or g.subject} is no longer {g.role}", more)

    @api.get("/access/invites")
    def invites_list() -> list[dict[str, Any]]:
        manage("access.project")
        found = [
            i
            for i in lab.file.read().invites
            if not invites.expired(i) and lab.may_give(i.role, i.project)
        ]
        old = "config.yaml no longer has an-old-project"
        return [
            invites.invite_json(i, old if i.project == "an-old-project" else None)
            for i in sorted(found, key=lambda i: i.created_at, reverse=True)
        ]

    @api.post("/access/invites", status_code=201)
    def invite(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        manage("access.project")
        if not lab.may_give(body["role"], body.get("project")):
            raise forbidden(f"only an admin can give the role {body['role']} or take it away")
        me, now = lab.principal(), {"created_at": ago(), "expires_at": ago(days=-7)}
        new = Invite(sha256="x", by=me.name, by_id=me.id, **now, **body)
        if new.project and new.project not in {x["id"] for x in lab.projects}:
            raise AccessError("unknown_project", f"config.yaml has no project {new.project!r}")
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            data.invites.append(new)
            recorded()
        lab.event(lab.me, "invite.created", {"kind": "invite", "id": new.id}, role=new.role)
        url = invites.link("https://hil.example.com", "EXAMPLE-LINK-NOT-A-REAL-ONE")
        return invites.invite_json(new) | {"url": url}

    @api.delete("/access/invites/{ident}")
    def uninvite(ident: str) -> Any:
        manage("access.project")
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            found = next(
                (i for i in data.invites if i.id == ident and not invites.expired(i)), None
            )
            if found is None:
                raise AccessError("no_invite", f"no open invitation {ident}")
            data.invites.remove(found)
        lab.event(lab.me, "invite.cancelled", {"kind": "invite", "id": ident})
        return done(f"invitation {ident} is cancelled", {"ok": True})

    def own(t: TokenEntry) -> dict[str, Any]:
        return {k: v for k, v in t.view().items() if k not in ("owner", "created_by")}

    @api.get("/auth/tokens")
    def my_tokens() -> list[dict[str, Any]]:
        manage("tokens.own")
        return [own(t) for t in lab.tokens.list() if t.owner and t.owner.id == lab.me]

    @api.post("/auth/tokens", status_code=201)
    def my_tokens_make(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        manage("tokens.own")
        recorded()
        lasts = timedelta(days=body.pop("expires_in_days", 90))
        name, scopes, me = body.pop("name"), body.pop("scopes"), lab.principal()
        entry, _ = lab.tokens.create(name, scopes, expires_in=lasts, by=me, personal=True, **body)
        return own(entry) | {"secret": "EXAMPLE-NOT-A-REAL-TOKEN-0000000000000000000000"}

    @api.delete("/auth/tokens/{ident}")
    def my_tokens_revoke(ident: str) -> Any:
        manage("tokens.own")
        if not lab.tokens.revoke(ident, by_name=False, owner=lab.me):
            why = f"you have no personal token {ident}"
            return JSONResponse({"error": why, "code": "no_token"}, status_code=404)
        return done(f"token {ident} is revoked", {"ok": True})

    @api.get("/tokens")
    def tokens_list() -> list[dict[str, Any]]:
        manage()
        return [t.view() for t in lab.tokens.list()]

    @api.post("/tokens", status_code=201)
    def tokens_make(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        manage()
        recorded()
        time.sleep(lab.slow)
        days = body.pop("expires_in_days", None)
        entry, _ = lab.tokens.create(
            body.pop("name"),
            body.pop("scopes"),
            expires_in=timedelta(days=days) if days else None,
            by=lab.principal(),
            **body,
        )
        lab.event(lab.me, "token.created", {"kind": "token", "id": entry.id}, name=entry.name)
        return entry.view() | {"secret": "EXAMPLE-NOT-A-REAL-TOKEN-0000000000000000000000"}

    @api.delete("/tokens/{ident}")
    def tokens_revoke(ident: str, dry_run: bool = False) -> Any:
        manage()
        revoke = lab.tokens.would_revoke if dry_run else lab.tokens.revoke
        gone = revoke(ident, by_name=False)
        if not gone:
            why = f"no token {ident}: it may be revoked already"
            return JSONResponse({"error": why, "code": "no_token"}, status_code=404)
        made = [t for t in gone if t.id != ident]
        also = {"also_revoked": [t.id for t in made], "also": [t.brief() for t in made]}
        if dry_run:
            return {"ok": True, "dry_run": True} | also
        for t in gone:
            lab.event(lab.me, "token.revoked", {"kind": "token", "id": t.id}, name=t.name)
        if lab.audit_down:  # as /tokens says it: the code it also has for one not made
            why = "the token is revoked, but that isn't in the audit log: disk full"
            return JSONResponse({"error": why, "code": "audit_unavailable"} | also, status_code=503)
        return {"ok": True} | also

    @api.post("/access/people/{person}/suspend")
    def suspend(person: str, body: dict[str, Any] = Body({})) -> Any:  # noqa: B008
        manage()
        p = lab.people.get(person.replace("~", "/"))
        if p is None:
            raise AccessError("no_person", f"nobody with the id {person} has logged in")
        if any(lab.matches(p, s) for s in lab.config_admins):
            raise AccessError("config_admin", f"{p['person']} is an admin in config.yaml")
        left, paused, expired = lab.tokens.made_by(p["id"])
        more = {"tokens": [t.brief() for t in left], "paused_tokens": [t.brief() for t in paused]}
        more["expired_tokens"] = [t.brief() for t in expired]
        if body.get("dry_run"):
            if not lab.config_admins:
                now = lab.file.read()
                then = now.model_copy(update={"suspended": [*now.suspended]})
                then.suspended.append(Suspension(person_id=p["id"], label="x", by="x", by_id="x"))
                check_admin_left(admins_there(now, None), then, None)
            return {"sessions_ended": p["sessions"], "tokens_revoked": [], "dry_run": True} | more
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            data.suspended[:] = [s for s in data.suspended if s.person_id != p["id"]]
            by = {"by": lab.people[lab.me]["person"], "by_id": lab.me}
            reason = body.get("reason")
            data.suspended.append(
                Suspension(person_id=p["id"], label=p["person"], reason=reason, **by)
            )
        lab.event(lab.me, "access.suspended", {"kind": "person", "id": p["id"]})
        ended, p["sessions"] = p["sessions"], 0
        gone = lab.tokens.revoke_made_by(p["id"]) if body.get("revoke_tokens") else []
        more["tokens_revoked"] = [t.brief() for t in gone]
        return done(f"{p['person']} is suspended", {"sessions_ended": ended} | more)

    @api.post("/access/people/{person}/restore")
    def restore(person: str) -> dict[str, Any]:
        manage()
        with lab.file.change(config_admins=bool(lab.config_admins)) as data:
            s = data.suspension(person.replace("~", "/"))
            if s is None:
                raise AccessError("not_suspended", f"{person} isn't suspended")
            data.suspended.remove(s)
            recorded()
        lab.event(lab.me, "access.restored", {"kind": "person", "id": s.person_id})
        return {"ok": True}

    @api.post("/_test/{what}")
    def meanwhile(what: str) -> dict[str, Any]:
        """What someone else does while the page is open."""
        zoe = {"by": "github:zoe", "by_id": "github:id/99"}
        bo = {"subject": "github:id/2", "label": "github:bo", "project": "bootloader"}
        with lab.file.change(config_admins=True) as data:
            if what == "role":
                lab.put(data, Grant(subject=lab.me, role="viewer", project="firmware", **zoe))
            elif what == "other":
                lab.put(data, Grant(role="viewer", **bo, **zoe))
            elif what == "remove":
                data.grants[:] = [
                    g
                    for g in data.grants
                    if (g.subject, g.project) != (bo["subject"], bo["project"])
                ]
            elif what == "stale":
                lab.fresh = not lab.fresh
            elif what == "noaudit":
                lab.audit_down = not lab.audit_down
            elif what == "unreadable":
                lab.unreadable = not lab.unreadable
            elif what == "slow":  # a token takes two seconds to make
                lab.slow = 0.0 if lab.slow else 2.0
            elif what == "expire":
                for i in data.invites:
                    i.expires_at = ago(days=1)
            elif what == "revoke":  # someone else revokes ci-firmware
                lab.tokens.revoke("tok_example_001", by_name=False)
            elif what == "byname":  # Bo named by login too, from a file: two grants, one person
                g = {"role": "viewer", "project": "bootloader", "via": "import"}
                data.grants.append(Grant(subject="github:bo", **g, **zoe))  # type: ignore[arg-type]
            elif what == "twice":  # Bo an admin twice over, by login and by id
                g = {"role": "admin", **zoe}
                data.grants += [Grant(subject="github:bo", **g), Grant(subject="github:id/2", **g)]  # type: ignore[arg-type]
            elif what == "noconfig":  # no admin in config: the last one can't go
                lab.config_admins = []
                lab.put(data, Grant(subject=lab.me, label="github:alice", role="admin", **zoe))
        return {"ok": True}

    return api


if __name__ == "__main__":
    import uvicorn

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scenario", default="normal")
    cli.add_argument("--port", type=int, default=8499)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        uvicorn.run(
            app(Path(tmp), args.scenario), host="127.0.0.1", port=args.port, log_level="warning"
        )

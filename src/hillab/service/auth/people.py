"""The people who have logged in, and what each may do and why (decision 0041).

A session's row goes when it expires, so the ``person`` table remembers who logged in: one row
per person, brought up to date at each login and deleted ``auth.people_keep_days`` after the
last one. Roles aren't stored with it: they come from the access file and ``auth.admins`` each
time, by the code that grants them (``roles.explain``), with the person's groups as of their
last login.

Looking changes nothing: no name is pinned and no audit event is written.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    Column,
    Connection,
    Float,
    MetaData,
    String,
    Table,
    Text,
    and_,
    delete,
    insert,
    not_,
    select,
    update,
)

from hillab.service.auth import oidc, roles, sessions

if TYPE_CHECKING:
    from hillab.home import Config
    from hillab.principal import Principal
    from hillab.service.auth.access import Suspension

DAY_S = 86400.0

person_meta = MetaData()

person_t = Table(
    "person",
    person_meta,
    Column("id", String, primary_key=True),  # "<provider>:id/<subject>", as a Principal's
    Column("provider", String),
    Column("subject", String),
    Column("login", String),
    Column("name", String),
    # only to check the allow-list again; never shown
    Column("email", String),
    Column("email_verified", Boolean),
    Column("groups", Text),  # JSON [[name, id], ...], as a session's
    Column("groups_missing", Text),  # why the groups are unknown or not all there, or NULL
    Column("hosted_domain", String),  # Google Workspace's, for the allow-list
    Column("first_login_at", Float),
    Column("last_login_at", Float, index=True),
)

_FROM_SESSION = (
    "provider",
    "subject",
    "login",
    "name",
    "email",
    "email_verified",
    "groups",
    "groups_missing",
    "hosted_domain",
)


def person_id(row: dict[str, Any]) -> str:
    return f"{row['provider']}:id/{row['subject']}"


def remember(conn: Connection, session: dict[str, Any]) -> None:
    """Note a new session's person, in the session's own transaction. A command line's session
    carries what the provider said at the browser login behind it, so it never replaces what a
    later login said."""
    ident, at = person_id(session), session["authenticated_at"]
    seen = {k: session[k] for k in _FROM_SESSION}
    known = conn.execute(select(person_t.c.last_login_at).where(person_t.c.id == ident)).first()
    if known is None:
        conn.execute(insert(person_t).values(id=ident, first_login_at=at, last_login_at=at, **seen))
    elif at >= known[0]:
        conn.execute(
            update(person_t).where(person_t.c.id == ident).values(last_login_at=at, **seen)
        )


def forget_old(conn: Connection, keep_days: int, t: float) -> int:
    """Delete people whose last login is over ``keep_days`` old (0 keeps everyone), but nobody
    with a session left."""
    if keep_days <= 0:
        return 0
    s = sessions.session_t
    has_session = (
        select(s.c.id)
        .where(and_(s.c.provider == person_t.c.provider, s.c.subject == person_t.c.subject))
        .exists()
    )
    res = conn.execute(
        delete(person_t).where(
            and_(person_t.c.last_login_at < t - keep_days * DAY_S, not_(has_session))
        )
    )
    return int(res.rowcount or 0)


def everyone(table: sessions.SessionTable) -> list[dict[str, Any]]:
    """The rows of everyone who has logged in, latest login first."""
    with table._engine().connect() as c:
        return [
            dict(r)
            for r in c.execute(
                select(person_t).order_by(person_t.c.last_login_at.desc(), person_t.c.id)
            ).mappings()
        ]


def principal(row: dict[str, Any]) -> Principal:
    """A remembered person, without roles; their groups as of their last login."""
    from hillab.principal import Principal

    return Principal(
        kind="person",
        id=row["id"],
        name=f"{row['provider']}:{row['login']}",
        provider=row["provider"],
        login=row["login"],
        subject=row["subject"],
        groups=sessions.groups_of(row),
    )


def by_path(ids: Iterable[str], given: str) -> str | None:
    """The person id a request's path names, with ``~`` for ``/`` (None: none of ``ids``). An
    id may have a ``~`` of its own, so ids are compared as a path writes them; two that look
    the same there raise ValueError, rather than act on the wrong person."""
    found = {i for i in ids if i.replace("/", "~") == given.replace("/", "~")}
    if len(found) > 1:
        raise ValueError(f"{given} could be any of {', '.join(sorted(found))}")
    return next(iter(found), None)


def _suspension(s: Suspension | None) -> dict[str, Any] | None:
    return {"by": s.by, "at": s.at, "reason": s.reason} if s is not None else None


def overview(table: sessions.SessionTable, config: Config) -> dict[str, Any]:
    """Everyone who has logged in, latest login first, with their roles and what gives them
    each, then anyone suspended whose login is forgotten; and the subjects that match nobody."""
    assert config.auth is not None
    t = sessions.now()
    access = table.access()
    table.sweep()  # nobody past their time is shown
    pins = roles.PinsSnapshot.at(table.daemon.home)
    live = Counter(person_id(r) for r in table.list())
    providers = {p.name: p for p in config.auth.providers}
    people, matched = [], set()
    for row in everyone(table):
        p = principal(row)
        why = roles.explain(p, config, pins, access)
        matched |= why.matched
        cfg = providers.get(row["provider"])
        may_log_in = cfg is not None and (
            access.is_admitted(p.id)
            or oidc.allowed(
                cfg.allow,
                login=row["login"],
                groups=p.groups,
                email=row["email"],
                email_verified=bool(row["email_verified"]),
                kind=cfg.kind,
                provider=cfg.name,
                subject=row["subject"],
                pins=pins,
                hosted_domain=row["hosted_domain"],
            )
        )
        suspended = access.suspension(p.id)
        waiting = may_log_in and not why.grants
        people.append(
            {
                "id": p.id,
                "person": p.name,
                "name": row["name"],
                "first_login_at": sessions.iso_at(row["first_login_at"]),
                "last_login_at": sessions.iso_at(row["last_login_at"]),
                "sessions": live[p.id],
                "groups_missing": row["groups_missing"],
                "may_log_in": may_log_in,
                "state": "suspended" if suspended else "waiting" if waiting else "active",
                "suspension": _suspension(suspended),
                "config_admin": any(s.path for g in why.grants for s in g.sources),
                "roles": [g.json() for g in why.grants],
                "pinned_to_another": sorted(why.pinned_to_another),
            }
        )
    # a suspension outlives the row (people_keep_days, a restored backup): it must stay visible,
    # or nobody could lift it
    listed = {p["id"] for p in people}
    for s in access.suspended:
        if s.person_id in listed:
            continue
        people.append(
            {
                "id": s.person_id,
                "person": s.label,
                "name": None,
                "first_login_at": None,
                "last_login_at": None,
                "sessions": 0,
                "groups_missing": None,
                "may_log_in": False,
                "state": "suspended",
                "suspension": _suspension(s),
                "config_admin": False,
                "roles": [],
                "pinned_to_another": [],
            }
        )
    subjects = [(None, path, s) for path, s in roles.admin_paths(config)]
    subjects += [(g.id, None, g.subject) for g in access.grants]
    return {
        "at": sessions.iso_at(t),
        "people": people,
        "unmatched": [
            {"grant": grant, "path": path, "subject": text}
            for grant, path, text in subjects
            if text != "*" and text not in matched
        ],
    }

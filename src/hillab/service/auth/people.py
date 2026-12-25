"""The people who have logged in, and what each may do and why (decision 0041).

A session's row goes when it expires, so the ``person`` table remembers who logged in: one row
per person, brought up to date at each login and deleted ``auth.people_keep_days`` after the
last one. Roles are never stored: they come from ``config.yaml`` each time, by the code that
grants them (``roles.explain``), with the person's groups as of their last login.

Looking changes nothing: no name is pinned and no audit event is written.
"""

from __future__ import annotations

from collections import Counter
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


def overview(table: sessions.SessionTable, config: Config) -> dict[str, Any]:
    """Everyone who has logged in, latest login first, with their roles and the config entries
    those come from; and the config's subjects that match none of them."""
    from hillab.principal import Principal

    assert config.auth is not None
    t = sessions.now()
    table.sweep()  # nobody past their time is shown
    pins = roles.PinsSnapshot.at(table.daemon.home)
    live = Counter(person_id(r) for r in table.list())
    with table._engine().connect() as c:
        rows = [
            dict(r)
            for r in c.execute(
                select(person_t).order_by(person_t.c.last_login_at.desc(), person_t.c.id)
            ).mappings()
        ]
    providers = {p.name: p for p in config.auth.providers}
    people, matched = [], set()
    for row in rows:
        p = Principal(
            kind="person",
            id=row["id"],
            name=f"{row['provider']}:{row['login']}",
            provider=row["provider"],
            login=row["login"],
            subject=row["subject"],
            groups=sessions.groups_of(row),
        )
        why = roles.explain(p, config, pins)
        matched |= why.matched
        cfg = providers.get(row["provider"])
        people.append(
            {
                "id": p.id,
                "person": p.name,
                "name": row["name"],
                "first_login_at": sessions.iso_at(row["first_login_at"]),
                "last_login_at": sessions.iso_at(row["last_login_at"]),
                "sessions": live[p.id],
                "may_log_in": cfg is not None
                and oidc.allowed(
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
                ),
                "groups_missing": row["groups_missing"],
                "roles": [g.json() for g in why.grants],
                "pinned_to_another": sorted(why.pinned_to_another),
            }
        )
    return {
        "at": sessions.iso_at(t),
        "people": people,
        "unmatched": [
            {"path": path, "subject": text}
            for path, text, _star in roles.subject_paths(config)
            if text != "*" and text not in matched
        ],
    }

"""What someone may do now, when it isn't their session that asks (decision 0043, sections 10 and
11): whoever made an invitation, and the owner of a personal token.

Nothing is remembered: each time, the person's roles are worked out as for a session, from the
access file and config, with their groups as of their last login."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hillab import policy
from hillab.api.tokens import PREFIX, TokenEntry, TokenRegistry
from hillab.principal import Principal, from_token, local
from hillab.service.auth import people, roles, sessions

if TYPE_CHECKING:
    from hillab.service.auth.access import AccessData, Invite
    from hillab.service.auth.sessions import SessionTable


class NotNow(Exception):
    """They can't, with the reason, naming them. ``code`` is for programs."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _person(
    table: SessionTable, person_id: str, name: str, access: AccessData, *, pin: bool
) -> tuple[Principal, dict[str, Any]]:
    """Someone who has logged in, with the roles they have now, and their row; NotNow if they
    may not log in now or have no role. ``pin``: tie names to ids as a request does (False: only
    look)."""
    if access.suspension(person_id) is not None:
        raise NotNow("suspended", f"{name} is suspended")
    row = people.one(table, person_id)
    if row is None:
        raise NotNow("forgotten", f"{name} hasn't logged in for a long time")
    pins = None if pin else roles.PinsSnapshot.at(table.daemon.home)
    if not table.lets_in(row, access, pins=pins):
        raise NotNow("not_allowed", f"{name} may no longer log in")
    p, config = people.principal(row), table.daemon.config
    if pins is None:
        p = roles.grants(p, config, home=table.daemon.home, access=access)
    else:
        p = roles.with_roles(p, roles.explain(p, config, pins, access).grants)
    if not p.roles:
        raise NotNow("no_role", f"{name} no longer has a role")
    return p, row


# ------------------------------------------------------------------ invitations
def inviter(table: SessionTable, invite: Invite, access: AccessData) -> Principal:
    """Whoever made the invitation, if they could still give its role; NotNow otherwise."""
    by, name = invite.by_id, invite.by
    if access.suspension(by) is not None:
        raise NotNow("suspended", f"{name} is suspended")
    if ":id/" in by:  # a person, whatever their provider is called
        p, _ = _person(table, by, name, access, pin=False)
    elif by.startswith("local:"):
        p = local(name)
    else:
        p = from_token(_token(table, by, name))
    try:
        policy.check_give(p, invite.role, invite.project, invite.lab)
    except policy.Forbidden:
        what = f"of {invite.project or invite.lab}"
        raise NotNow(
            "lost_role", f"{name} can no longer make anyone {invite.role} {what}"
        ) from None
    return p


def _token(table: SessionTable, principal_id: str, name: str) -> TokenEntry:
    """The token with this principal id, if it still works. A file that can't be read is no."""
    try:
        entries = TokenRegistry(table.daemon.home.tokens).list()
    except (OSError, ValueError):
        raise NotNow("unreadable", "the coordinator can't read its tokens") from None
    entry = next((t for t in entries if f"token:{t.id}" == principal_id), None)
    if entry is None:
        raise NotNow("token_revoked", f"the token {name!r} was revoked")
    if entry.expired():
        raise NotNow("token_expired", f"the token {name!r} has expired")
    return entry


# ------------------------------------------------------------------ whoever is asking
def again(table: SessionTable, who: Principal, access: AccessData) -> Principal:
    """The caller of a request with the rights they have now, by the access file as it was read
    under its lock: they had enough when the request came in, and may have lost it since.
    Raises Forbidden if their login or token has ended."""
    if who.local:
        return who
    if who.kind == "token":
        try:
            return from_token(_token(table, who.id, who.name))
        except NotNow as e:
            raise policy.Forbidden(str(e)) from None
    row = table.get(who.session_id) if who.session_id else None
    if row is None or table.refusal(row, sessions.now(), access=access) is not None:
        raise policy.Forbidden(f"{who.name}'s login has ended")
    return table.principal(row, access=access)


# ------------------------------------------------------------------ personal tokens
def owner(table: SessionTable, entry: TokenEntry) -> Principal:
    """Who a personal token acts as now: its owner, within the token's limits. NotNow says why it
    doesn't work."""
    assert entry.owner is not None
    access, days = table.access(), table.auth.personal_token_login_days
    p, row = _person(table, entry.owner.id, entry.owner.name, access, pin=True)
    if sessions.now() - row["last_login_at"] > days * people.DAY_S:
        raise NotNow(
            "login_too_old",
            f"{p.name} hasn't logged in for {days} days: log in again, and it works again",
        )
    inventory = table.daemon.inventory
    labs = {s.lab for s in inventory.stations if s.lab} if inventory is not None else set()
    return policy.personal(entry, p, labs, table.daemon.config)


def identify(table: SessionTable, bearer: str, caller: list[Principal]) -> Principal | None:
    """The person whose personal token this is (None: it isn't one that's there and hasn't
    expired). One that doesn't work now is a 401 that says why: only its holder hears it."""
    from fastapi import HTTPException

    if not bearer.startswith(PREFIX):
        return None
    store = TokenRegistry(table.daemon.home.tokens)
    entry = store.find(bearer)
    if entry is None or entry.owner is None or entry.expired():
        return None
    caller.append(
        Principal(kind="person", id=entry.owner.id, name=entry.owner.name, token=entry, labs=())
    )
    try:
        p = owner(table, entry)
    except NotNow as e:
        raise HTTPException(401, f"personal token {entry.name!r} doesn't work now: {e}") from None
    if store.check(bearer) is None:  # records the use; revoked just now
        return None
    caller[-1] = p
    return p


def still(table: SessionTable, who: Principal) -> bool:
    """May a stream opened with this personal token go on, as ``SessionTable.still``?"""
    assert who.token is not None
    try:
        entry = _token(table, f"token:{who.token.id}", who.token.name)
        return entry.owner is not None and owner(table, entry).roles == who.roles
    except NotNow:
        return False

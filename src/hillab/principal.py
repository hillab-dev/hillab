"""One caller type for every request (decision 0016, section 2).

A ``Principal`` is the Unix socket's user (``local``: may do anything, as before), a token
(``token``: its scopes, labs and projects, exactly as before) or a person who logged in
(``person``: roles from the access file). Every policy check and every audit event takes one.
"""

from __future__ import annotations

import getpass
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from hillab.api.tokens import TokenEntry

SCOPES_ALL = frozenset({"read", "submit", "lab", "agent", "admin"})
# a person's session secret (the auth plug-in's): the CLI sends one over https only
SESSION_PREFIX = "hlsess_"


@dataclass(frozen=True)
class Principal:
    kind: Literal["local", "token", "person"]
    id: str  # stable: "local:<user>", "token:<id>", "<provider>:id/<subject>"
    name: str  # the "by" in records: unix user, token name, "<provider>:<login>"
    provider: str | None = None
    login: str | None = None
    subject: str | None = None  # the provider's immutable user id
    groups: frozenset[tuple[str, str]] = frozenset()  # (name, immutable id)
    authenticated_at: datetime | None = None  # when the person last logged in
    session_id: str | None = None  # the session's row id, never its secret
    # a token's entry; for a person, the personal token they use instead of a session
    token: TokenEntry | None = None
    # What it may reach (decision 0014): None is every lab or project. For a token, its own
    # lists; for a person, filled from its roles (stream C).
    scopes: frozenset[str] = frozenset()
    labs: tuple[str, ...] | None = None
    projects: tuple[str, ...] | None = None
    roles: tuple[str, ...] = field(
        default=()
    )  # e.g. "maintainer:fw", "lab-admin:my-bench", "admin"

    @property
    def local(self) -> bool:
        return self.kind == "local"


def local(user: str | None = None) -> Principal:
    """The Unix socket's caller: the daemon's own user, an admin."""
    u = user or getpass.getuser()
    return Principal(kind="local", id=f"local:{u}", name=u, scopes=SCOPES_ALL, roles=("admin",))


def from_token(entry: TokenEntry) -> Principal:
    """A token by itself. Someone's personal token has no rights that way: they're its owner's,
    who only the auth plug-in knows (``policy.personal``)."""
    if entry.owner is not None:
        return Principal(
            kind="token", id=f"token:{entry.id}", name=entry.name, token=entry, labs=(), projects=()
        )
    return Principal(
        kind="token",
        id=f"token:{entry.id}",
        name=entry.name,
        token=entry,
        scopes=frozenset(entry.scopes),
        labs=tuple(entry.labs) if entry.labs is not None else None,
        projects=tuple(entry.projects) if entry.projects is not None else None,
    )


@dataclass(frozen=True)
class Actor:
    """An audit actor that isn't a caller: the daemon itself, or a forge comment's author."""

    kind: Literal["system", "forge"]
    id: str
    name: str


SYSTEM = Actor(kind="system", id="system", name="hillab")


def forge_actor(provider: str, login: str, author_id: str | int | None = None) -> Actor:
    """A forge comment's author. With the forge's immutable ``author_id`` the actor's id is
    ``forge:<provider>:id/<author_id>``, so a rename can't hide who it was; without it, the
    login (``forge:<provider>:<login>``)."""
    ident = f"id/{author_id}" if author_id not in (None, "") else login
    return Actor(kind="forge", id=f"forge:{provider}:{ident}", name=login)

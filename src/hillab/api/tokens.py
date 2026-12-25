"""API tokens for the TCP listener (decision D14).

Tokens live in ``<home>/tokens.json`` (mode 0600), stored as SHA-256 hashes: the secret is shown
once, at creation. Each token has scopes:

* ``read``: every GET.
* ``submit``: start runs.
* ``lab``: station operations (requalify, drain, leases, overrides, approvals, repro).
* ``agent``: a ``hillab agent`` registering its stations (and nothing else).
* ``admin``: everything, including shutting the daemon down.

A token may also be restricted (decision 0014): ``labs`` (the labs whose stations it changes,
registers or sees) and ``projects`` (the projects it runs, overrides, approves and sees). None
means every one; a token restricted to labs acts for no project unless it lists some.

A token may expire (``expires_at``): from then on it's refused, and stays listed until it's
revoked. ``created_by`` says who made it (decision 0043). A token made by another token never
outlives it: it can't expire later, and revoking the first revokes it too.

A person makes ``personal`` tokens for themselves (decision 0043, section 11): ``owner`` says whose.
One may do what its owner may at the time of each request, within its scopes, labs and projects.
The auth plug-in works that out; here such a token has no rights. It always expires.

The coordinator and ``hil token`` both write the file, so each change is read, made and written
under a file lock. Readers take none: the file is replaced whole.

The Unix socket needs no token: only the daemon's user can open it.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel, Field

from hillab.util.fs import atomic_write_text, file_lock
from hillab.util.ids import new_id
from hillab.util.timefmt import iso, utcnow

if TYPE_CHECKING:
    from hillab.audit import AuditUnavailable
    from hillab.principal import Principal

log = logging.getLogger("hillab.tokens")

SCOPES = ("read", "submit", "lab", "agent", "admin")
PREFIX = "hlt_"  # recognizable in logs and secret scanners
USED_EVERY_S = 60.0  # last_used_at is written at most this often for each token
MAX_DAYS = 3650
PERSONAL_DAYS = 90  # how long a personal token lasts unless its maker says
PERSONAL_MAX_DAYS = 365
MAX_PERSONAL = 50  # each person's: every request reads the file
EXPIRES_SOON = timedelta(days=14)  # when token_warnings starts to say so


class CreatedBy(BaseModel):
    """Who made a token: a ``Principal``'s name and id."""

    name: str
    id: str


class TokenEntry(BaseModel):
    id: str
    name: str
    scopes: list[str]
    sha256: str
    created_at: str
    last_used_at: str | None = None
    labs: list[str] | None = None
    projects: list[str] | None = None
    # both None for a token from before they were kept
    expires_at: str | None = None  # None: never
    created_by: CreatedBy | None = None
    owner: CreatedBy | None = None  # a personal token's person

    def expiry(self) -> datetime | None:
        """When it expires, None: never. A date that can't be read has passed: never a token
        that lasts for ever by mistake."""
        if self.expires_at is None:
            # a personal token always expires: one that doesn't say when was edited by hand
            return None if self.owner is None else datetime.min.replace(tzinfo=UTC)
        try:
            t = datetime.fromisoformat(self.expires_at)
        except ValueError:
            return datetime.min.replace(tzinfo=UTC)
        return t if t.tzinfo is not None else t.replace(tzinfo=UTC)

    def is_owners(self, other: TokenEntry) -> bool:
        """Is it a personal token of the same person as ``other``?"""
        return (
            self.owner is not None and other.owner is not None and self.owner.id == other.owner.id
        )

    def expired(self) -> bool:
        t = self.expiry()
        return t is not None and t <= utcnow()

    def view(self) -> dict[str, Any]:
        """What may be shown of it: everything but the hash."""
        return {**self.model_dump(exclude={"sha256"}), "expired": self.expired()}

    def brief(self) -> dict[str, Any]:
        """Enough to recognize it by, in a list of tokens to revoke."""
        return self.model_dump(include={"id", "name", "last_used_at", "expires_at"})


class MadeBy(NamedTuple):
    """The tokens one person made, themselves or with a token they made."""

    left: list[TokenEntry]  # work whatever becomes of the person
    paused: list[TokenEntry]  # their personal ones: work only while they may log in
    expired: list[TokenEntry]  # of either kind


class TokenFile(BaseModel):
    schema_version: str = "1"
    tokens: list[TokenEntry] = Field(default_factory=list)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class TokenRegistry:
    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> TokenFile:
        try:
            return TokenFile.model_validate_json(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return TokenFile()

    @contextmanager
    def _change(self, *, wait: bool = True) -> Iterator[TokenFile]:
        """The file as it is now, to change in place: written when the block ends, not if it
        raises or changes nothing. No other thread or process writes it meanwhile."""
        with file_lock(self.path.with_suffix(".lock"), wait=wait):
            data = self._load()
            before = data.model_dump_json(indent=2)
            yield data
            after = data.model_dump_json(indent=2)
            if after != before:
                atomic_write_text(self.path, after)  # 0600: a temporary file's mode

    def create(
        self,
        name: str,
        scopes: list[str],
        *,
        labs: list[str] | None = None,
        projects: list[str] | None = None,
        expires_in: timedelta | None = None,
        by: Principal | None = None,
        personal: bool = False,
        record: Callable[[TokenEntry], None] | None = None,
    ) -> tuple[TokenEntry, str]:
        """A new token and its secret. ``by``: who asks; for a token, ``policy.check_new_token``
        decides (Forbidden) from what the file says of it now. ``record`` writes the audit
        event before the token is saved: if it raises, there is no token. ``personal``: for
        ``by``, a person, to use as themselves."""
        bad = [s for s in scopes if s not in SCOPES]
        if bad or not scopes:
            raise ValueError(f"scopes must be some of {', '.join(SCOPES)} (got {scopes})")
        if "admin" in scopes and (labs is not None or projects is not None):
            raise ValueError("an admin token can't be restricted to labs or projects")
        if personal:
            _check_personal(scopes, expires_in, by)
        if expires_in is not None and not timedelta(0) < expires_in <= timedelta(days=MAX_DAYS):
            raise ValueError(f"a token must expire within {MAX_DAYS} days, or never")
        secret = PREFIX + secrets.token_urlsafe(32)
        now = utcnow()
        entry = TokenEntry(
            id=new_id("token"),
            name=name,
            scopes=sorted(set(scopes)),
            sha256=_hash(secret),
            created_at=iso(now),
            labs=sorted(set(labs)) if labs is not None else None,
            projects=sorted(set(projects)) if projects is not None else None,
            expires_at=iso(now + expires_in) if expires_in is not None else None,
            created_by=CreatedBy(name=by.name, id=by.id) if by is not None else None,
            owner=CreatedBy(name=by.name, id=by.id) if personal and by is not None else None,
        )
        with self._change() as data:
            if by is not None and by.kind == "token":
                from hillab import policy

                # as it is now: it may have been revoked since this request was let in
                maker = next((t for t in data.tokens if f"token:{t.id}" == by.id), None)
                policy.check_new_token(maker, entry)
            if personal and sum(t.is_owners(entry) for t in data.tokens) >= MAX_PERSONAL:
                raise ValueError(
                    f"you have {MAX_PERSONAL} personal tokens, the most there can be: revoke one "
                    "you don't use"
                )
            if record is not None:
                record(entry)
            data.tokens.append(entry)
        return entry, secret

    def list(self) -> list[TokenEntry]:
        return self._load().tokens

    def would_revoke(self, ref: str, *, by_name: bool = True) -> list[TokenEntry]:
        """What ``revoke`` would remove now. Changes nothing."""
        return _named(self._load().tokens, ref, by_name)

    def revoke(
        self, ref: str, *, by_name: bool = True, owner: str | None = None
    ) -> list[TokenEntry]:
        """Remove the token with this id (or, ``by_name``, every one with this name, but nobody's
        personal ones) and every token it made, and theirs. Returns those removed, those asked for
        first. ``owner``: only a personal token of this person's."""
        with self._change() as data:
            gone = _named(data.tokens, ref, by_name)
            if owner is not None and not (gone and gone[0].owner and gone[0].owner.id == owner):
                return []
            _drop(data, gone)
        return gone

    def made_by(self, person_id: str) -> MadeBy:
        """The tokens this person made: all that ``revoke_made_by`` would remove. Under the lock:
        one being made now is in it, or isn't made (its maker is checked again there)."""
        with self._change() as data:
            return _made_by(data.tokens, person_id)

    def revoke_made_by(self, person_id: str) -> list[TokenEntry]:
        """Remove what ``made_by`` lists, the expired ones too."""
        with self._change() as data:
            gone = _with_made(data.tokens, _makers(data.tokens, person_id))
            _drop(data, gone)
        return gone

    def find(self, secret: str) -> TokenEntry | None:
        """The token for this secret, expired or not. Never a caller's right: see ``check``."""
        digest = _hash(secret)
        found = None
        for t in self._load().tokens:
            if hmac.compare_digest(t.sha256, digest):
                found = t
        return found

    def good(self, token_id: str) -> bool:
        """Is this token (``token:<id>``) still there, and not expired? For a stream it opened."""
        try:
            entry = next((t for t in self._load().tokens if f"token:{t.id}" == token_id), None)
        except (OSError, ValueError):
            return False
        return entry is not None and not entry.expired()

    def check(self, secret: str) -> TokenEntry | None:
        """The token for this secret, or None: no such token, or it has expired. Records when it
        was last used, at most once a minute."""
        entry = self.find(secret)
        if entry is None or entry.expired():
            return None
        if _used_lately(entry):
            return entry
        try:
            with self._change(wait=False) as data:  # a request never waits to note its time
                # only ever a change to a token still there: a revocation since stays, and
                # refuses this request too
                entry = next((t for t in data.tokens if t.id == entry.id), None)
                if entry is not None:
                    entry.last_used_at = iso()
        except BlockingIOError:
            pass  # being changed now: the next request notes it
        except OSError as e:  # a full disk, say: the token is good all the same
            log.warning("can't record that a token was used: %s", e)
        return entry


def _with_made(tokens: list[TokenEntry], first: list[TokenEntry]) -> list[TokenEntry]:
    """``first``, then every token they made, and those made."""
    out, ids = list(first), {t.id for t in first}
    for t in out:  # grows as it goes: what each one made
        for made in tokens:
            if (
                made.id not in ids
                and made.created_by is not None
                and made.created_by.id == f"token:{t.id}"
            ):
                ids.add(made.id)
                out.append(made)
    return out


def _named(tokens: list[TokenEntry], ref: str, by_name: bool) -> list[TokenEntry]:
    # by name, not people's own tokens: anyone may name theirs after another
    return _with_made(
        tokens,
        [t for t in tokens if t.id == ref or (by_name and t.name == ref and t.owner is None)],
    )


def _makers(tokens: list[TokenEntry], person_id: str) -> list[TokenEntry]:
    return [t for t in tokens if t.created_by is not None and t.created_by.id == person_id]


def _made_by(tokens: list[TokenEntry], person_id: str) -> MadeBy:
    out = MadeBy([], [], [])
    for t in _with_made(tokens, _makers(tokens, person_id)):
        (out.expired if t.expired() else out.left if t.owner is None else out.paused).append(t)
    return out


def _drop(data: TokenFile, gone: list[TokenEntry]) -> None:
    ids = {t.id for t in gone}
    data.tokens = [t for t in data.tokens if t.id not in ids]


def _check_personal(scopes: list[str], expires_in: timedelta | None, by: Principal | None) -> None:
    from hillab.policy import PERSONAL_SCOPES

    if by is None or by.kind != "person" or by.token is not None:
        raise ValueError("only a person who logged in can make a personal token")
    if more := sorted(set(scopes) - PERSONAL_SCOPES):
        raise ValueError(
            f"a personal token can't have scope {more[0]!r}, only "
            f"{', '.join(s for s in SCOPES if s in PERSONAL_SCOPES)}"
        )
    if expires_in is None or expires_in > timedelta(days=PERSONAL_MAX_DAYS):
        raise ValueError(f"a personal token must expire within {PERSONAL_MAX_DAYS} days")


def _used_lately(entry: TokenEntry) -> bool:
    if entry.last_used_at is None:
        return False
    try:
        age = (utcnow() - datetime.fromisoformat(entry.last_used_at)).total_seconds()
    except (ValueError, TypeError):
        return False
    return 0 <= age < USED_EVERY_S  # a time still to come (the clock was set back) is corrected


def audit_created(entry: TokenEntry, who: Principal) -> None:
    """``token.created``, for ``TokenRegistry.create``'s ``record``. Required (decision 0016):
    raises AuditUnavailable, and a token nobody can account for isn't made."""
    from hillab import audit

    audit.emit(
        "token.created",
        actor=who,
        subject=audit.Subject("token", entry.id),
        name=entry.name,
        scopes=list(entry.scopes),
        labs=entry.labs,
        projects=entry.projects,
        expires_at=entry.expires_at,
        **_whose(entry),
    )


def _whose(entry: TokenEntry) -> dict[str, Any]:
    return {"owner": entry.owner.id} if entry.owner is not None else {}


def audit_revoked(gone: list[TokenEntry], who: Principal) -> AuditUnavailable | None:
    """``token.revoked`` for each token ``TokenRegistry.revoke`` removed. Refusing to take access
    away would be worse than an unrecorded revocation, so they're gone already: returns why one
    isn't recorded, for the caller to say loudly."""
    from hillab import audit

    why = None
    for t in gone:
        # one that went because the token that made it did
        made_by = _whose(t)
        if t.created_by is not None and t.created_by.id in {f"token:{g.id}" for g in gone}:
            made_by["made_by"] = t.created_by.id
        try:
            audit.emit(
                "token.revoked",
                actor=who,
                subject=audit.Subject("token", t.id),
                name=t.name,
                **made_by,
            )
        except audit.AuditUnavailable as e:
            why = e
    return why


def allows(entry: TokenEntry, scope: str) -> bool:
    return "admin" in entry.scopes or scope in entry.scopes


def may_lab(entry: TokenEntry | None, lab: str) -> bool:
    """May this token act on (or see) this lab's stations? None: the Unix socket's caller."""
    return entry is None or entry.labs is None or lab in entry.labs


def may_project(entry: TokenEntry | None, project: str | None) -> bool:
    """May this token act for (or see) this project's runs? A token restricted to labs acts for
    none unless it lists them. ``project`` None: a local directory's run, the operator's own."""
    if entry is None:
        return True
    if entry.projects is not None:
        return project is not None and project in entry.projects
    return entry.labs is None


def restricted(entry: TokenEntry | None) -> bool:
    return entry is not None and (entry.labs is not None or entry.projects is not None)


def token_warnings(config: Any, tokens: Path) -> list[str]:
    """Tokens (``tokens.json``) that name a project or lab the config doesn't know, that expire
    soon or that have expired."""
    from hillab.home import repo_project

    try:
        entries = TokenRegistry(tokens).list()
    except (OSError, ValueError):
        return []
    projects = {repo_project(r) for r in config.repos}
    labs = {lab.id for lab in config.labs}
    out: list[str] = []
    for t in entries:
        if t.owner is not None:
            continue  # its owner's to look after, not the operator's
        for p in t.projects or []:
            if p not in projects:
                out.append(f"token {t.name!r} names project {p!r}, which no repo is")
        for lab in t.labs or []:
            if lab not in labs:
                out.append(f"token {t.name!r} names lab {lab!r}, which labs: doesn't list")
        if t.expired():
            out.append(
                f"token {t.name!r} ({t.id}) expired on {day(t.expires_at)}: whatever uses it is "
                f"refused. Revoke it with `hil token revoke {t.id}`"
            )
        elif (left := expires_soon(t)) is not None:
            out.append(
                f"token {t.name!r} ({t.id}) expires {left}, on {day(t.expires_at)}: make a new "
                "one before then"
            )
    return out


def expires_soon(entry: TokenEntry) -> str | None:
    """How long it has left ("in 3 days"), if that's under two weeks."""
    t = entry.expiry()
    left = t - utcnow() if t is not None else None
    if left is None or not timedelta(0) < left <= EXPIRES_SOON:
        return None
    if left.days == 0:
        return "in less than a day"
    return f"in {left.days} day{'s' if left.days > 1 else ''}"


def day(when: str | None) -> str:
    """A time in the file as its date (UTC)."""
    return (when or "")[:10]

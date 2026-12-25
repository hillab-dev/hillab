"""Who has which role, who is suspended and who was let in by an invitation (decision 0043).

Kept in ``<home>/auth/access.json`` (0600), changed only through ``AccessFile``: the coordinator's
``/access`` routes and the ``hil access`` commands both use it, so each write takes a file lock.
Readers see one whole version (atomic replace). It isn't in the database, which is a rebuildable
index that no backup holds.

Whether someone may make a change is ``hillab.policy``'s question, and recording it is the
caller's (``audit.emit``). This module keeps the file consistent and never locks everyone out.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from hillab.util.fs import atomic_write_text, file_lock
from hillab.util.ids import new_id
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.home import Home

Role = Literal["viewer", "developer", "maintainer", "lab-admin", "admin"]
PROJECT_ROLES: tuple[Role, ...] = ("viewer", "developer", "maintainer")


class AccessError(ValueError):
    """A change that can't be made, with the reason to show. ``code`` is for programs."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Grant(BaseModel):
    """One role for one subject: ``project`` for viewer, developer and maintainer, ``lab`` for
    lab-admin, neither for admin."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: new_id("grant"))
    # as in decision 0016, 4.2. A person picked from the list is their immutable id
    # (github:id/583231); a name typed before they log in is pinned at its first match.
    subject: str
    label: str | None = None  # what to call an id subject: "github:alice"
    role: Role
    project: str | None = None
    lab: str | None = None
    by: str  # the giver's name, and stable id
    by_id: str
    at: str = Field(default_factory=iso)
    via: str = "manual"  # manual, import, apply or invite:<id>

    @model_validator(mode="after")
    def _place(self) -> Self:
        want = (self.role in PROJECT_ROLES, self.role == "lab-admin")
        if (self.project is not None, self.lab is not None) != want:
            raise ValueError(f"{self.role}: a project role names a project, lab-admin a lab")
        if self.subject == "*" and self.role != "viewer":
            raise ValueError('"*" (everyone who may log in) can only be a viewer')
        return self

    @property
    def place(self) -> tuple[str, str]:
        """Where it applies. A subject has at most one grant in each place."""
        if self.project is not None:
            return ("project", self.project)
        return ("lab", self.lab) if self.lab is not None else ("all", "")


class Suspension(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: str  # "<provider>:id/<subject>", as Principal.id
    label: str
    reason: str | None = None
    by: str
    by_id: str
    at: str = Field(default_factory=iso)


class Admission(BaseModel):
    """Someone an invitation lets past the provider's allow-list. ``project``: the invitation was
    a maintainer's, so it opens that project only (``AccessData.guest_rule``)."""

    model_config = ConfigDict(extra="forbid")
    person_id: str
    label: str
    invite: str
    project: str | None = None
    at: str = Field(default_factory=iso)


class Invite(BaseModel):
    """An open invitation: the link's secret is kept only as a hash. Deleted once accepted,
    cancelled or expired."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: new_id("invite"))
    sha256: str
    role: Role
    project: str | None = None
    lab: str | None = None
    note: str | None = None  # who it's for, in the admin's words
    by: str
    by_id: str
    created_at: str = Field(default_factory=iso)
    expires_at: str


class AccessData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = "1"
    grants: list[Grant] = Field(default_factory=list)
    suspended: list[Suspension] = Field(default_factory=list)
    admitted: list[Admission] = Field(default_factory=list)
    invites: list[Invite] = Field(default_factory=list)
    # person id -> when `hil access restore` lifted a suspension (seconds since the epoch): it
    # can't end sessions itself, so those from before then don't count
    restored: dict[str, float] = Field(default_factory=dict)

    def suspension(self, person_id: str) -> Suspension | None:
        return next((s for s in self.suspended if s.person_id == person_id), None)

    def is_admitted(self, person_id: str) -> bool:
        return any(a.person_id == person_id for a in self.admitted)

    def guest_in(self, person_id: str) -> frozenset[str] | None:
        """The projects whose maintainers let this person in, if nobody else did (None: they
        aren't a guest)."""
        by = [a.project for a in self.admitted if a.person_id == person_id]
        return frozenset(p for p in by if p is not None) if by and None not in by else None

    def guest_rule(self, person_id: str) -> Callable[[Grant], bool] | None:
        """Which grants count for a guest (None: they aren't one). A maintainer speaks for their
        own project only. So whatever the person had elsewhere before stays asleep: leaving the
        org ended it, and the maintainer can't know of it. What they're given by name after that
        counts, but not ``"*"``."""
        guest = self.guest_in(person_id)
        if guest is None:
            return None
        since = min(_time(a.at) for a in self.admitted if a.person_id == person_id)
        return lambda g: g.project in guest or (g.subject != "*" and _time(g.at) > since)

    def grant(self, grant_id: str) -> Grant | None:
        return next((g for g in self.grants if g.id == grant_id), None)


def _time(at: str) -> float:
    try:
        return datetime.fromisoformat(at).timestamp()
    except ValueError:  # edited by hand: as old as can be
        return 0.0


class AccessFile:
    """The file. ``read`` for a look; ``change`` to read, change and write it under the lock."""

    _threads = threading.RLock()  # flock is per open file: this keeps one process's threads apart

    def __init__(self, path: Path):
        self.path = path
        self._cache: tuple[tuple[int, int, int], AccessData] | None = None

    @classmethod
    def at(cls, home: Home | Path) -> Self:
        root = home if isinstance(home, Path) else home.root
        return cls(root / "auth" / "access.json")

    def read(self) -> AccessData:
        """The file as it is now. Don't change what it returns: use ``change``. A file that
        can't be read raises: nobody gets a role from a guess, or loses a suspension to one."""
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return AccessData()
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        cached = self._cache  # once: another thread's change() may clear it
        if cached is None or cached[0] != key:
            cached = self._cache = (key, self._load())
        return cached[1]

    def _load(self) -> AccessData:
        try:
            return AccessData.model_validate_json(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return AccessData()

    @contextmanager
    def change(
        self, *, config_admins: bool, works: Callable[[AccessData, Grant], bool] | None = None
    ) -> Iterator[AccessData]:
        """The data to change in place; written when the block ends, not if it raises. So emit
        a required audit event inside the block for a grant: no event, no grant.

        ``config_admins``: whether ``auth.admins`` in config names anyone. If not, a change that
        takes away the last admin is refused (``last_admin``). ``works``: whether an admin
        grant can let anyone in (``known.works``); one that can't doesn't count as an admin."""
        with self._threads:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with file_lock(self.path.with_suffix(".lock")):
                data = self._load()
                had = admins_there(data, works)
                people = {subject_key(g.subject) for g in data.grants}
                yield data
                _forget_admissions(data, people)
                AccessData.model_validate(data.model_dump())  # what's written can be read
                if not config_admins:
                    check_admin_left(had, data, works)
                atomic_write_text(self.path, data.model_dump_json(indent=2) + "\n")
                self.path.chmod(0o600)
                self._cache = None


def _forget_admissions(data: AccessData, before: set[str]) -> None:
    """Whoever just lost the last role of their own loses the way past the allow-list that came
    with it, or they'd still get in and see what ``"*"`` may."""
    now = {subject_key(g.subject) for g in data.grants}
    data.admitted[:] = [
        a
        for a in data.admitted
        if not (names := {a.person_id, subject_key(a.label)}) & before or names & now
    ]


def why_unreadable(e: Exception) -> str:
    """An error without the input pydantic quotes: these files hold hashes and secrets."""
    if not isinstance(e, ValidationError):
        return str(e)
    out = []
    for x in e.errors(include_url=False, include_input=False):
        at = ".".join(str(p) for p in x["loc"])
        msg = x["msg"].removeprefix("Value error, ")
        out.append(f"{at}: {msg}" if at else msg)
    return "\n".join(out)


def has_admin(data: AccessData, works: Callable[[AccessData, Grant], bool] | None = None) -> bool:
    """A person's own admin grant, not suspended. A group doesn't count: it may be empty."""
    # a grant may name them by login, a suspension always by id: its label is the login
    ids = {s.person_id for s in data.suspended}
    logins = {s.label.lower() for s in data.suspended}
    return any(
        g.role == "admin"
        and ":@" not in g.subject
        # never an id against a label: some providers let people choose a login like "id/7"
        and (g.subject not in ids if ":id/" in g.subject else g.subject.lower() not in logins)
        and (works is None or works(data, g))
        for g in data.grants
    )


Works = Callable[[AccessData, Grant], bool]


def admins_there(data: AccessData, works: Works | None) -> tuple[bool, bool]:
    """Is there an admin, and is there one whose grant can let them in?"""
    return has_admin(data), has_admin(data, works)


def check_admin_left(had: tuple[bool, bool], data: AccessData, works: Works | None) -> None:
    """Refuse a change that takes away the last admin; ``had``: ``admins_there`` before it."""
    if any(a and not b for a, b in zip(had, admins_there(data, works), strict=True)):
        raise AccessError(
            "last_admin", "that would leave no admin: make someone else an admin first"
        )


def subject_key(text: str) -> str:
    """What makes two subjects the same: logins and groups ignore case; an immutable id
    (``corp:id/<sub>``) doesn't."""
    return text if ":id/" in text else text.lower()


def same_subject(a: str, b: str) -> bool:
    return subject_key(a) == subject_key(b)


def put_grant(data: AccessData, new: Grant) -> Grant | None:
    """Add a grant in place of the subject's other one there, which is returned."""
    old = next(
        (g for g in data.grants if same_subject(g.subject, new.subject) and g.place == new.place),
        None,
    )
    data.grants[:] = [g for g in data.grants if g is not old] + [new]
    return old


def take_grant(data: AccessData, grant_id: str) -> Grant:
    g = data.grant(grant_id)
    if g is None:
        raise AccessError("no_grant", f"no grant {grant_id}: it may be gone already")
    data.grants.remove(g)
    return g

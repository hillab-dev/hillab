"""People's roles from config (decision 0016, section 4.2).

A subject names who a role is for: ``<provider>:<login>``, ``<provider>:@<org>/<team>``,
``<provider>:@<group>``, ``<provider>:id/<n>`` (the provider's immutable id) or ``"*"`` (anyone
who may log in; viewer only). Logins and groups compare case-insensitively; email is never a
subject.

``grants(principal, config)`` gives a person its roles: the union of every entry it matches,
with no deny rules. With login configured and no match, a person has no rights at all.

The first time a login or group name matches, it is pinned to the provider's immutable id in
``<home>/auth/pins.json``. Later, the same name with another id gets no role, and the audit log
gets ``auth.pin_mismatch``: a rename loses access, it never grants it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

from hillab.principal import SCOPES_ALL, Principal
from hillab.util.fs import atomic_write_text

if TYPE_CHECKING:
    from hillab.home import Config, Home

log = logging.getLogger("hillab.roles")

from hillab.policy import LEVELS  # noqa: E402 (core's)

ROLE_OF_LEVEL = {v: k for k, v in LEVELS.items()}

_PROVIDER = r"[a-z][a-z0-9-]{0,31}"
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
_SUBJECT = re.compile(
    rf"^(?P<provider>{_PROVIDER}):(?:"
    rf"id/(?P<id>[^\s/][^\s]{{0,254}})"
    rf"|@(?P<group>{_NAME}(?:/{_NAME})*)"
    rf"|(?P<login>{_NAME})"
    r")$"
)


@dataclass(frozen=True)
class Subject:
    """A parsed subject. ``kind`` any: ``"*"``."""

    kind: Literal["any", "login", "group", "id"]
    provider: str = ""
    name: str = ""  # the login, the group ("org" or "org/team"), or the id

    @property
    def pin_key(self) -> str:
        """The key a name is pinned under (lower case): ``github:alice``, ``github:@acme/fw``."""
        at = "@" if self.kind == "group" else ""
        return f"{self.provider}:{at}{self.name.lower()}"


def parse_subject(text: str) -> Subject:
    """Parse a subject; ValueError says what's wrong."""
    if text == "*":
        return Subject("any")
    if not isinstance(text, str) or "@" in text.split(":", 1)[-1].lstrip("@"):
        raise ValueError(f"{text!r} is not a subject (subjects never match on email)")
    m = _SUBJECT.match(text)
    if m is None:
        raise ValueError(
            f"{text!r} is not a subject: use <provider>:<login>, <provider>:@<org>/<team>, "
            '<provider>:@<group>, <provider>:id/<n> or "*"'
        )
    provider = m["provider"]
    if m["id"] is not None:
        return Subject("id", provider, m["id"])
    if m["group"] is not None:
        return Subject("group", provider, m["group"])
    return Subject("login", provider, m["login"])


# ------------------------------------------------------------------ pins
class Pins:
    """Names pinned to the provider's immutable ids, in ``<home>/auth/pins.json`` (0600)."""

    _lock = threading.Lock()
    writes = True  # a first match pins, and a mismatch goes to the audit log

    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def at(cls, home: Home | Path) -> Self:
        root = home if isinstance(home, Path) else home.root
        return cls(root / "auth" / "pins.json")

    def load(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def check(self, key: str, ident: str) -> str | None:
        """Pin ``key`` to ``ident`` the first time; the id it's pinned to if that's another one
        (None: it matches)."""
        with self._lock:
            pins = self.load()
            pinned = pins.get(key)
            if pinned is not None:
                return None if pinned == ident else pinned
            pins[key] = ident
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps(pins, indent=2, sort_keys=True) + "\n")
            self.path.chmod(0o600)
            return None


class PinsSnapshot(Pins):
    """The pins as they are now, for looking at people's roles: a name not pinned yet matches,
    as it would for the first person to use it, but nothing is pinned."""

    writes = False

    def __init__(self, path: Path):
        super().__init__(path)
        self._now = self.load()

    def check(self, key: str, ident: str) -> str | None:
        pinned = self._now.get(key)
        return None if pinned is None or pinned == ident else pinned


# ------------------------------------------------------------------ matching
class _Matcher:
    def __init__(self, p: Principal, pins: Pins | None):
        self.p = p
        self.pins = pins
        self.pinned_to_another: set[str] = set()  # subjects refused for their pin
        self.provider = (p.provider or "").lower()
        self.login = (p.login or "").lower()
        self.groups: dict[str, str] = {}
        for name, gid in p.groups:
            self.groups.setdefault(name.lower(), gid)
        self._seen: dict[str, bool] = {}

    def __call__(self, text: str) -> bool:
        if text not in self._seen:
            self._seen[text] = self._match(text)
        return self._seen[text]

    def _match(self, text: str) -> bool:
        try:
            s = parse_subject(text)
        except ValueError:
            return False
        if s.kind == "any":
            return True
        if s.provider != self.provider:
            return False
        if s.kind == "id":
            return self.p.subject is not None and self.p.subject == s.name
        if s.kind == "login":
            if not self.login or s.name.lower() != self.login:
                return False
            return self._pinned(text, s, self.p.subject)
        gid = self.groups.get(s.name.lower())
        return gid is not None and self._pinned(text, s, gid)

    def _pinned(self, text: str, s: Subject, ident: str | None) -> bool:
        if not ident:
            return False  # no immutable id: nothing to pin to, so no match
        if self.pins is None:
            return True
        other = self.pins.check(s.pin_key, ident)
        if other is None:
            return True
        self.pinned_to_another.add(text)
        if not self.pins.writes:
            return False
        log.warning(
            "%s: %s is pinned to id %s, not %s: no role from it",
            self.p.name,
            s.pin_key,
            other,
            ident,
        )
        try:
            from hillab import audit

            audit.emit(
                "auth.pin_mismatch",
                actor=self.p,
                subject=audit.Subject("person", self.p.id),
                name=s.pin_key,
                pinned_id=other,
                seen_id=ident,
            )
        except Exception as e:  # best effort
            log.warning("audit auth.pin_mismatch: %s", e)
        return False


def _scopes(levels: dict[str, int], lab_admin: set[str]) -> frozenset[str]:
    """Token scopes a person's roles roughly stand for (for code that looks at scopes; the
    policy decides from the roles themselves). Never ``admin``."""
    top = max(levels.values(), default=0)
    out: set[str] = set()
    if top >= 1 or lab_admin:
        out.add("read")
    if top >= 2:
        out |= {"submit", "lab"}
    if lab_admin:
        out.add("lab")
    return frozenset(out)


@dataclass(frozen=True)
class Source:
    """A config entry that gives a role: ``repos[0].roles.maintainer[1]`` and its subject."""

    path: str
    subject: str


@dataclass(frozen=True)
class Grant:
    """A role someone has, where (a project; for ``lab-admin`` a lab; for ``admin`` None), and
    the config entries it comes from."""

    role: str
    where: str | None
    sources: tuple[Source, ...]

    def json(self) -> dict[str, Any]:
        lab = self.role == "lab-admin"
        return {
            "role": self.role,
            "project": None if lab else self.where,
            "lab": self.where if lab else None,
            "from": [
                {
                    "path": s.path,
                    "subject": s.subject,
                    # from a team, org or group: as of the person's last login
                    "group": parse_subject(s.subject).kind == "group",
                }
                for s in self.sources
            ],
        }


def _granted(config: Config, match: _Matcher, *, every: bool) -> list[Grant]:
    """What ``config`` gives the matcher's person: the one place that decides it. An admin has
    only that; otherwise the highest role in each project, and each lab they're lab-admin of.
    ``every``: name every entry that gives a role, not just the first."""

    def sources(path: str, subjects: list[str], *, star: bool = False) -> tuple[Source, ...]:
        found = []
        for i, s in enumerate(subjects):
            if (star or s != "*") and match(s):
                found.append(Source(f"{path}[{i}]", s))
                if not every:
                    break
        return tuple(found)

    if config.auth is None:
        return []
    if admin := sources("auth.admins", config.auth.admins):
        return [Grant("admin", None, admin)]

    from hillab.home import repo_project

    out: list[Grant] = []
    for i, repo in enumerate(config.repos):
        if repo.roles is None:
            continue
        for role in ("maintainer", "developer", "viewer"):
            path = f"repos[{i}].roles.{role}"
            if found := sources(path, getattr(repo.roles, role), star=role == "viewer"):
                out.append(Grant(role, repo_project(repo), found))
                break
    for i, lab in enumerate(config.labs):
        if found := sources(f"labs[{i}].admins", lab.admins):
            out.append(Grant("lab-admin", lab.id, found))
    return out


@dataclass(frozen=True)
class Explanation:
    grants: list[Grant]
    matched: frozenset[str]  # every subject in config that is this person
    pinned_to_another: frozenset[str]  # subjects that name them, but are pinned to another id


def explain(principal: Principal, config: Config, pins: PinsSnapshot) -> Explanation:
    """A person's roles as ``grants`` gives them, with where each comes from. Only reads."""
    match = _Matcher(principal, pins)
    found = _granted(config, match, every=True)
    matched = frozenset(text for _path, text, _star in subject_paths(config) if match(text))
    return Explanation(found, matched, frozenset(match.pinned_to_another))


def grants(principal: Principal, config: Config, *, home: Home | Path | None = None) -> Principal:
    """A person with its roles, scopes, labs and projects from ``config`` (others unchanged).

    ``roles``: ``"admin"``, or ``"<viewer|developer|maintainer>:<project>"`` (the highest per
    project) and ``"lab-admin:<lab>"``. ``projects``: those it may read; ``labs``: those it is
    lab-admin of (so a job on their stations is visible, as for a lab token). ``home``: where
    names are pinned (``<home>/auth/pins.json``); None: no pinning.
    """
    if principal.kind != "person":
        return principal
    none = replace(principal, roles=(), scopes=frozenset(), labs=(), projects=())
    if config.auth is None:
        return none
    match = _Matcher(principal, Pins.at(home) if home is not None else None)
    found = _granted(config, match, every=False)
    if any(g.role == "admin" for g in found):
        return replace(principal, roles=("admin",), scopes=SCOPES_ALL, labs=None, projects=None)
    lab_admin = {g.where for g in found if g.role == "lab-admin" and g.where}
    levels = {g.where: LEVELS[g.role] for g in found if g.role in LEVELS and g.where}
    roles = [f"{ROLE_OF_LEVEL[lv]}:{proj}" for proj, lv in sorted(levels.items())]
    roles += [f"lab-admin:{lab}" for lab in sorted(lab_admin)]
    return replace(
        principal,
        roles=tuple(roles),
        scopes=_scopes(levels, lab_admin),
        projects=tuple(sorted(levels)),
        labs=tuple(sorted(lab_admin)),
    )


# ------------------------------------------------------------------ config checks
_warned: set[str] = set()


def subject_paths(config: Config) -> list[tuple[str, str, bool]]:
    """Every subject in config: (path, subject, whether ``"*"`` is allowed there)."""
    out: list[tuple[str, str, bool]] = []
    if config.auth is not None:
        out += [(f"auth.admins[{i}]", s, False) for i, s in enumerate(config.auth.admins)]
    for i, repo in enumerate(config.repos):
        if repo.roles is None:
            continue
        for role in ("viewer", "developer", "maintainer"):
            for j, s in enumerate(getattr(repo.roles, role)):
                out.append((f"repos[{i}].roles.{role}[{j}]", s, role == "viewer"))
    for i, lab in enumerate(config.labs):
        out += [(f"labs[{i}].admins[{j}]", s, False) for j, s in enumerate(lab.admins)]
    return out


def subject_problem(text: str, config: Config, *, star_ok: bool) -> str | None:
    """What's wrong with a subject, in config or a new grant (None: nothing). ``star_ok``: it's
    for a viewer, who may be ``"*"``."""
    from hillab.service.auth.oidc import KINDS

    providers = {p.name: p for p in config.auth.providers} if config.auth is not None else {}
    try:
        s = parse_subject(text)
    except ValueError as e:
        return str(e)
    if s.kind == "any":
        return None if star_ok else '"*" (anyone who may log in) is allowed only in viewer'
    if s.provider not in providers:
        known = ", ".join(sorted(providers)) or "none"
        return f"{text!r} names provider {s.provider!r}, not one of auth.providers ({known})"
    if s.kind == "login" and not KINDS[providers[s.provider].kind].stable_logins:
        # an OIDC login is preferred_username: the provider may let people change it
        return (
            f"{text!r} is a login at OpenID Connect provider {s.provider!r}, which "
            f"isn't stable; use {s.provider}:id/<sub> (the ID token's sub) or a group, "
            f"{s.provider}:@<group>"
        )
    return None


def is_config_admin(principal: Principal, config: Config, pins: PinsSnapshot) -> bool:
    """Whether ``auth.admins`` names this person, by name, id or group."""
    match = _Matcher(principal, pins)
    return config.auth is not None and any(match(s) for s in config.auth.admins if s != "*")


def validate_config(config: Config) -> list[str]:
    """Errors in ``roles:``, lab ``admins:`` and ``auth.admins`` (config paths in each).
    Warnings are logged, once per process."""

    errors: list[str] = []
    if config.auth is None:
        for i, repo in enumerate(config.repos):
            if repo.roles is not None:
                errors.append(f"repos[{i}].roles: roles need login configured (auth:)")
        for i, lab in enumerate(config.labs):
            if lab.admins:
                errors.append(f"labs[{i}].admins: lab admins need login configured (auth:)")
        return errors

    for path, text, star_ok in subject_paths(config):
        if why := subject_problem(text, config, star_ok=star_ok):
            errors.append(f"{path}: {why}")
    # two repos with one project: Config refuses that itself (Config._unique_names)
    if not errors:
        for w in config_warnings(config):
            if w not in _warned:
                _warned.add(w)
                log.warning("config: %s", w)
    return errors


def config_warnings(config: Config) -> list[str]:
    """What's legal but probably not meant (logged by ``validate_config``)."""
    from hillab.home import repo_project

    out: list[str] = []
    if config.auth is None:
        return out
    if not config.auth.admins:
        out.append("auth.admins is empty: no person may manage tokens, sessions or the daemon")
    for i, repo in enumerate(config.repos):
        project = repo_project(repo)
        for action in ("approve", "override"):
            if "lab-admin" not in getattr(repo.policy, action):
                continue
            if not any(lab.admins and config.lab_allows(lab.id, project) for lab in config.labs):
                out.append(
                    f"repos[{i}].policy.{action}: lab-admin, but no lab with admins allows "
                    f"project {project!r}"
                )
    return out

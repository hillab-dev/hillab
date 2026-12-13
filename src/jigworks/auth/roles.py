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
from typing import TYPE_CHECKING, Any, Literal

from jigworks.auth.principal import SCOPES_ALL, Principal
from jigworks.util.fs import atomic_write_text

if TYPE_CHECKING:
    from jigworks.home import Config, Home

log = logging.getLogger("jigworks.roles")

LEVELS: dict[str, int] = {"viewer": 1, "developer": 2, "maintainer": 3}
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

    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def at(cls, home: Home | Path) -> Pins:
        root = home if isinstance(home, Path) else home.root
        return cls(root / "auth" / "pins.json")

    def load(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text())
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


# ------------------------------------------------------------------ matching
class _Matcher:
    def __init__(self, p: Principal, pins: Pins | None):
        self.p = p
        self.pins = pins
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
            return self._pinned(s, self.p.subject)
        gid = self.groups.get(s.name.lower())
        return gid is not None and self._pinned(s, gid)

    def _pinned(self, s: Subject, ident: str | None) -> bool:
        if not ident:
            return False  # no immutable id: nothing to pin to, so no match
        if self.pins is None:
            return True
        other = self.pins.check(s.pin_key, ident)
        if other is None:
            return True
        log.warning(
            "%s: %s is pinned to id %s, not %s: no role from it",
            self.p.name,
            s.pin_key,
            other,
            ident,
        )
        try:
            from jigworks import audit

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
    if any(match(s) for s in config.auth.admins if s != "*"):
        return replace(principal, roles=("admin",), scopes=SCOPES_ALL, labs=None, projects=None)

    from jigworks.home import repo_project

    levels: dict[str, int] = {}
    for repo in config.repos:
        if repo.roles is None:
            continue
        level = 0
        for role in ("maintainer", "developer", "viewer"):
            subjects = getattr(repo.roles, role)
            if any(match(s) for s in subjects if role == "viewer" or s != "*"):
                level = LEVELS[role]
                break
        if level:
            project = repo_project(repo)
            levels[project] = max(levels.get(project, 0), level)
    lab_admin = {lab.id for lab in config.labs if any(match(s) for s in lab.admins if s != "*")}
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


def _subject_paths(config: Config) -> list[tuple[str, str, bool]]:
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


def validate_config(config: Config) -> list[str]:
    """Errors in ``roles:``, lab ``admins:`` and ``auth.admins`` (config paths in each).
    Warnings are logged, once per process."""
    from jigworks.home import repo_project

    errors: list[str] = []
    if config.auth is None:
        for i, repo in enumerate(config.repos):
            if repo.roles is not None:
                errors.append(f"repos[{i}].roles: roles need login configured (auth:)")
        for i, lab in enumerate(config.labs):
            if lab.admins:
                errors.append(f"labs[{i}].admins: lab admins need login configured (auth:)")
        return errors

    providers = {p.name for p in config.auth.providers}
    oidc_providers = {p.name for p in config.auth.providers if p.kind == "oidc"}
    for path, text, star_ok in _subject_paths(config):
        try:
            s = parse_subject(text)
        except ValueError as e:
            errors.append(f"{path}: {e}")
            continue
        if s.kind == "any":
            if not star_ok:
                errors.append(f'{path}: "*" (anyone who may log in) is allowed only in viewer')
        elif s.provider not in providers:
            known = ", ".join(sorted(providers)) or "none"
            errors.append(
                f"{path}: {text!r} names provider {s.provider!r}, not one of auth.providers "
                f"({known})"
            )
        elif s.kind == "login" and s.provider in oidc_providers:
            # an OIDC login is preferred_username: the provider may let people change it
            errors.append(
                f"{path}: {text!r} is a login at OpenID Connect provider {s.provider!r}, which "
                f"isn't stable; use {s.provider}:id/<sub> (the ID token's sub) or a group, "
                f"{s.provider}:@<group>"
            )
    seen: dict[str, int] = {}
    for i, repo in enumerate(config.repos):
        project = repo_project(repo)
        if project in seen:
            errors.append(
                f"repos[{i}]: project {project!r} is also repos[{seen[project]}]'s; roles are "
                "per project, so give each repo its own project name"
            )
        seen.setdefault(project, i)
    if not errors:
        for w in config_warnings(config):
            if w not in _warned:
                _warned.add(w)
                log.warning("config: %s", w)
    return errors


def config_warnings(config: Config) -> list[str]:
    """What's legal but probably not meant (logged by ``validate_config``)."""
    from jigworks.home import repo_project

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


def token_warnings(config: Config, tokens: Path) -> list[str]:
    """Tokens (``tokens.json``) that name a project or lab the config doesn't know."""
    from jigworks.home import repo_project

    try:
        data: dict[str, Any] = json.loads(tokens.read_text())
    except (FileNotFoundError, ValueError):
        return []
    projects = {repo_project(r) for r in config.repos}
    labs = {lab.id for lab in config.labs}
    out: list[str] = []
    for t in data.get("tokens", []):
        for p in t.get("projects") or []:
            if p not in projects:
                out.append(f"token {t.get('name')!r} names project {p!r}, which no repo is")
        for lab in t.get("labs") or []:
            if lab not in labs:
                out.append(f"token {t.get('name')!r} names lab {lab!r}, which labs: doesn't list")
    return out

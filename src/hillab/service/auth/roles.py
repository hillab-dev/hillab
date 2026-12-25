"""People's roles, from the access file and ``auth.admins`` (decisions 0016, 4.2, and 0043).

A subject names who a role is for: ``<provider>:<login>``, ``<provider>:@<org>/<team>``,
``<provider>:@<group>``, ``<provider>:id/<n>`` (the provider's immutable id) or ``"*"`` (anyone
who may log in; viewer only). Logins and groups compare case-insensitively; email is never a
subject.

``grants(principal, config, home=...)`` gives a person its roles: the union of every grant it
matches in ``<home>/auth/access.json``, and ``auth.admins`` in config, with no deny rules.
``repos[].roles`` and ``labs[].admins`` give nothing (``moved_entries``). With login configured and no match, a person has no rights at all.

The first time a login or group name matches, it is pinned to the provider's immutable id in
``<home>/auth/pins.json``. Later, the same name with another id gets no role, and the audit log
gets ``auth.pin_mismatch``: a rename loses access, it never grants it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

from hillab.principal import SCOPES_ALL, Principal
from hillab.service.auth.access import AccessData, AccessFile, same_subject
from hillab.service.auth.access import Grant as Given
from hillab.util.fs import atomic_write_text
from hillab.util.text import esc

if TYPE_CHECKING:
    from hillab.home import Config, Home, ProviderConfig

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
    r")\Z"  # not $, which also matches before a last newline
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
    name = text.split(":", 1)[-1] if isinstance(text, str) else "@"
    # an id may hold an "@": it's what the provider calls the account, never matched as an email
    if not name.startswith("id/") and "@" in name.lstrip("@"):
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
        if not isinstance(data, dict):  # reading it as "no pins" would pin every name afresh
            raise ValueError(f"{self.path} isn't a table of names and ids")
        return {str(k): str(v) for k, v in data.items()}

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
def _unstable_logins(providers: list[ProviderConfig]) -> set[str]:
    """Providers whose login names people choose themselves (OpenID Connect's
    ``preferred_username``): such a login is never a subject."""
    from hillab.service.auth.oidc import KINDS

    return {p.name for p in providers if not KINDS[p.kind].stable_logins}


class _Matcher:
    def __init__(self, p: Principal, pins: Pins | None, config: Config):
        self.p = p
        self.pins = pins
        self.unstable = _unstable_logins(config.auth.providers if config.auth else [])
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
            if s.provider in self.unstable:
                return False  # refused when granted, but the provider's kind may have changed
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
            esc(self.p.name),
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
    """What gives a role: a grant in the access file, or an ``auth.admins`` entry's path."""

    subject: str
    path: str | None = None
    grant: Given | None = None

    def json(self) -> dict[str, Any]:
        g = self.grant
        return {
            "grant": g.id if g else None,
            "path": self.path,
            "subject": self.subject,
            # from a team, org or group: as of the person's last login
            "group": parse_subject(self.subject).kind == "group",
            "by": g.by if g else None,
            "at": g.at if g else None,
        }


@dataclass(frozen=True)
class Grant:
    """A role someone has, where (a project; for ``lab-admin`` a lab; for ``admin`` None), and
    what gives it to them."""

    role: str
    where: str | None
    sources: tuple[Source, ...]

    def json(self) -> dict[str, Any]:
        lab = self.role == "lab-admin"
        return {
            "role": self.role,
            "project": None if lab else self.where,
            "lab": self.where if lab else None,
            "from": [s.json() for s in self.sources],
        }


def _config_admin(config: Config, match: Callable[[str], bool], *, every: bool) -> list[Source]:
    """The ``auth.admins`` entries that are the matcher's person."""
    out: list[Source] = []
    for path, text in admin_paths(config):
        if text != "*" and match(text):
            out.append(Source(text, path=path))
            if not every:
                break
    return out


def _granted(
    config: Config,
    access: AccessData,
    match: Callable[[str], bool],
    *,
    every: bool,
    counts: Callable[[Given], bool] | None = None,
) -> list[Grant]:
    """What config and the access file give the matcher's person: the one place that decides
    it. An admin has only that; otherwise the highest role in each project, and each lab they're
    lab-admin of. A grant for a project or lab config doesn't have gives nothing. ``every``:
    name everything that gives a role, not just the first. ``counts``: which grants do for a
    guest (``AccessData.guest_rule``); ``auth.admins`` never does, as it was there before."""
    if config.auth is None:
        return []
    from hillab.home import repo_project

    there: dict[tuple[str, str], list[Given]] = {}
    for g in access.grants:
        there.setdefault((g.role, g.project or g.lab or ""), []).append(g)

    def sources(role: str, where: str = "") -> tuple[Source, ...]:
        found: list[Source] = []
        for g in there.get((role, where), []):
            if counts is not None and not counts(g):
                continue
            if (g.subject != "*" or role == "viewer") and match(g.subject):
                found.append(Source(g.subject, grant=g))
                if not every:
                    break
        return tuple(found)

    admin = tuple(_config_admin(config, match, every=every)) if counts is None else ()
    if every or not admin:
        admin += sources("admin")
    if admin:
        return [Grant("admin", None, admin)]

    out: list[Grant] = []
    for project in map(repo_project, config.repos):
        for role in ("maintainer", "developer", "viewer"):
            if found := sources(role, project):
                out.append(Grant(role, project, found))
                break
    for lab in config.labs:
        if found := sources("lab-admin", lab.id):
            out.append(Grant("lab-admin", lab.id, found))
    return out


@dataclass(frozen=True)
class Explanation:
    grants: list[Grant]
    matched: frozenset[str]  # every subject in auth.admins or a grant that is this person
    pinned_to_another: frozenset[str]  # subjects that name them, but are pinned to another id


def explain(
    principal: Principal, config: Config, pins: PinsSnapshot, access: AccessData
) -> Explanation:
    """A person's roles as ``grants`` gives them, with where each comes from. Only reads."""
    match = _Matcher(principal, pins, config)
    found = _granted(config, access, match, every=True, counts=access.guest_rule(principal.id))
    subjects = [s for _, s in admin_paths(config)] + [g.subject for g in access.grants]
    matched = frozenset(text for text in subjects if match(text))
    return Explanation(found, matched, frozenset(match.pinned_to_another))


def is_config_admin(principal: Principal, config: Config, pins: PinsSnapshot) -> bool:
    """Is this person in ``auth.admins``? Only reads."""
    return bool(_config_admin(config, _Matcher(principal, pins, config), every=False))


def of_subject(subject: str, config: Config, access: AccessData) -> list[Grant]:
    """What whoever ``subject`` names gets from it alone, and from ``"*"``: for a group, or a
    name nobody has logged in with. Only reads."""
    return _granted(config, access, lambda s: s == "*" or same_subject(s, subject), every=True)


def grants(
    principal: Principal,
    config: Config,
    *,
    home: Home | Path | None = None,
    access: AccessData | None = None,
) -> Principal:
    """A person with its roles, scopes, labs and projects (others unchanged).

    ``roles``: ``"admin"``, or ``"<viewer|developer|maintainer>:<project>"`` (the highest per
    project) and ``"lab-admin:<lab>"``. ``projects``: those it may read; ``labs``: those it is
    lab-admin of (so a job on their stations is visible, as for a lab token). ``home``: where
    the grants are and names are pinned (``<home>/auth/``); None: no pinning, and only
    ``auth.admins`` counts. ``access``: the grants, already read. A file that can't be read
    raises.
    """
    if principal.kind != "person" or config.auth is None:
        return with_roles(principal, [])
    if access is None:
        access = AccessFile.at(home).read() if home is not None else AccessData()
    match = _Matcher(principal, Pins.at(home) if home is not None else None, config)
    counts = access.guest_rule(principal.id)
    return with_roles(principal, _granted(config, access, match, every=False, counts=counts))


def with_roles(principal: Principal, found: list[Grant]) -> Principal:
    """``principal`` (a person; others unchanged) with these roles and what they stand for."""
    if principal.kind != "person":
        return principal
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
def admin_paths(config: Config) -> list[tuple[str, str]]:
    """The subjects in ``auth.admins``, the only ones config gives anything: (path, subject)."""
    admins = config.auth.admins if config.auth is not None else []
    return [(f"auth.admins[{i}]", s) for i, s in enumerate(admins)]


def subject_paths(config: Config) -> list[tuple[str, str, bool]]:
    """Every subject in config, those that give nothing any more too: (path, subject, whether
    ``"*"`` is allowed there)."""
    out: list[tuple[str, str, bool]] = [(path, s, False) for path, s in admin_paths(config)]
    for i, repo in enumerate(config.repos):
        if repo.roles is None:
            continue
        for role in ("viewer", "developer", "maintainer"):
            for j, s in enumerate(getattr(repo.roles, role)):
                out.append((f"repos[{i}].roles.{role}[{j}]", s, role == "viewer"))
    for i, lab in enumerate(config.labs):
        out += [(f"labs[{i}].admins[{j}]", s, False) for j, s in enumerate(lab.admins)]
    return out


def moved_entries(config: Config) -> list[tuple[str, str]]:
    """What ``repos[].roles`` and ``labs[].admins`` still hold: (path, subject). They give
    nothing since roles moved to the access file (decision 0043, section 6)."""
    admins = {path for path, _ in admin_paths(config)}
    return [(path, s) for path, s, _star in subject_paths(config) if path not in admins]


def start_refusal(config: Config) -> str | None:
    """Why the coordinator mustn't start with this config (None: it may): roles left in it give
    nothing, so starting would quietly take everyone's access away."""
    left = moved_entries(config)
    if not left:
        return None
    return (
        "config.yaml still gives people roles, which are now kept in the coordinator's access "
        "file:\n"
        + "".join(f"  {path}: {subject}\n" for path, subject in left)
        + "Run `hil access import` to move them there, take these entries out of config.yaml, "
        "then start the coordinator again."
    )


def is_unstable_login(text: str, config: Config) -> bool:
    """Is it a login at a provider that lets people change theirs? ``subject_problem`` refuses
    it; ``/access`` gives that refusal a code of its own."""
    try:
        s = parse_subject(text)
    except ValueError:
        return False
    providers = config.auth.providers if config.auth is not None else []
    return s.kind == "login" and s.provider in _unstable_logins(providers)


def subject_problem(text: str, config: Config, *, star_ok: bool) -> str | None:
    """What's wrong with a subject, in config or a new grant (None: nothing). ``star_ok``: it's
    for a viewer, who may be ``"*"``."""
    providers = config.auth.providers if config.auth is not None else []
    try:
        s = parse_subject(text)
    except ValueError as e:
        return str(e)
    if s.kind == "any":
        return None if star_ok else '"*" (anyone who may log in) is allowed only in viewer'
    if s.provider not in {p.name for p in providers}:
        known = ", ".join(sorted(p.name for p in providers)) or "none"
        return f"{text!r} names provider {s.provider!r}, not one of auth.providers ({known})"
    if is_unstable_login(text, config):
        # an OIDC login is preferred_username: the provider may let people change it
        from hillab.service.auth.oidc import KINDS

        hint = next(KINDS[p.kind].id_hint for p in providers if p.name == s.provider)
        return (
            f"{text!r} is a login at OpenID Connect provider {s.provider!r}, which "
            f"isn't stable; use {s.provider}:id/{hint} or a group, "
            f"{s.provider}:@<group>"
        )
    kind = next(p.kind for p in providers if p.name == s.provider)
    if s.kind == "id" and kind == "entra" and s.name != s.name.lower():
        # a login stores it in lower case, and an id is compared as it is
        return f"{text!r}: write the object id in lower case: {s.provider}:id/{s.name.lower()}"
    return None


def validate_config(config: Config) -> list[str]:
    """Errors in ``auth.admins``, and in the ``roles:`` and lab ``admins:`` that ``hil access
    import`` reads (config paths in each)."""
    errors: list[str] = []
    if config.auth is None:
        for i, repo in enumerate(config.repos):
            if repo.roles is not None:
                errors.append(f"repos[{i}].roles: roles need login configured (auth:)")
        for i, lab in enumerate(config.labs):
            if lab.admins:
                errors.append(f"labs[{i}].admins: lab admins need login configured (auth:)")
        return errors
    # two repos with one project: Config refuses that itself (Config._unique_names)
    for path, text, star_ok in subject_paths(config):
        if why := subject_problem(text, config, star_ok=star_ok):
            errors.append(f"{path}: {why}")
    return errors


def access_warnings(config: Config, access: AccessData) -> list[str]:
    """What's legal but probably not meant (logged when the coordinator starts)."""
    from hillab.home import repo_project

    out: list[str] = []
    if config.auth is None:
        return out
    if not config.auth.admins and not any(g.role == "admin" for g in access.grants):
        out.append(
            "nobody is an admin (auth.admins is empty and no grant gives it): only the Unix "
            "socket and admin tokens may manage access, tokens, sessions or the daemon"
        )
    with_admin = {g.lab for g in access.grants if g.role == "lab-admin"}
    for i, repo in enumerate(config.repos):
        project = repo_project(repo)
        for action in ("approve", "override"):
            if "lab-admin" not in getattr(repo.policy, action):
                continue
            if not any(
                lab.id in with_admin and config.lab_allows(lab.id, project) for lab in config.labs
            ):
                out.append(
                    f"repos[{i}].policy.{action}: lab-admin, but no lab with a lab-admin allows "
                    f"project {project!r}"
                )
    return out

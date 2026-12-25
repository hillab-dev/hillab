"""Every authorization check (decision 0016, section 4.4).

Routes declare their action with ``need(action)`` and call the functions here; nothing else
decides who may do what. For tokens and the Unix socket these reproduce the checks before
M4 exactly (scopes, and decision 0014's labs and projects). For people they follow the action
table of section 4.1, from the roles ``roles.grants`` gave them:

* ``viewer``, ``developer``, ``maintainer`` of a project, each including the one before;
* ``lab-admin`` of a lab;
* ``admin``: everything, as the Unix socket.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from hillab.principal import Actor, Principal

if TYPE_CHECKING:
    from hillab.api.tokens import TokenEntry
    from hillab.home import Config, ProjectPolicy, RepoConfig
    from hillab.records.models import RunRecord
    from hillab.records.writer import ResultsTree

# a person's role in a project (decision 0016, section 4.1); the auth plug-in gives the roles
LEVELS: dict[str, int] = {"viewer": 1, "developer": 2, "maintainer": 3}

log = logging.getLogger("hillab.policy")

Action = Literal[
    "read",
    "submit",
    "rerun",
    "lease",
    "approve",
    "override",
    "station.operate",
    "agent.register",
    "tokens.manage",
    "sessions.manage",
    "access.manage",
    "access.project",
    "tokens.own",
    "secrets.read",
    "secrets.manage",
    "audit.read",
    "store.read",
    "shutdown",
]

# The token scope each action needs (unchanged for tokens).
ACTION_SCOPE: dict[str, str] = {
    "read": "read",
    "submit": "submit",
    "rerun": "lab",
    "lease": "lab",
    "approve": "lab",
    "override": "lab",
    "station.operate": "lab",
    "agent.register": "agent",
    "tokens.manage": "admin",
    "sessions.manage": "admin",
    "access.manage": "admin",
    "access.project": "admin",  # viewers and developers of a project (decision 0043, section 9)
    "tokens.own": "admin",  # one's own personal tokens: a person's, never a token's
    "secrets.read": "admin",
    "secrets.manage": "admin",
    "audit.read": "admin",
    "store.read": "admin",
    "shutdown": "admin",
}

# Actions that need a recent login (decision 0016, section 3.3)
FRESH: frozenset[str] = frozenset(
    {
        "approve",
        "override",
        "tokens.manage",
        "sessions.manage",
        "access.manage",
        "access.project",
        "tokens.own",
        "secrets.manage",
        "audit.read",
    }
)

# The scopes a personal token may have (decision 0043, section 11)
PERSONAL_SCOPES: frozenset[str] = frozenset({"read", "submit", "lab"})

# The roles a project's maintainer may give there and take away (decision 0043, section 9)
DELEGATED: frozenset[str] = frozenset({"viewer", "developer"})

# The audit kind a refused attempt at an action is recorded as (``outcome: refused``): the
# required kind the action leads to. A route whose request leads to another kind names it
# (``need(action, refused=...)``); reads aren't recorded.
REFUSED_AS: dict[str, str] = {
    "approve": "run.approved",
    "override": "run.overridden",
    "station.operate": "station.drained",
    "tokens.manage": "token.created",
    "sessions.manage": "auth.session_revoked",
    "access.manage": "access.granted",
    "access.project": "access.granted",
    "tokens.own": "token.created",
    "secrets.manage": "secret.set",
}
# ... and where a request's method leads to another kind
REFUSED_AS_BY_METHOD: dict[tuple[str, str], str] = {
    ("secrets.manage", "DELETE"): "secret.removed",
    ("access.manage", "DELETE"): "access.removed",
    ("access.project", "DELETE"): "access.removed",
    ("tokens.own", "DELETE"): "token.revoked",
    ("tokens.manage", "DELETE"): "token.revoked",
}


def refused_as(action: str, method: str) -> str | None:
    """The audit kind a refused ``method`` request for ``action`` is recorded as (None: not
    recorded; reads never are)."""
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    return REFUSED_AS_BY_METHOD.get((action, method)) or REFUSED_AS.get(action)


# People (decision 0016, section 4.1). The project role an action needs (1 viewer, 2 developer,
# 3 maintainer; None: no project role may) ...
PROJECT_LEVEL: dict[str, int | None] = {
    "read": 1,
    "submit": 2,
    "rerun": 2,
    "lease": 2,  # in labs that allow the project
    "approve": 3,  # by the project's policy (default)
    "override": 3,  # by the project's policy (default)
    "station.operate": None,
    "agent.register": None,
    "tokens.manage": None,
    "sessions.manage": None,
    "access.manage": None,
    "access.project": 3,  # which roles: check_give
    "tokens.own": 1,
    "secrets.read": 2,
    "secrets.manage": 3,
    "audit.read": 3,
    "store.read": None,
    "shutdown": None,
}
# ... and what a lab-admin may do in its own lab (approve and override: by the project's policy)
LAB_ADMIN: frozenset[str] = frozenset(
    {
        "read",
        "rerun",
        "lease",
        "approve",
        "override",
        "station.operate",
        "audit.read",
        "tokens.own",
    }
)


class Forbidden(Exception):
    """403, with the reason."""


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET: Any = _Unset()  # "not about a project (lab)": None means a local directory's run


# ------------------------------------------------------------------ the token checks (0014)
def scope_allows(p: Principal, scope: str) -> bool:
    return p.local or "admin" in p.scopes or scope in p.scopes


def may_lab(p: Principal, lab: str) -> bool:
    """May it act on (or see) this lab's stations? For a person: a lab it's lab-admin of (see
    ``may`` for the labs that allow its projects)."""
    return p.local or p.labs is None or lab in p.labs


def may_project(p: Principal, project: str | None) -> bool:
    """May it act for (or see) this project's runs? ``project`` None: a local directory's run,
    the operator's own. Restricted to labs: no project unless listed. For a person: a project
    it has a role in."""
    if p.local:
        return True
    if p.projects is not None:
        return project is not None and project in p.projects
    return p.labs is None


def restricted(p: Principal) -> bool:
    return not p.local and (p.labs is not None or p.projects is not None)


def _limited(token: TokenEntry) -> bool:
    return token.labs is not None or token.projects is not None


def reads_everything(p: Principal) -> bool:
    """May it read every project's runs and every lab's stations, a local directory's runs
    too? What the whole static report shows: the Unix socket, an admin, or a token with the
    read scope and no list of labs or projects."""
    if p.kind == "person":
        return "admin" in p.roles
    return p.local or (scope_allows(p, "read") and not restricted(p))


def check_new_token(maker: TokenEntry | None, new: TokenEntry) -> None:
    """May the token ``maker`` (None: it's gone) make the token ``new`` (decision 0043)? Raises
    Forbidden. Nothing a token makes may do more than it can, or last longer: each scope is one
    it has, each lab and project one of its own, and if it expires, so does the new one, no
    later. (Revoking it revokes what it made: ``TokenRegistry.revoke``.)"""
    if maker is None or maker.expired():
        raise Forbidden("the token making this one has been revoked or has expired")
    if "admin" not in maker.scopes:  # admin has every scope
        more = sorted(set(new.scopes) - set(maker.scopes))
        if more:
            raise Forbidden(f"token {maker.name!r} lacks scope {more[0]!r}, so it can't give it")
    for what, own, given in (
        ("labs", maker.labs, new.labs),
        ("projects", maker.projects, new.projects),
    ):
        if own is not None and (given is None or not set(given) <= set(own)):
            raise Forbidden(
                f"token {maker.name!r} is restricted to some {what}: a token it makes must be "
                "restricted to the same ones, or fewer"
            )
    end, new_end = maker.expiry(), new.expiry()
    if end is not None and (new_end is None or new_end > end):
        raise Forbidden(
            f"token {maker.name!r} expires at {maker.expires_at}: a token it makes must expire "
            "by then too"
        )


# ------------------------------------------------------------------ people's roles
def is_admin(p: Principal | Actor) -> bool:
    """The Unix socket, or a person who is an admin."""
    if isinstance(p, Actor):
        return False
    return p.local or (p.kind == "person" and "admin" in p.roles)


def project_level(p: Principal, project: str | None) -> int:
    """A person's role in a project: 0 none, 1 viewer, 2 developer, 3 maintainer."""
    if project is None:
        return 0
    best = 0
    for r in p.roles:
        role, _, proj = r.partition(":")
        if proj == project and role in LEVELS:
            best = max(best, LEVELS[role])
    return best


def project_levels(p: Principal) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in p.roles:
        role, _, proj = r.partition(":")
        if role in LEVELS and proj:
            out[proj] = max(out.get(proj, 0), LEVELS[role])
    return out


def admin_labs(p: Principal) -> frozenset[str]:
    """The labs a person is lab-admin of."""
    return frozenset(r.split(":", 1)[1] for r in p.roles if r.startswith("lab-admin:"))


def _fresh(p: Principal, action: str, config: Config | None) -> None:
    """Sensitive actions need a recent login (the auth plug-in's ``require_fresh``)."""
    if p.kind != "person" or action not in FRESH:
        return
    if p.token is not None:  # it can't log in, however recently its owner did
        raise Forbidden(token_refusal(p, action) or f"{p.name} may not {action} with a token")
    from hillab import plugins

    plugins.require_fresh(p, action, config)


def token_refusal(p: Principal, action: str) -> str | None:
    """Why someone's personal token can't be used for ``action``, whatever its owner may do
    (None: it can, or this isn't one)."""
    if p.kind != "person" or p.token is None:
        return None
    name, scope = p.token.name, ACTION_SCOPE[action]
    if action in FRESH or scope not in PERSONAL_SCOPES:
        return f"personal token {name!r} can't be used for this ({action}): log in instead"
    if scope not in p.token.scopes:
        return f"personal token {name!r} lacks scope {scope!r}"
    return None


def personal(entry: TokenEntry, owner: Principal, labs: Iterable[str], config: Config) -> Principal:
    """Who a personal token acts as: its owner with the roles they have now, less what the token
    is restricted to, so every check people go through decides about it too. Its scopes come on
    top (``token_refusal``).

    It's never an admin: an admin's token has their rights project by project and lab by lab
    (``labs``: those there are, besides config's). Restricted to projects, it acts only as its
    owner's roles in them let it, and restricted to labs, for no project unless it lists some."""
    from hillab.home import repo_project

    if "admin" in owner.roles:
        levels = {repo_project(r): LEVELS["maintainer"] for r in config.repos}
        own_labs = {*labs, *(lab.id for lab in config.labs)}
    else:
        levels, own_labs = project_levels(owner), set(admin_labs(owner))
    projects = entry.projects
    if projects is None and entry.labs is not None:
        projects = []
    if projects is not None:
        levels = {proj: v for proj, v in levels.items() if proj in projects}
    if entry.labs is not None or entry.projects is not None:
        own_labs &= set(entry.labs or ())
    names = {v: k for k, v in LEVELS.items()}
    return replace(
        owner,
        token=entry,
        scopes=PERSONAL_SCOPES & set(entry.scopes),
        labs=tuple(sorted(own_labs)),
        projects=tuple(sorted(levels)),
        roles=(
            *(f"{names[v]}:{proj}" for proj, v in sorted(levels.items())),
            *(f"lab-admin:{lab}" for lab in sorted(own_labs)),
        ),
        authenticated_at=None,
        session_id=None,
    )


def _person_may(p: Principal, action: str, project: Any, lab: Any, config: Config | None) -> bool:
    if token_refusal(p, action) is not None:
        return False
    if (
        p.token is not None
        and p.token.labs is not None
        and lab is not UNSET
        and lab not in p.token.labs
    ):
        return False  # a lab its owner reaches through a project, but it isn't for
    if (
        p.token is not None
        and _limited(p.token)
        and project is not UNSET
        and project not in (p.token.projects or ())
    ):
        return False  # as for any restricted token (its labs' jobs: ``lab_jobs``)
    if "admin" in p.roles:
        return True
    need = PROJECT_LEVEL[action]
    labs = admin_labs(p)
    if project is UNSET and lab is UNSET:
        return (need is not None and any(v >= need for v in project_levels(p).values())) or (
            action in LAB_ADMIN and bool(labs)
        )
    if lab is not UNSET and lab in labs and action in LAB_ADMIN:
        return True
    if need is None:
        return False
    if lab is UNSET:
        return project_level(p, project) >= need
    # in a lab: one of its projects that the lab allows (read: stations; lease: leasing)
    if config is None or lab is None:
        return False
    if project is UNSET:
        if action not in ("read", "lease"):
            return False
        return any(
            v >= need and config.lab_allows(lab, proj) for proj, v in project_levels(p).items()
        )
    return project_level(p, project) >= need and config.lab_allows(lab, project)


# ------------------------------------------------------------------ the policy
def allows(p: Principal, action: str) -> bool:
    """The coarse check: could this principal do ``action`` anywhere?"""
    if p.kind == "person":
        return _person_may(p, action, UNSET, UNSET, None)
    return scope_allows(p, ACTION_SCOPE[action])


def may(
    p: Principal,
    action: str,
    project: Any = UNSET,
    lab: Any = UNSET,
    *,
    config: Config | None = None,
) -> bool:
    """May it do ``action`` for this project's run and/or in this lab? ``project`` None is a
    local directory's run (the operator's own). A token: its scope, and decision 0014's lists.
    A person: section 4.1's table; ``config`` says which labs allow which projects."""
    if p.kind == "person":
        return _person_may(p, action, project, lab, config)
    if not scope_allows(p, ACTION_SCOPE[action]):
        return False
    if project is not UNSET and not may_project(p, project):
        return False
    return lab is UNSET or may_lab(p, lab)


def check(
    p: Principal,
    action: str,
    project: Any = UNSET,
    lab: Any = UNSET,
    *,
    config: Config | None = None,
) -> None:
    """``may``, raising Forbidden (403) with the reason; a person's sensitive actions also need
    a recent login."""
    if not may(p, action, project, lab, config=config):
        where = []
        if project is not UNSET:
            where.append(f"project {project!r}" if project else "a local directory's runs")
        if lab is not UNSET:
            where.append(f"lab {lab!r}")
        raise Forbidden(f"{p.name} may not {action}" + (" in " + ", ".join(where) if where else ""))
    _fresh(p, action, config)


def check_give(p: Principal, role: str, project: str | None, lab: str | None) -> None:
    """May it give this role there, or take it away (decision 0043, section 9)? Raises
    Forbidden. Whoever manages access may; a project's maintainer may for its viewers and
    developers. Says the same of a project that doesn't exist as of one that isn't theirs."""
    if may(p, "access.manage"):
        return
    if role not in DELEGATED:
        raise Forbidden(f"only an admin can give the role {role} or take it away")
    if lab is not None or project is None or not may(p, "access.project", project=project):
        raise Forbidden(f"{p.name} isn't a maintainer of {project!r}")


def may_give(p: Principal, role: str, project: str | None, lab: str | None) -> bool:
    """``check_give``, as a yes or no."""
    try:
        check_give(p, role, project, lab)
    except Forbidden:
        return False
    return True


def lab_jobs(p: Principal, lab: str | None) -> bool:
    """Its way into another project's run: the jobs that ran on its labs' stations (a token
    restricted to labs, a person who is the lab's admin)."""
    return lab is not None and p.labs is not None and may_lab(p, lab)


@dataclass(frozen=True)
class Visible:
    """The projects and labs a principal may do an action in; None: all of them."""

    projects: tuple[str, ...] | None
    labs: tuple[str, ...] | None


def visible(
    p: Principal,
    action: str,
    *,
    config: Config | None = None,
    labs: Iterable[str] = (),
) -> Visible:
    """The projects and labs that feed the routes' filters for ``action``. For a token, its own
    lists (as before). For a person, from its roles; ``labs``: the labs to consider besides
    config's (a lab with no ``labs:`` entry is public)."""
    if p.kind != "person":
        return Visible(p.projects, p.labs)
    if "admin" in p.roles:
        return Visible(None, None)
    if token_refusal(p, action) is not None:
        return Visible((), ())
    need = PROJECT_LEVEL[action]
    projects = tuple(
        sorted(proj for proj, v in project_levels(p).items() if need is not None and v >= need)
    )
    candidates = set(labs) | admin_labs(p)
    if config is not None:
        candidates |= {lab.id for lab in config.labs}
    return Visible(
        projects,
        tuple(sorted(lab for lab in candidates if may(p, action, lab=lab, config=config))),
    )


# ------------------------------------------------------------------ approve and override (4.3)
def repo_config(config: Config, repo: str | None) -> RepoConfig | None:
    if repo is None:
        return None
    from hillab.util.urls import norm_url

    for rc in config.repos:
        if rc.url == repo or norm_url(rc.url) == norm_url(repo):
            return rc
    return None


def forge_kind(config: Config, repo: str | None) -> str:
    """The repo's forge kind (for a PR comment's author); GitHub unless configured."""
    rc = repo_config(config, repo)
    return (rc.forge.kind if rc is not None and rc.forge is not None else None) or "github"


def audit_refused(
    kind: str,
    actor: Principal | Actor,
    subject: Any,
    project: str | None,
    reason: str,
    *,
    lab: str | None = None,
    **details: Any,
) -> None:
    """A refused attempt at an audited action (an approval, an override, a drain...): the same
    audit kind, ``outcome: refused``. The refusal stands even if it can't be recorded."""
    from hillab import audit

    try:
        audit.emit(
            kind,
            actor=actor,
            subject=subject,
            lab=lab,
            project=project,
            outcome="refused",
            reason=reason,
            **{k: v for k, v in details.items() if v is not None},
        )
    except audit.AuditUnavailable as e:
        log.warning("audit %s (refused): %s", kind, e)


def project_policy(config: Config, repo: str | None) -> ProjectPolicy:
    from hillab.home import ProjectPolicy

    rc = repo_config(config, repo)
    return rc.policy if rc is not None else ProjectPolicy()


def _host(url: str | None) -> str | None:
    if not url:
        return None
    if "://" not in url and "@" in url and ":" in url:  # git@host:owner/repo
        return url.split("@", 1)[1].split(":", 1)[0].lower()
    return (urlparse(url).hostname or "").lower() or None


def same_forge(p: Principal, repo: str | None, config: Config) -> bool:
    """Is the person's login a login on the repo's forge? (GitHub logins on GitHub's host.)"""
    if p.kind != "person" or config.auth is None or not p.provider:
        return False
    prov = next((x for x in config.auth.providers if x.name == p.provider), None)
    if prov is None or prov.kind != "github":
        return False
    rc = repo_config(config, repo)
    if rc is not None and rc.forge is not None and rc.forge.kind not in (None, "github"):
        return False
    return _host(prov.web or "https://github.com") == _host(repo)


def self_approval(p: Principal | Actor, run: RunRecord, config: Config) -> bool:
    """Is it the PR's author approving its own commit?"""
    if not run.author:
        return False
    if isinstance(p, Actor):
        return p.kind == "forge" and p.name.lower() == run.author.lower()
    return same_forge(p, run.repo, config) and (p.login or "").lower() == run.author.lower()


def lab_admin_of_all(p: Principal, labs: set[str | None]) -> bool:
    """Admin of every one of these labs (and there is at least one)."""
    return bool(labs) and None not in labs and labs <= admin_labs(p)


def approve_labs(config: Config, project: str | None, known: Iterable[str] = ()) -> set[str]:
    """The labs that allow a project: where approved code would run."""
    ids = {lab.id for lab in config.labs} | {lab for lab in known if lab}
    return {lab for lab in ids if config.lab_allows(lab, project)}


def by_policy(
    p: Principal, allowed: Iterable[str], project: str | None, labs: Callable[[], set[str | None]]
) -> bool:
    """Does a person have one of the roles in a project's ``policy.approve`` or
    ``policy.override``? ``labs``: every lab a lab-admin must be admin of."""
    allowed = list(allowed)
    if "maintainer" in allowed and project_level(p, project) >= 3:
        return True
    return "lab-admin" in allowed and lab_admin_of_all(p, labs())


def check_approve(
    p: Principal | Actor,
    run: RunRecord,
    config: Config,
    *,
    known_labs: Iterable[str] = (),
) -> None:
    """May it approve this untrusted run's commit (decision 0016, section 4.3)? Raises
    Forbidden. ``p``: the caller, or the forge author of a ``/hillab approve`` comment.
    ``known_labs``: the labs with stations, besides config's."""
    project = config.project_of(run.repo)
    commit = (run.commit or "")[:10]
    pol = project_policy(config, run.repo)
    if isinstance(p, Actor):
        # a PR comment by someone with write access counts as a maintainer's
        if "maintainer" not in pol.approve:
            raise Forbidden(
                f"a PR comment can't approve commits of {project!r}: its policy.approve "
                "doesn't include maintainer"
            )
        if self_approval(p, run, config):
            raise Forbidden(f"{p.name} wrote the PR: a PR's author can't approve its own commit")
        return
    if p.local:
        return
    if p.kind == "token":
        if not may_project(p, project):
            raise Forbidden(
                f"{commit} is a commit of {project!r}, a project this token doesn't act for"
            )
        return
    _fresh(p, "approve", config)
    if is_admin(p):
        return
    if not by_policy(p, pol.approve, project, lambda: {*approve_labs(config, project, known_labs)}):
        who = " or ".join(
            "a maintainer" if r == "maintainer" else "admin of every lab that allows it"
            for r in pol.approve
        )
        raise Forbidden(f"{p.name} may not approve commits of {project!r}: that needs {who}")
    if not pol.self_approve and self_approval(p, run, config):
        raise Forbidden(
            f"{p.name} wrote the PR: a PR's author can't approve its own commit "
            "(policy.self_approve is off)"
        )


def override_labs(
    run: RunRecord, tree: ResultsTree | None, lab_of: Callable[[str], str | None] | None
) -> set[str | None]:
    """The labs where the run's failed or broken jobs ran (None: one ran on no known lab)."""
    from hillab.report.summary import latest_record

    def lab(sid: str | None) -> str | None:
        if not sid:
            return None
        found = lab_of(sid) if lab_of is not None else None
        if found is None and "/" in sid:
            found = sid.split("/", 1)[0]
        return found

    out: set[str | None] = set()
    for j in run.jobs:
        if j.status not in ("failed", "broken"):
            continue
        stations = {j.station_id}
        rec = latest_record(tree, run.run_id, j.job_id) if tree is not None else None
        if rec is not None and rec.station_id:
            stations.add(rec.station_id)
        stations.discard(None)
        if not stations:
            out.add(None)
        out |= {lab(s) for s in stations}
    return out


def check_override(
    p: Principal,
    run: RunRecord,
    tree: ResultsTree | None,
    config: Config,
    *,
    lab_of: Callable[[str], str | None] | None = None,
) -> None:
    """May it override this run (decision 0016, section 4.3)? Raises Forbidden. ``lab_of``: a
    station's lab (the daemon's inventory)."""
    project = config.project_of(run.repo)
    if p.local:
        return
    if p.kind == "token":
        if not may_project(p, project):
            raise Forbidden(
                f"{p.kind} {p.name!r} may not act on "
                + (f"project {project!r}" if project else "a local directory's runs")
            )
        return
    _fresh(p, "override", config)
    if is_admin(p):
        return
    pol = project_policy(config, run.repo)
    if not by_policy(p, pol.override, project, lambda: override_labs(run, tree, lab_of)):
        who = " or ".join(
            "a maintainer" if r == "maintainer" else "admin of every lab its failed jobs ran in"
            for r in pol.override
        )
        raise Forbidden(f"{p.name} may not override runs of {project!r}: that needs {who}")


def may_approve(p: Principal, repo: str | None, config: Config) -> bool:
    """May it approve an untrusted commit of this repo? The token check (decision 0014); a
    person's whole check needs the run: ``check_approve``."""
    if p.kind == "person":
        return allows(p, "approve")
    return may_project(p, config.project_of(repo))


def may_override(p: Principal, run: dict[str, Any], config: Config) -> bool:
    """May it override this run? The token check (decision 0014); a person's whole check needs
    the run's jobs: ``check_override``."""
    if p.kind == "person":
        return allows(p, "override")
    return may_project(p, config.project_of(run.get("repo")))

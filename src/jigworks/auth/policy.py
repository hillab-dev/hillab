"""Every authorization check (decision 0016, section 4.4).

Routes declare their action with ``need(action)`` and call the functions here; nothing else
decides who may do what. For tokens and the Unix socket these reproduce the checks before
M4 exactly (scopes, and decision 0014's labs and projects). People's roles are stream C's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from jigworks.auth.principal import Principal

if TYPE_CHECKING:
    from jigworks.home import Config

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
    "secrets.read",
    "secrets.manage",
    "audit.read",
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
    "secrets.read": "admin",
    "secrets.manage": "admin",
    "audit.read": "admin",
    "shutdown": "admin",
}

# Actions that need a recent login (decision 0016, section 3.3)
FRESH: frozenset[str] = frozenset(
    {"approve", "override", "tokens.manage", "sessions.manage", "secrets.manage", "audit.read"}
)


class Forbidden(Exception):
    """403, with the reason."""


def scope_allows(p: Principal, scope: str) -> bool:
    return p.local or "admin" in p.scopes or scope in p.scopes


def allows(p: Principal, action: str) -> bool:
    """The coarse check: could this principal do ``action`` anywhere?"""
    return scope_allows(p, ACTION_SCOPE[action])


def may_lab(p: Principal, lab: str) -> bool:
    """May it act on (or see) this lab's stations?"""
    return p.local or p.labs is None or lab in p.labs


def may_project(p: Principal, project: str | None) -> bool:
    """May it act for (or see) this project's runs? ``project`` None: a local directory's run,
    the operator's own. Restricted to labs: no project unless listed."""
    if p.local:
        return True
    if p.projects is not None:
        return project is not None and project in p.projects
    return p.labs is None


def restricted(p: Principal) -> bool:
    return not p.local and (p.labs is not None or p.projects is not None)


def may_approve(p: Principal, repo: str | None, config: Config) -> bool:
    """May it approve an untrusted commit of this repo? (Stream C: roles, self-approval.)"""
    return may_project(p, config.project_of(repo))


def may_override(p: Principal, run: dict[str, Any], config: Config) -> bool:
    """May it override this run? (Stream C: roles, lab-admin policy.)"""
    return may_project(p, config.project_of(run.get("repo")))

"""What a grant would change, in plain sentences (decision 0043, section 4).

Worked out from the policy's own tables and each project's approve and override policy, for the
roles someone has now and those they'd have after. Changes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hillab import policy

if TYPE_CHECKING:
    from hillab.home import Config
    from hillab.principal import Principal
    from hillab.service.auth import access, roles

EVERYTHING = "Do everything, in every project and lab, and manage people's access"

# (action, what it lets them do), in the order they're shown
IN_PROJECT: tuple[tuple[str, str], ...] = (
    ("read", "See runs, records and consoles in {}"),
    ("submit", "Start and cancel runs in {}"),
    ("rerun", "Run jobs again in {}"),
    ("secrets.read", "See the names of secrets in {}"),
    ("secrets.manage", "Set and remove secrets in {}"),
    ("audit.read", "Read the audit log of {}"),
)
IN_LAB: tuple[tuple[str, str], ...] = (
    ("read", "See the stations in {}"),
    ("lease", "Lease stations in {}"),
    ("rerun", "Run jobs again on the stations in {}"),
    ("station.operate", "Drain, undrain and requalify stations in {}"),
    ("audit.read", "Read the audit log of {}"),
)
APPROVE = "Approve forks' commits in {}"
OVERRIDE = "Publish lab-blocked runs in {} as passed"


@dataclass(frozen=True)
class Can:
    text: str  # with {} for the place
    place: str
    covered_by: Can | None = None  # a wider one, which whoever has it has too


def _can(p: Principal, config: Config, labs: Iterable[str]) -> list[Can]:
    """What a person who isn't an admin may do. ``labs``: every lab there is."""
    from hillab.home import repo_project

    labs = sorted({*labs, *(lab.id for lab in config.labs)})
    out: list[Can] = []
    for repo in config.repos:
        project = repo_project(repo)
        out += [
            Can(text, project)
            for action, text in IN_PROJECT
            if policy.may(p, action, project=project, config=config)
        ]
        approve_in = policy.approve_labs(config, project, labs)
        if policy.by_policy(p, repo.policy.approve, project, lambda ls=approve_in: {*ls}):
            out.append(Can(APPROVE, project))
        # a lab-admin may override only runs whose failures were all in their labs
        if policy.by_policy(p, repo.policy.override, project, set):
            out.append(Can(OVERRIDE, project))
        out += [
            Can(
                f"Publish lab-blocked runs in {project} as passed if they failed only in {{}}",
                lab,
                Can(OVERRIDE, project),
            )
            for lab in labs
            if config.lab_allows(lab, project)
            and policy.by_policy(p, repo.policy.override, project, lambda lab=lab: {lab})
        ]
    for lab in labs:
        out += [Can(text, lab) for a, text in IN_LAB if policy.may(p, a, lab=lab, config=config)]
        if policy.lab_jobs(p, lab):
            out.append(Can("See the jobs that ran on the stations in {}", lab))
    return out


def _sentences(can: list[Can]) -> list[str]:
    """One sentence for each thing, naming every place it's for."""
    places: dict[str, list[str]] = {}
    for c in can:
        if c.covered_by not in can:
            places.setdefault(c.text, []).append(c.place)
    return [text.format(_names(names)) for text, names in places.items()]


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def still(after: Iterable[roles.Grant], new: access.Grant) -> list[str]:
    """The higher roles someone keeps where ``new`` is, from their roles after it: a team's, a
    group's, or being an admin."""
    out: list[str] = []
    for g in after:
        if g.role == "admin":
            higher, what = new.role != "admin", "an admin, who may do everything"
        else:
            level = policy.LEVELS.get(g.role, 0)
            higher = g.where == new.project and level > policy.LEVELS.get(new.role, level)
            what = f"{g.role} of {g.where}"
        if not higher:
            continue
        for s in g.sources:
            how = f"by {s.path} in config.yaml" if s.path else f"through {s.subject}"
            out.append(f"Still {what}, {how}")
    return out


def difference(
    before: Principal, after: Principal, config: Config, labs: Iterable[str] = ()
) -> tuple[list[str], list[str]]:
    """What someone gains and loses, going from one's roles to the other's."""
    was, will = policy.is_admin(before), policy.is_admin(after)
    if was or will:
        return ([EVERYTHING] if not was else []), ([EVERYTHING] if not will else [])
    labs = list(labs)
    had, has = _can(before, config, labs), _can(after, config, labs)
    return _sentences([c for c in has if c not in had]), _sentences(
        [c for c in had if c not in has]
    )

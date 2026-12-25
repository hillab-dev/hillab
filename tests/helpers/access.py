"""Who has which role, for tests: what ``<home>/auth/access.json`` holds (decision 0043)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hillab.home import Home
from hillab.service.auth.access import AccessData, AccessFile, Grant

BY = {"by": "root", "by_id": "local:root"}


def given(
    projects: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    labs: Mapping[str, Sequence[str]] | None = None,
    admins: Sequence[str] = (),
) -> AccessData:
    """Grants: ``{"fw": {"maintainer": ["github:alice"]}}`` for projects, ``{"bench":
    ["github:bob"]}`` for labs' lab-admins, and admins."""
    out = [
        Grant(subject=s, role=role, project=project, **BY)  # type: ignore[arg-type]
        for project, by_role in (projects or {}).items()
        for role, subjects in by_role.items()
        for s in subjects
    ]
    out += [
        Grant(subject=s, role="lab-admin", lab=lab, **BY)
        for lab, subjects in (labs or {}).items()
        for s in subjects
    ]
    out += [Grant(subject=s, role="admin", **BY) for s in admins]
    return AccessData(grants=out)


def save(home: Home | Path, access: AccessData) -> AccessData:
    """Make the home's access file hold exactly this."""
    with AccessFile.at(home).change(config_admins=True) as data:
        for field in AccessData.model_fields:
            value: Any = getattr(access, field)
            setattr(data, field, value)
    return access

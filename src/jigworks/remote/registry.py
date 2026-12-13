"""The coordinator's record of registered agents: one inventory file per agent and lab.

When an agent registers, its stations are written to ``<home>/agents/<agent>--<lab>.yaml`` (mode
0600: it holds the agent's key) with an ``agent:`` block. Those files are ordinary inventory
sources, so a job's child process opens the station through the agent without knowing it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jigworks.remote import protocol

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


@dataclass
class AgentState:
    name: str
    url: str
    key: str = ""
    version: str = ""
    stations: list[str] = field(default_factory=list)
    busy: list[str] = field(default_factory=list)  # locked by something else on the agent's host
    files: list[Path] = field(default_factory=list)
    digest: str = ""  # of the station definitions last written; "" = from disk, not checked
    registered_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.monotonic)
    lost: bool = False
    profile: dict[str, Any] = field(default_factory=dict)  # its host (decision 0009)
    builds: list[str] = field(default_factory=list)  # the systems it builds (decision 0011)
    holds: list[str] = field(default_factory=list)  # its Yocto work dirs
    runs: list[str] = field(default_factory=list)  # a worker (decision 0015): tests, sims
    sandbox: str | None = None  # its sandbox's engine: it takes untrusted work
    untrusted_only: bool = False  # it takes nothing else (--untrusted-only)
    secrets: bool = False  # it takes trusted attempts' secrets (decision 0016)
    tunnel: bool = False  # it dials out (D39): ``url`` is its tunnel's port on this host
    # The token that first registered this name (its principal id, ``token:<id>``), and that
    # token's lists (decision 0014): None for one registered over the Unix socket. Another token
    # can't take the name over; a restricted token's agent takes only its projects' jobs.
    token_id: str | None = None
    token_labs: list[str] | None = None
    token_projects: list[str] | None = None

    def takes_project(self, project: str | None, config: Any) -> bool:
        """May this agent run a job of a run of ``project`` (None: a local directory's run)?
        Decision 0015, section 1: a token with ``projects`` takes only those projects' jobs;
        one with ``labs`` takes jobs of projects those labs allow."""
        if self.token_id is None:
            return True
        from jigworks.auth import policy
        from jigworks.auth.principal import Principal

        if self.token_projects is not None:
            as_token = Principal(
                kind="token",
                id=self.token_id,
                name=self.name,
                scopes=frozenset({"agent"}),
                projects=tuple(self.token_projects),
            )
            if not policy.may(as_token, "agent.register", project=project):
                return False
        if self.token_labs is not None:
            return any(config.lab_allows(lab, project) for lab in self.token_labs)
        return True

    def link(self, now: float | None = None) -> str:
        age = (now or time.monotonic()) - self.last_seen
        return "lost" if self.lost or age > protocol.LOST_S else "ok"

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            **({"tunnel": True} if self.tunnel else {}),
            "version": self.version,
            "stations": self.stations,
            "busy": self.busy,
            "link": self.link(),
            "last_seen_s": round(time.monotonic() - self.last_seen, 1),
            "profile": self.profile,
            **({"builds": self.builds} if self.builds else {}),
            **({"runs": self.runs} if self.runs else {}),
            **({"sandbox": self.sandbox} if self.sandbox else {}),
            **({"untrusted_only": True} if self.untrusted_only else {}),
            **({"secrets": True} if self.secrets else {}),
        }


def stations_digest(body: dict[str, Any]) -> str:
    """What the agent says about its stations (labels, devices, settings), as a short hash."""
    blob = json.dumps(body.get("stations") or [], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def write_agent_inventory(directory: Path, body: dict[str, Any]) -> tuple[list[Path], list[str]]:
    """Write the registering agent's stations; returns (files, qualified station ids)."""
    name = body["name"]
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    by_lab: dict[str, list[dict[str, Any]]] = {}
    for st in body.get("stations") or []:
        st = dict(st)
        by_lab.setdefault(st.pop("lab", "") or "", []).append(st)
    directory.mkdir(parents=True, exist_ok=True)
    files, ids = [], []
    for lab, stations in sorted(by_lab.items()):
        if not lab or not NAME.match(lab):
            raise ValueError(f"agent {name}: stations need a valid lab name (got {lab!r})")
        doc = {
            "schema_version": "1",
            "lab": lab,
            "agent": {"name": name, "url": body["url"], "key": body["key"]},
            "stations": stations,
        }
        path = directory / f"{name}--{lab}.yaml"
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, indent=2)  # JSON is YAML 1.2
        tmp.replace(path)
        files.append(path)
        ids += [f"{lab}/{s['id']}" for s in stations]
    for stale in directory.glob(f"{name}--*.yaml"):
        if stale not in files:
            stale.unlink()
    return files, ids


def write_profile(directory: Path, name: str, profile: dict[str, Any]) -> None:
    """Keep an agent's host profile next to its stations, for ``jigworks check``."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.profile.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(profile, indent=1, sort_keys=True))
    tmp.replace(path)


def write_owner(directory: Path, a: AgentState) -> None:
    """Keep which token registered the agent (mode 0600), so a restart doesn't forget it."""
    if not NAME.match(a.name):
        raise ValueError(f"bad agent name {a.name!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{a.name}.owner.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(
            {"token": a.token_id, "labs": a.token_labs, "projects": a.token_projects}, f, indent=1
        )
    tmp.replace(path)


def read_owners(directory: Path) -> dict[str, dict[str, Any]]:
    """Every agent's registering token (``write_owner``), by agent name."""
    out = {}
    for f in sorted(directory.glob("*.owner.json")) if directory.is_dir() else []:
        try:
            out[f.name.removesuffix(".owner.json")] = json.loads(f.read_text())
        except (OSError, ValueError):
            # fail closed: bound to no token, so none can take the name until it's removed
            out[f.name.removesuffix(".owner.json")] = {"token": f"unreadable:{f.name}"}
    return out


def read_profiles(directory: Path) -> dict[str, dict[str, Any]]:
    """Every registered agent's last profile, by agent name."""
    out = {}
    for f in sorted(directory.glob("*.profile.json")) if directory.is_dir() else []:
        try:
            out[f.name.removesuffix(".profile.json")] = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
    return out

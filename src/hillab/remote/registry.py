"""The coordinator's record of registered agents: one inventory file per agent and lab.

When an agent registers, its stations are written to ``<home>/agents/<agent>--<lab>.yaml`` (mode
0600: it holds the agent's key) with an ``agent:`` block. Those files are ordinary inventory
sources, so a job's child process opens the station through the agent without knowing it.
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hillab.remote import protocol
from hillab.remote.workerclient import WorkerClient

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")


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
    # known from before the coordinator's restart, and not registered since: it has longer to
    # come back (protocol.RECONNECT_FACTOR), and nothing is sent to it meanwhile
    reconnecting: bool = False
    profile: dict[str, Any] = field(default_factory=dict)  # its host (decision 0009)
    equipment: list[dict[str, Any]] = field(default_factory=list)  # decision 0039, on its host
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
        one with ``labs`` takes jobs of projects those labs allow. A restricted token's agent
        never takes a local directory's run: it belongs to no project (R-S2)."""
        if self.token_id is None:
            return True
        if project is None and (self.token_labs is not None or self.token_projects is not None):
            return False
        from hillab import policy
        from hillab.principal import Principal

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

    def silence_limit(self) -> float:
        """How long it may stay silent before it's lost."""
        return protocol.LOST_S * (protocol.RECONNECT_FACTOR if self.reconnecting else 1)

    def link(self, now: float | None = None) -> str:
        """``ok``, ``reconnecting`` (not back yet since the coordinator restarted) or ``lost``."""
        age = (now or time.monotonic()) - self.last_seen
        if self.lost or age > self.silence_limit():
            return "lost"
        return "reconnecting" if self.reconnecting else "ok"

    def other_release(self) -> bool:
        """It runs another hillab release than this coordinator. It works while both speak the
        same protocol (another is refused), so this is only told, never held against it."""
        from hillab import __version__

        return bool(self.version) and self.version != __version__

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            **({"tunnel": True} if self.tunnel else {}),
            "version": self.version,
            **({"other_release": True} if self.other_release() else {}),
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


@dataclass
class Worker(WorkerClient):
    """What the engine sees of a registered agent that runs jobs, with its token's labs (None:
    any lab): a test on stations goes to it only if every station's lab is one of them."""

    labs: list[str] | None = None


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
    """Keep an agent's host profile next to its stations, for ``hillab check``."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.profile.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(profile, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def write_owner_record(directory: Path, name: str, owner: dict[str, Any]) -> None:
    """Keep which token owns the agent name (``<name>.owner.json``, mode 0600: the token as
    ``token:<id>`` and its lists), so a restart doesn't forget it."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.owner.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(owner, f, indent=1)
    tmp.replace(path)


def owner_of_token(entry: Any) -> dict[str, Any]:
    """The owner record that binds an agent name to this token (api/tokens.TokenEntry)."""
    return {
        "token": f"token:{entry.id}",
        "labs": list(entry.labs) if entry.labs is not None else None,
        "projects": list(entry.projects) if entry.projects is not None else None,
    }


def remove_owner(directory: Path, name: str) -> bool:
    """Forget which token owns the name; False if none did."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    path = directory / f"{name}.owner.json"
    if not path.exists():
        return False
    path.unlink()
    return True


def known_on_disk(directory: Path, name: str) -> bool:
    """The coordinator has seen this agent name before: its stations' inventory files, its host
    profile or its ``<name>.known`` mark are here (R-S1: such a name with no owner is adopted,
    never claimed)."""
    if not NAME.match(name) or not directory.is_dir():
        return False
    return (
        (directory / f"{name}.known").exists()
        or (directory / f"{name}.profile.json").exists()
        or any(directory.glob(f"{glob.escape(name)}--*.yaml"))
    )


def mark_known(directory: Path, name: str) -> None:
    """``<name>.known``: the name registered here once (any way), even an agent with no
    stations and no profile, so a restart still knows it (``known_on_disk``)."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    path = directory / f"{name}.known"
    if not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()), encoding="utf-8")


def find_token(tokens: list[Any], ref: str) -> Any:
    """The token ``ref`` names (its id or its name, as ``hillab token list`` shows)."""
    by_id = [t for t in tokens if t.id == ref]
    if by_id:
        return by_id[0]
    # not people's own tokens: anyone may name theirs after an agent's
    by_name = [t for t in tokens if t.name == ref and t.owner is None]
    if not by_name:
        raise ValueError(f"no token {ref!r}: see `hillab token list`")
    if len(by_name) > 1:
        ids = ", ".join(t.id for t in by_name)
        raise ValueError(f"{len(by_name)} tokens are named {ref!r} ({ids}): give its id")
    return by_name[0]


def adopt_check(name: str, entry: Any, current: dict[str, Any] | None) -> dict[str, Any]:
    """The owner record ``hillab agent adopt`` writes, or ValueError: the token must be able to
    register (scope ``agent``), and a name another token owns is disowned first."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    if "agent" not in entry.scopes and "admin" not in entry.scopes:
        raise ValueError(f"token {entry.name!r} has no `agent` scope: it can't register agents")
    if entry.expired():
        raise ValueError(f"token {entry.name!r} has expired: make a new one and give that")
    owner = owner_of_token(entry)
    held = (current or {}).get("token")
    if held is not None and held != owner["token"]:
        raise ValueError(
            f"agent {name} is bound to another token ({held}): run `hillab agent disown "
            f"{name}` first"
        )
    return owner


def read_owners(directory: Path) -> dict[str, dict[str, Any]]:
    """Every agent's registering token (``write_owner_record``), by agent name."""
    out = {}
    for f in sorted(directory.glob("*.owner.json")) if directory.is_dir() else []:
        try:
            out[f.name.removesuffix(".owner.json")] = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # fail closed: bound to no token, so none can take the name until it's removed
            out[f.name.removesuffix(".owner.json")] = {"token": f"unreadable:{f.name}"}
    return out


def write_equipment(directory: Path, name: str, pieces: list[dict[str, Any]]) -> None:
    """Keep an agent's shared equipment (decision 0039) next to its stations."""
    if not NAME.match(name):
        raise ValueError(f"bad agent name {name!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.equipment.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pieces, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def read_equipment(directory: Path) -> dict[str, list[dict[str, Any]]]:
    """Every registered agent's last equipment, by agent name."""
    out: dict[str, list[dict[str, Any]]] = {}
    for f in sorted(directory.glob("*.equipment.json")) if directory.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            out[f.name.removesuffix(".equipment.json")] = json.loads(f.read_text(encoding="utf-8"))
    return out


def read_profiles(directory: Path) -> dict[str, dict[str, Any]]:
    """Every registered agent's last profile, by agent name."""
    out = {}
    for f in sorted(directory.glob("*.profile.json")) if directory.is_dir() else []:
        try:
            out[f.name.removesuffix(".profile.json")] = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return out

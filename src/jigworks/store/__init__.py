"""The production store (decision 0017, section 2): what a home must keep, the store's id, and
the daemon's hooks for the writer lock, lost runs and the mirror. Stream S fills the hooks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from jigworks.home import Config, Home

DurableKind = Literal["records", "log", "state"]


@dataclass(frozen=True)
class Durable:
    """A path a backup must keep: records (``results/``), the log (``audit/``) or state (config,
    tokens, approvals...). ``sensitive``: holds credentials (``backup --no-secrets`` leaves it
    out)."""

    path: Path
    kind: DurableKind
    sensitive: bool


def durable(home: Home, config: Config) -> list[Durable]:
    """Every path of ``home`` that must be kept (decision 0017, section 2.12); everything else
    is cache or derived. Paths may not exist yet."""
    out = [
        Durable(home.runs, "records", False),
        Durable(home.stations, "records", False),
        Durable(home.store_id_file, "records", False),
        Durable(home.audit, "log", False),
        Durable(home.config_path, "state", False),
        Durable(home.tokens, "state", True),
        Durable(home.agents, "state", True),
        Durable(home.approvals, "state", False),
        Durable(home.triage, "state", False),
        Durable(home.auth, "state", True),
        Durable(home.secrets, "state", True),
    ]
    if config.inventory:
        inv = Path(config.inventory).expanduser()
        inv = inv if inv.is_absolute() else home.root / inv
        if not any(inv == d.path or inv.is_relative_to(d.path) for d in out):
            out.append(Durable(inv, "state", False))
    return out


def store_id(home: Home) -> str:
    """The results tree's id (``results/.store-id``, a ULID), made if missing."""
    return home.ensure_store_id()


def settle_unfinished(results_root: Path, why: str) -> list[str]:
    """Finish as ``error`` the runs whose ``run.json`` is ``queued`` or ``running`` with no
    queue row, with ``why``; returns their ids. Stream S implements it: nothing yet."""
    return []


def on_start(daemon: Any) -> None:
    """At daemon start, after the index opens: the writer's advisory lock, the store id check,
    lost runs and the mirror thread. Stream S fills it: nothing yet."""


def on_stop(daemon: Any) -> None:
    """At daemon stop: the mirror thread stopped. Stream S fills it: nothing yet."""

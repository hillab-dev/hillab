"""Helpers shared by CLI commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from hillab.home import Home
from hillab.station.inventory import Inventory, InventoryError


def resolve_inventory(
    path: Path | None, home: Home | None, plan_root: Path | None, *, with_agents: bool = True
) -> Inventory | None:
    """``--inventory``, else ``config.yaml: inventory`` (a relative path: relative to the home,
    as a backup takes it), else ``./lab`` (decision D2); plus the stations of agents registered
    with this home's daemon (``<home>/agents``)."""
    from hillab.store import inventory_path

    candidate: Path | None = path
    if candidate is None and home is not None and home.config_path.exists():
        candidate = inventory_path(home, home.config())
    if candidate is None and plan_root is not None and _is_dir(plan_root / "lab"):
        candidate = plan_root / "lab"
    agent_files = (
        sorted((home.root / "agents").glob("*--*.yaml"))
        if (with_agents and home is not None)
        else []
    )
    if candidate is None and not agent_files:
        return None
    try:
        inv = Inventory.load(candidate) if candidate is not None else Inventory()
        if agent_files:
            known = {s.qualified_id for s in inv.stations}
            remote = Inventory.load_many(agent_files)
            inv.stations += [s for s in remote.stations if s.qualified_id not in known]
            inv.sources += remote.sources
        return inv
    except InventoryError as e:
        for line in e.errors:
            typer.echo(line, err=True)
        raise typer.Exit(2) from e


def _is_dir(path: Path) -> bool:
    """``path.is_dir()``, but False when it can't be looked at: an agent started in a directory
    it can't read (a container's working directory owned by another user) has no ``./lab``,
    rather than a PermissionError."""
    try:
        return path.is_dir()
    except OSError:
        return False


def read_index(h: Home) -> Any:
    """The home's index for a command that only reads: not migrated (a daemon of an older
    HIL Lab may still be using it); exit 2 if it's older, or newer, than this HIL Lab."""
    from hillab.records.index import Index
    from hillab.records.migrations import IndexTooNew, IndexTooOld

    try:
        return Index(h.index_location, migrate=False)
    except (IndexTooOld, IndexTooNew) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e

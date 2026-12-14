"""``jigworks history`` and ``jigworks timeline``: a test's history across runs and the
stations' use over time (decision 0017, section 4). Stream H: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app


def _not_built() -> None:
    typer.echo("not built yet (M5 stream H)", err=True)
    raise typer.Exit(2)


@app.command("history", hidden=True)
def history() -> None:
    """Tests' results across runs, per project, variant and target."""
    _not_built()


@app.command("timeline", hidden=True)
def timeline() -> None:
    """Stations' use over time: attempts, holds and states."""
    _not_built()

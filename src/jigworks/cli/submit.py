"""``jigworks submit``: an existing CI job hands HIL work to a coordinator and waits
(decision 0016, section 7). Stream E: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app


@app.command("submit", hidden=True)
def submit() -> None:
    """Start a run on a coordinator and wait for its gate."""
    typer.echo("not built yet (decision 0016, M4)", err=True)
    raise typer.Exit(2)

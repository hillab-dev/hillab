"""``jigworks backup``, ``restore`` and ``health``: operating a coordinator (decision 0017,
section 3). Stream O: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app


def _not_built() -> None:
    typer.echo("not built yet (M5 stream O)", err=True)
    raise typer.Exit(2)


@app.command("backup", hidden=True)
def backup() -> None:
    """A tar.gz of what the home must keep, taken online."""
    _not_built()


@app.command("restore", hidden=True)
def restore() -> None:
    """A backup into an empty home and index."""
    _not_built()


@app.command("health", hidden=True)
def health() -> None:
    """Exit 0 if the coordinator is healthy (--ready: ready), else 1."""
    _not_built()

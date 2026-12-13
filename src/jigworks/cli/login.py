"""``jigworks login``, ``logout``, ``whoami`` and ``session`` (decision 0016, section 3.2).
Stream B: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app

session_app = typer.Typer(help="People's sessions on a coordinator.", no_args_is_help=True)
app.add_typer(session_app, name="session", hidden=True)


def _not_yet() -> None:
    typer.echo("not built yet (decision 0016, M4)", err=True)
    raise typer.Exit(2)


@app.command("login", hidden=True)
def login() -> None:
    """Log in to a coordinator through its provider (a device flow)."""
    _not_yet()


@app.command("logout", hidden=True)
def logout() -> None:
    """End this machine's session on a coordinator."""
    _not_yet()


@app.command("whoami", hidden=True)
def whoami() -> None:
    """Who the coordinator thinks you are, and your roles."""
    _not_yet()

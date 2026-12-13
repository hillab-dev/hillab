"""``jigworks secret``: named secrets for trusted runs (decision 0016, section 5.4).
Stream D: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app

secret_app = typer.Typer(help="Secrets for trusted runs.", no_args_is_help=True)
app.add_typer(secret_app, name="secret", hidden=True)


@secret_app.command("list")
def list_() -> None:
    """Secrets' names and bindings (never their values)."""
    typer.echo("not built yet (decision 0016, M4)", err=True)
    raise typer.Exit(2)

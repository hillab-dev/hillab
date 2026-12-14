"""``jigworks index`` and ``jigworks store``: rebuild the index, the store's status, and pull
runs back from the mirror (decision 0017, section 2). Stream S: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app

index_app = typer.Typer(help="The index: rebuild it from the records.", no_args_is_help=True)
app.add_typer(index_app, name="index", hidden=True)
store_app = typer.Typer(
    help="The store: its status, and runs from the mirror.", no_args_is_help=True
)
app.add_typer(store_app, name="store", hidden=True)


def _not_built() -> None:
    typer.echo("not built yet (M5 stream S)", err=True)
    raise typer.Exit(2)


@index_app.command("rebuild")
def rebuild() -> None:
    """Rebuild the index from results/ and audit/, under the writer lock."""
    _not_built()


@store_app.command("status")
def status() -> None:
    """Backend, schema version, store id, counts and the mirror's lag."""
    _not_built()


@store_app.command("pull")
def pull() -> None:
    """Restore a bucket's runs and audit log into this home."""
    _not_built()

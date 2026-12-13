"""``jigworks audit``: read and verify the audit log (decision 0016, section 6.3).
Stream A: hidden until built."""

from __future__ import annotations

import typer

from jigworks.cli import app

audit_app = typer.Typer(help="The audit log: who did what.")
app.add_typer(audit_app, name="audit", hidden=True)


@audit_app.callback(invoke_without_command=True)
def audit() -> None:
    """List audit events."""
    typer.echo("not built yet (decision 0016, M4)", err=True)
    raise typer.Exit(2)

"""``hillab mcp``: the daemon's API as MCP tools, for agents (D22)."""

from __future__ import annotations

from typing import Annotated

import typer

from hillab.cli import HomeOpt
from hillab.home import Home


def mcp(
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="A daemon's TCP API (https://ci.example:8780); the token comes from "
            "HILLAB_TOKEN. Default: this machine's daemon, over its Unix socket.",
        ),
    ] = None,
    home: HomeOpt = None,
) -> None:
    """Serve MCP over stdio: run, status, records, attachments, repro and leases as tools.

    Add it to an MCP client as the command ``hillab mcp``. Needs the ``mcp`` extra.
    """
    try:
        import mcp as _sdk  # noqa: F401
    except ImportError as e:
        from hillab.util.install import extra_hint

        typer.echo(f"hillab mcp {extra_hint('mcp')}", err=True)
        raise typer.Exit(2) from e
    from hillab.integrations.mcp import serve
    from hillab.sched.client import DaemonClient

    if url:
        from hillab.sched.client import credential_for

        token = credential_for(url)
        if not token:
            typer.echo("--url needs a token in HILLAB_TOKEN (hillab token create)", err=True)
            raise typer.Exit(2)
        client = DaemonClient(None, url=url, token=token)
    else:
        client = DaemonClient(Home.resolve(home).ensure())
    if not client.alive():
        where = url or "this machine (start it with: hillab daemon)"
        typer.echo(
            f"hillab mcp: no daemon answering at {where}; tools will fail until one does",
            err=True,
        )
    serve(client)

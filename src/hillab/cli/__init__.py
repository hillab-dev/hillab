"""The ``hillab`` command line."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from hillab import __version__

app = typer.Typer(
    name="hillab",
    help="CI/CD for embedded software: plans, stations, hardware tests and reports.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    add_completion=False,
)

HomeOpt = Annotated[
    Path | None,
    typer.Option("--home", envvar="HILLAB_HOME", help="HIL Lab home directory."),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]


def _version(value: bool) -> None:
    if value:
        print(f"hillab {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Print the version.")
    ] = False,
) -> None:
    pass


from hillab import plugins as _plugins  # noqa: E402
from hillab.cli import agent as _agent  # noqa: E402,F401
from hillab.cli import artifacts as _artifacts  # noqa: E402,F401
from hillab.cli import check as _check  # noqa: E402,F401
from hillab.cli import daemon as _daemon  # noqa: E402,F401
from hillab.cli import env as _env  # noqa: E402,F401
from hillab.cli import explain as _explain  # noqa: E402,F401
from hillab.cli import extensions as _extensions  # noqa: E402,F401
from hillab.cli import history as _history  # noqa: E402,F401
from hillab.cli import importer as _importer  # noqa: E402,F401
from hillab.cli import init as _init  # noqa: E402,F401
from hillab.cli import lab as _lab  # noqa: E402,F401
from hillab.cli import lab_drive as _lab_drive  # noqa: E402,F401
from hillab.cli import netns as _netns  # noqa: E402,F401
from hillab.cli import ops as _ops  # noqa: E402,F401
from hillab.cli import override as _override  # noqa: E402,F401
from hillab.cli import report as _report  # noqa: E402,F401
from hillab.cli import repro as _repro  # noqa: E402,F401
from hillab.cli import run as _run  # noqa: E402,F401
from hillab.cli import store as _store  # noqa: E402,F401
from hillab.cli import submit as _submit  # noqa: E402,F401
from hillab.cli import token as _token  # noqa: E402,F401

_plugins.register_commands(app)  # each installed plug-in's commands (decision 0020)


def main() -> None:
    import sys

    # Windows' console is cp1252 by default: HIL Lab writes UTF-8 everywhere (D78)
    for stream in (sys.stdout, sys.stderr):
        if (stream.encoding or "").lower().replace("-", "") != "utf8":
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")
    app()

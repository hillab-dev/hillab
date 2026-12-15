"""``jigworks report``: generate the static HTML report."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.home import Home


@app.command()
def report(
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Output directory (default <home>/report).")
    ] = None,
    rebuild_index: Annotated[
        bool,
        typer.Option(
            "--rebuild-index",
            help="Rebuild the index from results/ first (as `jigworks index rebuild`).",
        ),
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Generate the static report: runs, tests, stations, timeline, size trends."""
    from jigworks.report.generate import generate

    h = Home.resolve(home).ensure()
    if rebuild_index:  # as `jigworks index rebuild`: under the writer lock
        from jigworks.cli.store import writer_or_exit
        from jigworks.service.store import rebuild_index as rebuild

        writer = writer_or_exit(h, "report --rebuild-index")
        try:
            index, _ = rebuild(h)
        finally:
            writer.release()
    else:
        from jigworks.cli.common import read_index

        index = read_index(h)
    path = generate(h, index, h.config(), out=out.resolve() if out else None)
    if json_out:
        emit_json("report", {"index": str(path)})
    else:
        typer.echo(f"report: {path}")

"""``hillab report``: generate the static HTML report, or export a run (``--format junit``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json
from hillab.home import Home


@app.command()
def report(
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output directory (default <home>/report, or <home>/report/<format>).",
        ),
    ] = None,
    rebuild_index: Annotated[
        bool,
        typer.Option(
            "--rebuild-index",
            help="Rebuild the index from results/ first (as `hillab index rebuild`).",
        ),
    ] = False,
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="html (the static report), or an exporter such as junit (one run's results).",
        ),
    ] = "html",
    run: Annotated[
        str | None,
        typer.Option("--run", help="The run to export (default: the newest). Not for html."),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Generate the static report: runs, tests, stations, timeline, size trends. With
    `--format junit`, write one run's results as JUnit XML instead."""
    h = Home.resolve(home).ensure()
    if fmt != "html":
        _export(h, fmt, run, out, json_out)
        return
    if run is not None:
        typer.echo(
            "--run is for an export (--format junit); the HTML report has every run", err=True
        )
        raise typer.Exit(2)

    from hillab.report.generate import generate

    if rebuild_index:  # as `hillab index rebuild`: under the writer lock
        from hillab.cli.store import writer_or_exit
        from hillab.store import rebuild_index as rebuild

        writer = writer_or_exit(h, "report --rebuild-index")
        try:
            index, _ = rebuild(h)
        finally:
            writer.release()
    else:
        from hillab.cli.common import read_index

        index = read_index(h)
    path = generate(h, index, h.config(), out=out.resolve() if out else None)
    if json_out:
        emit_json("report", {"index": str(path)})
    else:
        typer.echo(f"report: {path}")


def _export(h: Home, fmt: str, run_id: str | None, out: Path | None, json_out: bool) -> None:
    """One run through an exporter (``report/exporters.py``). Reads only the results tree."""
    from hillab.records.writer import ResultsTree
    from hillab.report import exporters

    exporter = exporters.get(fmt)
    if exporter is None:
        known = ", ".join(["html", *exporters.names()])
        typer.echo(f"unknown report format {fmt!r} (known: {known})", err=True)
        raise typer.Exit(2)
    tree = ResultsTree(h.results)
    ids = tree.run_ids()
    if run_id is None and ids:
        run_id = max(ids)  # run ids are ULIDs: the newest sorts last
    if run_id is None or run_id not in ids:
        typer.echo(
            f"no run {run_id!r} in {h.results}" if run_id else f"no runs in {h.results}", err=True
        )
        raise typer.Exit(1)
    run = tree.read_run(run_id)
    out_dir = out.resolve() if out else h.report_dir / fmt
    out_dir.mkdir(parents=True, exist_ok=True)
    files = exporter.write(run, tree, out_dir)
    if json_out:
        emit_json("report", {"format": fmt, "run_id": run.run_id, "files": [str(f) for f in files]})
    else:
        for f in files:
            typer.echo(f"{fmt}: {f}")

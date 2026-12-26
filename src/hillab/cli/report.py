"""``hillab report``: generate the static HTML report (or download one from a coordinator), or
export a run (``--format junit``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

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
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Download the HTML report from this coordinator into --out, or, with --format "
            "and --run, export one of its runs. For example https://ci.example.",
        ),
    ] = None,
    project: Annotated[
        str | None,
        typer.Option(
            "--project",
            "-p",
            help="Only this project's runs, without the Stations and Equipment pages. Use it "
            "for a report you publish.",
        ),
    ] = None,
    open_it: Annotated[
        bool,
        typer.Option("--open", help="Open the HTML report in your browser."),
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Generate the static report: runs, tests, stations, equipment, timeline, size trends.
    The folder holds copies of the logs and attachments its pages link, so you can serve it,
    upload it or move it anywhere. With `--url`, download it from a coordinator instead. With
    `--format junit`, write one run's results as JUnit XML, from this machine's results or,
    with `--url`, a coordinator's."""
    if run is not None and fmt == "html":
        typer.echo(
            "--run is for an export (--format junit); the HTML report has every run", err=True
        )
        raise typer.Exit(2)
    if project is not None and fmt != "html":
        typer.echo("--project is for the HTML report; an export is one run", err=True)
        raise typer.Exit(2)
    if open_it and fmt != "html":
        typer.echo("--open is for the HTML report", err=True)
        raise typer.Exit(2)
    if url is not None:
        if fmt == "html":
            index_page = _download(url, project, out, json_out)
            if open_it:
                _open(index_page)
        else:
            _export_remote(url, fmt, run, out, json_out)
        return
    h = Home.resolve(home).ensure()
    if fmt != "html":
        _export(h, fmt, run, out, json_out)
        return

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
    path = generate(h, index, h.config(), out=out.resolve() if out else None, project=project)
    if json_out:
        emit_json("report", {"index": str(path)})
    else:
        typer.echo(f"report: {path}")
    if open_it:
        _open(path)


def _open(page: Path) -> None:
    """Open the report. The report is written by now, so a machine with no browser is told so
    and the command still succeeds."""
    from hillab.util import hostos

    if not hostos.open_page(page):
        typer.echo(f"no browser to open it with here: open {page} yourself", err=True)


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


def _export_remote(
    url: str, fmt: str, run_id: str | None, out: Path | None, json_out: bool
) -> None:
    """One run through a coordinator's exporter (``GET /runs/<id>/export/<format>``), with the
    credential ``hillab submit`` uses. Written to ``--out`` (default: here)."""
    from hillab.cli.submit import Refused, Unreachable

    if run_id is None:
        typer.echo("--url with --format exports one run: give --run", err=True)
        raise typer.Exit(2)
    try:
        name, data = _coordinator(url).export(run_id, fmt)
    except Refused as e:
        typer.echo(f"refused ({e.status}): {e}", err=True)
        raise typer.Exit(1) from None
    except Unreachable as e:
        typer.echo(f"coordinator unreachable at {url}: {e}", err=True)
        raise typer.Exit(1) from None
    out_dir = (out or Path.cwd()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    path.write_bytes(data)
    if json_out:
        emit_json("report", {"format": fmt, "run_id": run_id, "files": [str(path)]})
    else:
        typer.echo(f"{fmt}: {path}")


def _coordinator(url: str) -> Any:
    """A client for the coordinator at ``url``, with the credential ``hillab submit`` uses."""
    from hillab.cli.submit import Coordinator
    from hillab.sched.client import DaemonError, check_transport, credential_for

    credential = credential_for(url)
    if not credential:
        typer.echo(
            f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`",
            err=True,
        )
        raise typer.Exit(2)
    try:
        warning = check_transport(url, credential)
    except DaemonError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    if warning:
        typer.echo(warning, err=True)
    return Coordinator(url, credential)


def _download(url: str, project: str | None, out: Path | None, json_out: bool) -> Path:
    """The coordinator's report (``GET /report.tar.gz``), one project's with ``project``,
    unpacked into ``out`` (default ``./report``). An earlier report there is replaced; a
    folder with anything else in it is refused. Returns its front page."""
    import shutil
    import tempfile

    from hillab.cli.submit import Refused, Unreachable

    dest = (out or Path.cwd() / "report").resolve()
    if dest.is_dir() and any(dest.iterdir()) and not (dest / "index.html").is_file():
        typer.echo(f"{dest} isn't empty and holds no report: give an empty folder", err=True)
        raise typer.Exit(2)
    if dest.exists() and not dest.is_dir():
        typer.echo(f"{dest} is a file: give a folder", err=True)
        raise typer.Exit(2)
    client = _coordinator(url)
    try:
        data = client.report_archive(project)
    except Refused as e:
        typer.echo(f"refused ({e.status}): {e}", err=True)
        raise typer.Exit(1) from None
    except Unreachable as e:
        typer.echo(f"coordinator unreachable at {url}: {e}", err=True)
        raise typer.Exit(1) from None
    dest.parent.mkdir(parents=True, exist_ok=True)
    # unpacked beside it first: a bad archive leaves what was there
    work = Path(tempfile.mkdtemp(prefix=".hillab-report-", dir=dest.parent))
    try:
        try:
            unpack(data, work)
        except (OSError, ValueError) as e:
            typer.echo(f"the coordinator sent an archive that can't be unpacked: {e}", err=True)
            raise typer.Exit(1) from None
        if not (work / "index.html").is_file():
            typer.echo("the coordinator sent an archive without index.html", err=True)
            raise typer.Exit(1)
        work.chmod(0o755)  # mkdtemp's is 0700: a web server serving the folder must read it
        if dest.exists():
            shutil.rmtree(dest)
        work.rename(dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    index = dest / "index.html"
    if json_out:
        emit_json("report", {"index": str(index), "url": url, "project": project})
    else:
        typer.echo(f"report: {index}")
    return index


def unpack(data: bytes, dest: Path) -> None:
    """Unpack a report archive into ``dest``: regular files and folders only, every path
    inside ``dest`` (it came over the network). ValueError for anything else."""
    import io
    import shutil
    import tarfile

    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            target = (root / m.name).resolve()
            if m.name.startswith("/") or not target.is_relative_to(root) or target == root:
                raise ValueError(f"a path outside the report: {m.name!r}")
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not m.isfile():
                raise ValueError(f"not a regular file: {m.name!r}")
            src = tar.extractfile(m)
            if src is None:
                raise ValueError(f"unreadable: {m.name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, target.open("wb") as f:
                shutil.copyfileobj(src, f)

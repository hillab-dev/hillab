"""``jigworks index`` and ``jigworks store``: rebuild the index, the store's status, and pull
runs back from the mirror (decision 0017, section 2)."""

from __future__ import annotations

from typing import Annotated, Any

import typer

from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.common import read_index
from jigworks.cli.output import emit_json
from jigworks.home import Home

index_app = typer.Typer(help="The index: rebuild it from the records.", no_args_is_help=True)
app.add_typer(index_app, name="index")
store_app = typer.Typer(
    help="The store: its status, and runs from the mirror.", no_args_is_help=True
)
app.add_typer(store_app, name="store")


def writer_or_exit(h: Home, who: str) -> Any:
    """The writer lock (the home's and, on PostgreSQL, the database's), not checking the store
    id (a rebuild is how an index of another results tree is fixed); exit 2 if it's held."""
    from jigworks.sched.daemon import WriterBusy, WriterLock

    try:
        return WriterLock(h).acquire(who, check_store=False)
    except WriterBusy as e:
        typer.echo(f"{e}: stop the daemon first", err=True)
        raise typer.Exit(2) from e


@index_app.command("rebuild")
def rebuild(
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Build into a scratch SQLite and compare counts with the index (exit 1 if "
            "they differ); changes nothing.",
        ),
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Rebuild the index from results/ and audit/, under the writer lock.

    Runs left queued or running are finished as error (the queue doesn't survive); stations
    keep the state their history ends in (quarantined, drained); sessions are kept."""
    from jigworks.records.index import Index

    h = Home.resolve(home).ensure()
    if check:
        import tempfile
        from pathlib import Path

        live = read_index(h).counts()
        with tempfile.TemporaryDirectory(prefix="jigworks-check-") as tmp:
            rebuilt = Index.rebuild(
                Path(tmp) / "index.db", h.results, plugin_dirs={"audit": Path(tmp) / "no-audit"}
            )
            counts = rebuilt.counts()
            rebuilt.engine.dispose()
        diff = {
            k: {"index": live.get(k), "records": counts.get(k)}
            for k in sorted(set(live) | set(counts))
            if live.get(k) != counts.get(k)
        }
        if json_out:
            emit_json("index.check", {"index": live, "records": counts, "differ": diff})
        elif diff:
            for k, v in diff.items():
                typer.echo(f"{k}: index {v['index']}, records {v['records']}")
        else:
            typer.echo("the index matches the records")
        raise typer.Exit(1 if diff else 0)

    from jigworks.service.store import rebuild_index

    writer = writer_or_exit(h, "index rebuild")
    try:
        index, settled = rebuild_index(h)
        counts = index.counts()
    finally:
        writer.release()
    skipped = index.rebuild_skipped
    if json_out:
        emit_json("index.rebuild", {"counts": counts, "lost": settled, "skipped": skipped})
        return
    typer.echo(f"rebuilt: {counts.get('run', 0)} runs, {counts.get('attempt', 0)} attempts")
    for run_id in settled:
        typer.echo(f"  {run_id}: was queued or running; now error (lost)")
    if skipped:
        typer.echo(f"skipped {len(skipped)} files that couldn't be read:", err=True)
        for why in skipped:
            typer.echo(f"  {why}", err=True)


@store_app.command("status")
def status(home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """Backend, schema version, store id, counts and the mirror's lag."""
    from jigworks.sched.client import DaemonClient
    from jigworks.service.store import status as store_status

    h = Home.resolve(home)
    data: dict[str, Any] | None = None
    client = DaemonClient(h)
    if client.alive():
        try:
            data = client.get("/store")
        except Exception as e:
            typer.echo(f"warning: the daemon: {e}", err=True)
    if data is None:
        data = store_status(h, read_index(h), h.config())
    if json_out:
        emit_json("store.status", data)
        return
    ids = data["store_id"], data["results_store_id"]
    typer.echo(f"backend         {data['backend']}, schema version {data['schema_version']}")
    typer.echo(
        f"store id        {ids[0] or '-'}"
        + ("" if ids[0] in (None, ids[1]) else f" (results/ is {ids[1]}: rebuild the index)")
    )
    counts = data["counts"]
    typer.echo("counts          " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    m = data.get("mirror") or {}
    if not m.get("configured"):
        typer.echo("mirror          not configured")
        return
    typer.echo(
        f"mirror          {m.get('url')}: {m.get('runs_pending')} runs pending"
        + ("" if m.get("running") else " (no daemon running it)")
    )
    if m.get("last_success"):
        typer.echo(f"  last success  {m['last_success']}")
    if m.get("last_error"):
        typer.echo(f"  last error    {m.get('last_error_at')}: {m['last_error']}")


@store_app.command("pull")
def pull(
    merge: Annotated[
        bool,
        typer.Option("--merge", help="Pull into a home that has runs (those it has are kept)."),
    ] = False,
    url: Annotated[
        str | None,
        typer.Option("--url", help="s3://bucket/prefix (default: store.mirror.url)."),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Restore a bucket's runs and audit log into this home.

    Uses store.mirror from config.yaml (endpoint, credentials). A run is restored only if its
    manifest's hashes match; then run `jigworks index rebuild`."""
    from jigworks.service.store.pull import PullRefused
    from jigworks.service.store.pull import pull as do_pull
    from jigworks.service.store.s3 import S3, S3Error

    h = Home.resolve(home).ensure()
    cfg = h.config().store.mirror
    if cfg is None:
        typer.echo("config.yaml has no store.mirror: set its endpoint and credentials", err=True)
        raise typer.Exit(2)
    writer = writer_or_exit(h, "store pull")
    try:
        report = do_pull(h, S3.from_config(cfg, url), merge=merge)
    except PullRefused as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    except S3Error as e:
        typer.echo(f"the bucket: {e}", err=True)
        raise typer.Exit(1) from e
    finally:
        writer.release()
    if json_out:
        emit_json("store.pull", report.as_dict(), ok=not report.skipped)
    else:
        typer.echo(
            f"pulled {len(report.runs)} runs, {report.stations} station histories, "
            f"{report.audit_files} audit files"
            + (f"; kept {len(report.kept)} runs already here" if report.kept else "")
        )
        for s in report.skipped:
            typer.echo(f"  skipped {s['run']}: {s['why']}", err=True)
        for run_id, names in report.not_mirrored.items():
            typer.echo(
                f"  {run_id}: restored without {', '.join(names)} (over 5 GiB, never mirrored)",
                err=True,
            )
        typer.echo("next: jigworks index rebuild")
    raise typer.Exit(1 if report.skipped else 0)

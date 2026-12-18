"""``hillab store pull``: runs back from the mirror into a home (the mirror plug-in adds it to
``hillab store``)."""

from __future__ import annotations

from typing import Annotated

import typer

from hillab.cli import HomeOpt, JsonOpt
from hillab.cli.output import emit_json
from hillab.cli.store import writer_or_exit
from hillab.home import Home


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
    manifest's hashes match; then run `hillab index rebuild`."""
    from hillab.service.store.bucket import BucketError, bucket_for
    from hillab.service.store.pull import PullRefused
    from hillab.service.store.pull import pull as do_pull

    h = Home.resolve(home).ensure()
    cfg = h.config().store.mirror
    if cfg is None:
        typer.echo("config.yaml has no store.mirror: set its endpoint and credentials", err=True)
        raise typer.Exit(2)
    writer = writer_or_exit(h, "store pull")
    try:
        report = do_pull(h, bucket_for(cfg, url), merge=merge)
    except PullRefused as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    except BucketError as e:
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
        typer.echo("next: hillab index rebuild")
    raise typer.Exit(1 if report.skipped else 0)

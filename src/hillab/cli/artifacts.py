"""``hillab artifacts``: what the build artifacts take, removing old ones, keeping a run's
(decision 0044)."""

from __future__ import annotations

from typing import Annotated

import typer

from hillab.build import retention
from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json
from hillab.home import ArtifactsConfig, Home

artifacts_app = typer.Typer(
    help="Build artifacts: their size, removing old ones, keeping a run's.", no_args_is_help=True
)
app.add_typer(artifacts_app, name="artifacts")


def _home(home: HomeOpt, *, writes: bool) -> Home:
    h = Home.resolve(home)
    if writes and (why := h.not_as_root()):
        typer.echo(why, err=True)
        raise typer.Exit(2)
    return h.ensure() if writes else h


def _limits(cfg: ArtifactsConfig) -> str:
    age = f"unused for {cfg.keep_days:g} days" if cfg.keep_days else "never by age"
    size = f"over {cfg.max_gb:g} GB in total" if cfg.max_gb else "never by size"
    return f"{age}, {size}"


@artifacts_app.command("status")
def status(home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """How much the artifacts here take, the limits, and the runs kept with `keep`."""
    h = _home(home, writes=False)
    cfg = h.config().artifacts
    p = retention.plan(h, cfg)
    kept = retention.kept(h)
    if json_out:
        emit_json(
            "artifacts.status",
            {
                "bytes": p.total,
                "builds": p.builds,
                "keep_days": cfg.keep_days,
                "max_gb": cfg.max_gb,
                "removable_bytes": p.freed,
                "kept": [{"run_id": r, "at": k["at"]} for r, k in kept.items()],
            },
        )
        return
    typer.echo(f"size      {retention.gb(p.total)}, {p.builds} builds")
    typer.echo(f"removed   {_limits(cfg)}")
    typer.echo(f"next      {retention.gb(p.freed)} would be removed now")
    for run_id, k in kept.items():
        typer.echo(f"kept      {run_id} (since {k['at']})")


@artifacts_app.command("prune")
def prune(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Only say what would be removed.")
    ] = False,
    days: Annotated[
        float | None,
        typer.Option("--days", min=0, help="Unused for this long (default: artifacts.keep_days)."),
    ] = None,
    max_gb: Annotated[
        float | None,
        typer.Option("--max-gb", min=0, help="Down to this size (default: artifacts.max_gb)."),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Remove old build artifacts now, by the limits in config.yaml or those given. 0 turns a
    limit off.

    What was used in the last day stays, and so do the artifacts of unfinished runs, of releases
    (runs of a tag) and of runs kept with `keep`. Records and logs are never touched."""
    h = _home(home, writes=not dry_run)
    cfg = h.config().artifacts
    cfg = ArtifactsConfig(
        keep_days=cfg.keep_days if days is None else days,
        max_gb=cfg.max_gb if max_gb is None else max_gb,
    )
    p = retention.plan(h, cfg) if dry_run else retention.clean(h, cfg)
    if p is None:
        typer.echo("another process is cleaning up now: try again later", err=True)
        raise typer.Exit(1)
    if json_out:
        emit_json(
            "artifacts.prune",
            {
                "dry_run": dry_run,
                "freed_bytes": p.freed,
                "over_bytes": p.over,
                "removed": [
                    {
                        "digest": r.path.name,
                        "build": r.build,
                        "bytes": r.size,
                        "last_used": retention.iso_at(r.used),
                        "why": r.why,
                    }
                    for r in p.removals
                ],
            },
        )
        return
    for r in p.removals:
        what = "build" if r.build else "file"
        typer.echo(
            f"{what} {r.path.name[:12]}  {retention.gb(r.size)}, "
            f"last used {retention.iso_at(r.used)[:10]} ({r.why})"
        )
    if not p.removals:
        typer.echo("nothing to remove")
    else:
        typer.echo(f"{'would free' if dry_run else 'freed'} {retention.gb(p.freed)}")
    if p.over:
        typer.echo(
            f"still {retention.gb(p.over)} over {cfg.max_gb:g} GB: the rest is kept, or was used "
            "in the last day"
        )


@artifacts_app.command("keep")
def keep(
    run_id: Annotated[str, typer.Argument(help="The run whose artifacts to keep.")],
    undo: Annotated[bool, typer.Option("--undo", help="Let them be removed again.")] = False,
    home: HomeOpt = None,
) -> None:
    """Keep a run's build artifacts, whatever the limits. Releases (runs of a tag) are kept
    without it."""
    from hillab.build.artifacts import ArtifactBlobs
    from hillab.records.writer import ResultsTree

    h = _home(home, writes=True)
    if undo:
        if not retention.unkeep(h, run_id):
            typer.echo(f"{run_id} wasn't kept", err=True)
            raise typer.Exit(2)
        typer.echo(f"{run_id}: its artifacts are removed like any others")
        return
    try:
        run = ResultsTree(h.results).read_run(run_id)
    except (OSError, ValueError) as e:
        typer.echo(f"no run {run_id} here", err=True)
        raise typer.Exit(2) from e
    if run.outcome in retention.UNFINISHED:
        typer.echo(f"{run_id} hasn't finished: keep it when it has", err=True)
        raise typer.Exit(2)
    artifacts = retention.run_artifacts(run)
    if not artifacts:
        typer.echo(f"{run_id} built nothing: there are no artifacts to keep", err=True)
        raise typer.Exit(2)
    store = ArtifactBlobs(h.artifacts)
    retention.keep(h, run_id, artifacts)  # before the check: none goes in between
    gone = [a for a in artifacts if not store.path(a).is_file()]
    if len(gone) == len(artifacts):
        retention.unkeep(h, run_id)
        typer.echo(
            f"{run_id}: its artifacts were removed already. `hil repro JOB` builds a job's again",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(
        f"{run_id}: keeping the artifacts of {len(artifacts) - len(gone)} builds"
        + (f" ({len(gone)} were removed already)" if gone else "")
    )

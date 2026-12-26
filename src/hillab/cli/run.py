"""``hillab run``: run the plan locally, now (or through the daemon when one is running)."""

from __future__ import annotations

import signal
from pathlib import Path
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.common import resolve_inventory
from hillab.cli.output import emit_json
from hillab.home import Home
from hillab.plan.compile import Filters

STATUS_MARK = {"passed": "PASS", "failed": "FAIL", "broken": "BRKN", "skipped": "SKIP"}


def human_listener(kind: str, data: dict[str, Any]) -> None:
    if kind == "run_started":
        typer.echo(f"run {data['run_id']}: {data['jobs']} jobs")
    elif kind == "job_started":
        where = f" on {data['station']}" if data.get("station") else ""
        attempt = f" (attempt {data['attempt']})" if data.get("attempt", 1) > 1 else ""
        typer.echo(f"  ...  {data['job']}{where}{attempt}")
    elif kind == "job_retry":
        typer.echo(f"  RTRY {data['job']}: {data['why']}")
    elif kind == "job_finished":
        mark = STATUS_MARK.get(data["status"], data["status"])
        extra = []
        if data.get("flaky"):
            extra.append("flaky")
        if data.get("reason") and data["status"] != "passed":
            extra.append(str(data["reason"]).splitlines()[0][:160])
        typer.echo(f"  {mark} {data['job']}" + (f"  ({'; '.join(extra)})" if extra else ""))
    elif kind == "gate":
        typer.echo(
            f"  gate {data['id']}: {data['result']}"
            + (f"  {data['details']}" if data.get("details") else "")
        )
    elif kind == "run_finished":
        typer.echo(f"run {data['run_id']}: {data['outcome']}")
    elif kind == "environment":
        typer.echo(f"  env  {data['message']}")
    elif kind == "warning":
        typer.echo(f"warning: {data['message']}", err=True)
    elif kind == "error":
        typer.echo(data.get("error", ""), err=True)


@app.command()
def run(
    path: Annotated[Path, typer.Argument(help="Plan file or directory.")] = Path("."),
    event: Annotated[
        str, typer.Option("--event", "-e", help="Event whose selection to run.")
    ] = "manual",
    variant: Annotated[
        list[str] | None, typer.Option("--variant", "-V", help="Only these variants.")
    ] = None,
    only: Annotated[
        list[str] | None,
        typer.Option("--only", help="Only these variant kinds: host, emulated, hardware."),
    ] = None,
    target: Annotated[
        list[str] | None, typer.Option("--target", "-t", help="Only these targets.")
    ] = None,
    test: Annotated[
        list[str] | None, typer.Option("--test", "-T", help="Only these tests.")
    ] = None,
    station: Annotated[
        str | None, typer.Option("--station", "-s", help="Run hardware jobs on this station.")
    ] = None,
    builds_only: Annotated[bool, typer.Option("--builds-only", help="Only build.")] = False,
    inventory: Annotated[
        Path | None, typer.Option("--inventory", "-i", help="Inventory file or directory.")
    ] = None,
    local: Annotated[
        bool, typer.Option("--local", help="Run in this process even if a daemon is running.")
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Run the plan locally, now. Exit code: 0 passed, 1 failed, 3 incomplete (lab failures)."""
    from hillab.sched.engine import Engine, RunError, RunRequest

    h = Home.resolve(home).ensure()
    config = h.config()
    kinds = list(only) if only else None
    if kinds and not set(kinds) <= {"host", "emulated", "hardware"}:
        typer.echo("--only takes host, emulated or hardware", err=True)
        raise typer.Exit(2)
    req = RunRequest(
        plan_root=path.resolve(),
        event=event,
        filters=Filters(
            tests=test or None,
            variants=variant or None,
            kinds=kinds,
            targets=target or None,
            builds_only=builds_only,
        ),
        station=station,
    )

    if not local:
        from hillab.sched.client import DaemonClient

        client = DaemonClient(h)
        if client.alive():
            outcome = client.submit_and_follow(
                req, None if json_out else human_listener, inventory=inventory
            )
            if json_out:
                emit_json("run", outcome)
            raise typer.Exit(_exit_code(outcome.get("outcome")))

    from hillab.sched.client import DaemonClient
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    if local and DaemonClient(h).alive():
        typer.echo("a daemon is running for this home; drop --local to submit to it", err=True)
        raise typer.Exit(2)
    try:
        writer = WriterLock(h).acquire("hillab run")
    except WriterBusy as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    from hillab import audit
    from hillab.plugins import offline_audit_sink as offline

    # audited like the daemon's runs: its leases, secrets and quarantines (decision 0016)
    try:
        with audit.installed(offline(h)):
            inv = resolve_inventory(
                inventory, h, req.plan_root if req.plan_root.is_dir() else req.plan_root.parent
            )
            index = _open_index(h)
            engine = Engine(
                h,
                config,
                inv,
                index=index,
                listener=(lambda k, d: None) if json_out else human_listener,
            )
            try:
                prepared = engine.prepare(req)
            except RunError as e:
                typer.echo(str(e), err=True)
                raise typer.Exit(2) from e

            def on_signal(signum: int, frame: Any) -> None:
                typer.echo(
                    "\ninterrupted: stopping running tests (their teardown and station teardown "
                    "still run) and cancelling queued jobs",
                    err=True,
                )
                engine.cancel()

            old = signal.signal(signal.SIGINT, on_signal)
            try:
                record = engine.execute(prepared)
            finally:
                signal.signal(signal.SIGINT, old)
        clean_up_artifacts(h, config)
    finally:
        writer.release()
    if json_out:
        emit_json("run", record)
    else:
        typer.echo(f"results: {h.results / 'runs' / record.run_id}")
    raise typer.Exit(_exit_code(record.outcome))


def clean_up_artifacts(h: Home, config: Any) -> None:
    """At most once a day, where no daemon does it. Never in the way of the run's result."""
    from hillab.build import retention

    try:
        done = retention.clean(h, config.artifacts, daily=True)
    except Exception as e:
        typer.echo(f"warning: can't clean up old artifacts: {e}", err=True)
        return
    if done is not None and done.removals:
        typer.echo(
            f"removed {len(done.removals)} old build artifacts, {retention.gb(done.freed)} "
            "(artifacts: in config.yaml)",
            err=True,
        )


def _exit_code(outcome: str | None) -> int:
    # `error`: the run never started (its plan, its checkout): 2, as when run here
    return {"passed": 0, "failed": 1, "incomplete": 3, "error": 2}.get(outcome or "", 1)


def _open_index(h: Home) -> Any:
    from hillab.records.index import Index

    return Index(h.index_location)

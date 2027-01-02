"""``hillab daemon``, ``enqueue``, ``status`` and ``logs``."""

from __future__ import annotations

import logging
import signal
import time
from pathlib import Path
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.common import resolve_inventory
from hillab.cli.output import emit_json
from hillab.home import Config, Home
from hillab.util import hostos


@app.command()
def daemon(
    inventory: Annotated[
        Path | None, typer.Option("--inventory", "-i", help="Inventory file or directory.")
    ] = None,
    max_runs: Annotated[
        int | None,
        typer.Option(
            "--max-runs",
            min=1,
            help="Runs executed at the same time, overriding config.yaml's max_runs.",
        ),
    ] = None,
    no_poll: Annotated[
        bool, typer.Option("--no-poll", help="Don't poll configured repos.")
    ] = False,
    listen: Annotated[
        str | None,
        typer.Option(
            "--listen",
            metavar="HOST:PORT",
            help="The API's TCP listener, overriding config.yaml's api.listen.",
        ),
    ] = None,
    no_mirror: Annotated[
        bool,
        typer.Option(
            "--no-mirror",
            help="Don't mirror records to object storage, whatever config.yaml says (a restored "
            "copy, as in the restore drill, must not write into the original's bucket).",
        ),
    ] = False,
    home: HomeOpt = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Start the queue, poller, scheduler and workers (foreground)."""
    hostos.posix_only("hillab daemon")
    from hillab.plugins import StartRefused
    from hillab.sched.daemon import Daemon
    from hillab.sched.writer_lock import WriterBusy

    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    h = Home.resolve(home).ensure()
    config = h.config()
    if listen is not None:
        config = with_listen(config, listen)
    if no_mirror:
        config = without_mirror(config)
    inv = resolve_inventory(inventory, h, Path.cwd(), with_agents=False)
    try:
        d = Daemon(h, config, inv, max_runs=max_runs, poll=not no_poll)
    except StartRefused as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None

    def on_signal(signum: int, frame: Any) -> None:
        d.stop_event.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        d.start()
    except WriterBusy as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    typer.echo(
        f"hillab daemon: home {h.root}, socket {h.socket}, {len(inv.stations) if inv else 0} stations, {len(config.repos)} repos"
        + (f", API on http://{config.api.listen} (tokens required)" if config.api.listen else "")
    )
    try:
        while not d.stop_event.wait(0.5):
            pass
    finally:
        typer.echo("stopping: waiting for running jobs to finish their teardown")
        d.stop()
    if d.writer.lost:  # non-zero: systemd restarts it
        typer.echo(f"stopped: {d.writer.lost}", err=True)
        raise typer.Exit(1)


@app.command()
def enqueue(
    repo: Annotated[
        str | None, typer.Argument(help="Git URL or path (not with --plan-root).")
    ] = None,
    ref: Annotated[str, typer.Argument(help="Branch, tag or commit.")] = "HEAD",
    event: Annotated[str, typer.Option("--event", "-e")] = "manual",
    priority: Annotated[
        str, typer.Option("--priority", help="release, interactive, pr, nightly or background.")
    ] = "pr",
    plan_root: Annotated[
        Path | None,
        typer.Option(
            "--plan-root",
            help="A plan directory on this host, run as it is (no repo; the daemon must be able "
            "to read it).",
        ),
    ] = None,
    only: Annotated[
        list[str] | None,
        typer.Option("--only", help="Only these variant kinds: host, emulated, hardware."),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Add a run to the daemon's queue."""
    from hillab.sched.client import DaemonClient

    h = Home.resolve(home)
    client = DaemonClient(h)
    if not client.alive():
        typer.echo("no daemon is running for this home; start one with `hillab daemon`", err=True)
        raise typer.Exit(2)
    if (repo is None) == (plan_root is None):
        typer.echo("give a repo or --plan-root, not both", err=True)
        raise typer.Exit(2)
    body: dict[str, Any] = {
        "event": event,
        "trigger": "hook" if event in ("push", "tag") else "manual",
        "priority": priority,
    }
    if plan_root is not None:
        body["plan_root"] = str(plan_root.resolve())
    else:
        assert repo is not None
        body["repo"] = str(Path(repo).resolve()) if Path(repo).exists() else repo
        body["ref"] = ref
    if only:
        body["filters"] = {"kinds": list(only)}
    run_id = client.submit(body)
    if json_out:
        emit_json("enqueue", {"run_id": run_id})
    else:
        typer.echo(run_id)


@app.command()
def events(
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="A coordinator's API (HILLAB_TOKEN or `hillab login`). Default: this "
            "machine's daemon.",
        ),
    ] = None,
    home: HomeOpt = None,
) -> None:
    """Follow the lab's changes live: one JSON line per event. Ctrl-C stops."""
    import json

    from hillab.sched.client import DaemonClient, DaemonError, credential_for

    if url is not None:
        credential = credential_for(url)
        if not credential:
            typer.echo(
                f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`",
                err=True,
            )
            raise typer.Exit(2)
        client = DaemonClient(None, url=url, token=credential)
    else:
        client = DaemonClient(Home.resolve(home))
    try:
        for kind, data in client.stream("/events"):
            typer.echo(json.dumps({"event": kind, "data": data}, default=str))
    except KeyboardInterrupt:
        pass
    except (OSError, DaemonError) as e:
        typer.echo(f"events: {e}", err=True)
        raise typer.Exit(1) from None


@app.command()
def status(
    run_id: Annotated[
        str | None, typer.Argument(help="A run id; default: queue and recent runs.")
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Queue, running jobs, or a run summary."""
    from hillab.records.writer import ResultsTree
    from hillab.sched.client import DaemonClient

    h = Home.resolve(home)
    if run_id:
        try:
            run = ResultsTree(h.results).read_run(run_id)
        except FileNotFoundError:
            typer.echo(f"no run {run_id}", err=True)
            raise typer.Exit(2) from None
        if json_out:
            emit_json("status.run", run)
            return
        typer.echo(
            f"run {run.run_id}  {run.project}  {run.event}  {run.ref or ''}@{(run.commit or '')[:10]}  {run.outcome}"
        )
        for j in run.jobs:
            extra = f"  [{', '.join(j.diagnoses)}]" if j.diagnoses else ""
            flaky = " flaky" if j.flaky else ""
            where = f" on {j.station_id}" if j.station_id else ""
            typer.echo(f"  {j.status:<8} {j.key}{where}{flaky}{extra}  {j.job_id}")
        for g in run.gates:
            typer.echo(f"  gate {g.id}: {g.result}  {'; '.join(g.details)}")
        return
    data: dict[str, Any] = {"daemon": False}
    client = DaemonClient(h)
    if client.alive():
        data = {"daemon": True, **client.get("/status")}
    if h.has_index():
        from hillab.cli.common import read_index

        data["recent"] = read_index(h).runs(limit=10)
    if json_out:
        emit_json("status", data)
        return
    running = "running" if data["daemon"] else "not running"
    built = f" (hillab {data['version']})" if data.get("version") else ""
    typer.echo(f"daemon: {running}{built}")
    for q in data.get("queue", []):
        project = f"  {q['project']}" if q.get("project") else ""
        typer.echo(f"  {q['state']:<8} {q['run_id']}  priority {q['priority']}{project}")
    share = data.get("share") or {}
    if share.get("projects"):
        from hillab.util.timefmt import format_duration

        off = "" if share.get("fair_share", True) else ", fair share off"
        half = format_duration(share.get("half_life_s", 0))
        typer.echo(f"  share (half-life {half}{off}):")
        for name, p in share["projects"].items():
            labs = ", ".join(f"{lab or '-'} {s:g}s" for lab, s in p["labs"].items())
            typer.echo(
                f"    {name:<20} weight {p['weight']:g}  used {p['usage_s']:g}s"
                f"  running {p['running']}  queued {p['queued']}" + (f"  ({labs})" if labs else "")
            )
    held = data.get("held") or {}
    for sid, st in sorted(data.get("stations", {}).items()):
        typer.echo(
            f"  station {sid:<28} {st['state']:<11} health {st['health']:.2f}"
            + (f"  owner {st['owner']}" if st.get("owner") else "")
            + (f"  drain pending: {st['drain_pending']}" if st.get("drain_pending") else "")
            + (f"  {'; '.join(st.get('drains') or [])}" if st["state"] == "drained" else "")
            + (f"  on hold: {held[sid]}" if sid in held else "")
        )
    # shared equipment that isn't ready (decision 0039), with the stations behind it
    for p in data.get("equipment") or []:
        if p["state"] == "ready":
            continue
        typer.echo(f"  equipment {p['id']:<26} {p['state']:<11} {p.get('detail') or ''}".rstrip())
        typer.echo(f"            behind it: {', '.join(p['stations']) or 'no stations'}")
    for n, ag in sorted(data.get("agents", {}).items()):
        typer.echo(
            f"  agent   {n:<28} {ag['link']:<11} "
            f"{'tunnel' if ag.get('tunnel') else ag['url']}  seen {ag['last_seen_s']:g}s ago"
            f"  {len(ag['stations'])} stations"
            + _quality(ag.get("quality"))
            + (f"  hillab {ag['version']}" if ag.get("version") else "")
            + (" (not the coordinator's release)" if ag.get("other_release") else "")
        )
        if ag.get("profile"):
            from hillab.placement import describe_profile

            typer.echo(f"          {describe_profile(ag['profile'])}")
    for r in data.get("recent", []):
        typer.echo(
            f"  {r['id']}  {r['project']:<16} {r['event']:<8} {(r['ref'] or ''):<12} {r['outcome']}"
        )


@app.command()
def logs(
    job_id: Annotated[str, typer.Argument(help="A job id (j_...).")],
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing until the job finishes.")
    ] = False,
    home: HomeOpt = None,
) -> None:
    """Print a job's console and runner logs (latest attempt)."""
    h = Home.resolve(home)
    matches = list((h.results / "runs").glob(f"*/jobs/{job_id}"))
    if not matches:
        typer.echo(f"no job {job_id}", err=True)
        raise typer.Exit(2)
    job_dir = matches[0]
    offsets: dict[Path, int] = {}

    def dump() -> None:
        attempts = (
            sorted((job_dir / "attempts").glob("*"), key=lambda p: int(p.name))
            if (job_dir / "attempts").exists()
            else []
        )
        if not attempts:
            return
        att = attempts[-1] / "attachments"
        files = sorted([*att.glob("console-*.log"), *att.glob("*.log")]) if att.exists() else []
        for f in dict.fromkeys(files):
            data = f.read_bytes()
            start = offsets.get(f, 0)
            if len(data) > start:
                if start == 0:
                    typer.echo(f"==> {f.relative_to(job_dir)} <==")
                typer.echo(data[start:].decode(errors="replace"), nl=False)
                offsets[f] = len(data)

    dump()
    if follow:
        while not any((job_dir / "attempts").glob("*/record.json")) or _job_running(h, job_dir):
            time.sleep(0.5)
            dump()
        dump()


def _job_running(h: Home, job_dir: Path) -> bool:
    from hillab.records.writer import ResultsTree

    run_id = job_dir.parent.parent.name
    try:
        run = ResultsTree(h.results).read_run(run_id)
    except FileNotFoundError:
        return False
    return any(j.job_id == job_dir.name and j.status in ("queued", "running") for j in run.jobs)


@app.command()
def githook(
    install: Annotated[
        Path | None, typer.Option("--install", help="Bare repo to install post-receive into.")
    ] = None,
    home: HomeOpt = None,
) -> None:
    """Print (or install) a post-receive hook that enqueues a run for each pushed branch or tag."""
    from hillab.git.githook import install as do_install
    from hillab.git.githook import render

    if install is None:
        typer.echo(render(home), nl=False)
        return
    typer.echo(f"installed {do_install(install.resolve(), home)}")


def with_listen(config: Config, listen: str) -> Config:
    """``config`` with ``api.listen`` set to ``listen`` (``daemon --listen HOST:PORT``)."""
    host, sep, port = listen.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise typer.BadParameter(
            f"{listen!r}: give HOST:PORT, e.g. 0.0.0.0:8470", param_hint="--listen"
        )
    return config.model_copy(update={"api": config.api.model_copy(update={"listen": listen})})


def without_mirror(config: Config) -> Config:
    """``config`` with no ``store.mirror`` (``daemon --no-mirror``)."""
    return config.model_copy(update={"store": config.store.model_copy(update={"mirror": None})})


def _quality(q: dict[str, Any] | None) -> str:
    """An agent's link quality for `hillab status` (decision 0022)."""
    if not q:
        return ""
    if not q.get("measured"):
        return "  link not measured"
    return (
        f"  rtt {q['rtt_ewma_ms']:g} ms (max {q['rtt_max_ms'] or 0:g})"
        f"  jitter {q['jitter_ms']:g} ms  loss {q['loss'] * 100:g}%"
    )

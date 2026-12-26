"""``hillab agent``: serve this host's stations to a coordinator (M5)."""

from __future__ import annotations

import logging
import os
import secrets
import signal
import socket
from pathlib import Path
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.common import resolve_inventory
from hillab.home import Home
from hillab.util import hostos

SandboxOpt = Annotated[
    str | None,
    typer.Option(
        "--sandbox",
        help="Run untrusted attempts in a rootless container of this engine each (podman or "
        "docker). Without it the worker takes no untrusted work.",
    ),
]


NoSecretsOpt = Annotated[
    bool,
    typer.Option(
        "--no-secrets",
        help="Refuse secrets for trusted attempts: the coordinator then sends "
        "this worker no job that needs one. Implied by --untrusted-only and by a sandbox for "
        "trusted runs.",
    ),
]


UntrustedOnlyOpt = Annotated[
    bool,
    typer.Option(
        "--untrusted-only",
        help="With --sandbox: take only untrusted runs' jobs (fork PRs, approved commits); "
        "trusted runs keep running where they did.",
    ),
]


agent_app = typer.Typer(
    help="Serve this host's stations to a coordinator; adopt or disown an agent name."
)
app.add_typer(agent_app, name="agent")


@agent_app.callback(invoke_without_command=True)
def agent(
    ctx: typer.Context,
    coordinator: Annotated[
        str | None,
        typer.Option(
            "--coordinator",
            "-c",
            envvar="HILLAB_COORDINATOR",
            help="The daemon's API URL (its api.listen), e.g. http://ci-host:8780.",
        ),
    ] = None,
    inventory: Annotated[
        Path | None, typer.Option("--inventory", "-i", help="This host's inventory.")
    ] = None,
    listen: Annotated[
        str | None,
        typer.Option(
            "--listen",
            help="host:port to serve the agent API on (default 127.0.0.1:8790 when dialing "
            "out, else 0.0.0.0:8790).",
        ),
    ] = None,
    advertise: Annotated[
        str | None,
        typer.Option(
            "--advertise",
            help="URL the coordinator uses to reach this agent. Without it, an agent with "
            "--coordinator dials out instead (one WebSocket; nothing listens on the network).",
        ),
    ] = None,
    name: Annotated[
        str | None, typer.Option("--name", help="Agent name (default: the host name).")
    ] = None,
    builds: Annotated[
        list[str] | None,
        typer.Option(
            "--builds",
            help="Offer builds of this system to the coordinator (repeatable): zephyr, "
            "esp-idf, yocto, a plug-in's, or command (a plan's own build command). "
            "They run in this home with its config.yaml's build limits.",
        ),
    ] = None,
    runs: Annotated[
        list[str] | None,
        typer.Option(
            "--runs",
            help="Take these jobs from the coordinator too (repeatable): tests (test code for "
            "lab stations, through the coordinator) and sims (simulated and container tests).",
        ),
    ] = None,
    sandbox: SandboxOpt = None,
    untrusted_only: UntrustedOnlyOpt = False,
    no_secrets: NoSecretsOpt = False,
    home: HomeOpt = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Serve this host's stations to a coordinator daemon (foreground).

    The coordinator token (scope `agent`) is read from HILLAB_AGENT_TOKEN, never the command
    line. With --coordinator and no --advertise, the agent dials out: it keeps one WebSocket open
    to the coordinator, which reaches the agent's API through it, so the bench host needs no
    inbound port. Without --coordinator the agent only serves: a coordinator can still use it
    through an inventory file with an `agent:` block (name, url, key: env:NAME).

    On the coordinator, `hillab agent adopt NAME --token TOKEN` binds an agent name to its
    token and `hillab agent disown NAME` unbinds it.
    """
    if ctx.invoked_subcommand is not None:
        return
    _serve(
        coordinator,
        inventory,
        listen,
        advertise,
        name,
        builds,
        runs,
        home,
        verbose,
        sandbox=sandbox,
        untrusted_only=untrusted_only,
        no_secrets=no_secrets,
    )


def _serve(
    coordinator: str | None,
    inventory: Path | None,
    listen: str | None,
    advertise: str | None,
    name: str | None,
    builds: list[str] | None,
    runs: list[str] | None,
    home: Path | None,
    verbose: bool,
    worker: bool = False,
    sandbox: str | None = None,
    untrusted_only: bool = False,
    no_secrets: bool = False,
) -> None:
    h = Home.resolve(home).ensure()
    cfg = h.config().agent  # what no option says
    coordinator = coordinator or cfg.coordinator
    listen = listen or cfg.listen
    # a worker always dials out
    advertise = None if worker else advertise or cfg.advertise
    name = name or cfg.name
    builds = builds or cfg.builds
    runs = runs or list(cfg.runs) or (list(RUNS) if worker else [])
    sandbox = sandbox or cfg.sandbox
    untrusted_only = untrusted_only or cfg.untrusted_only
    no_secrets = no_secrets or cfg.no_secrets
    if worker or builds or runs or sandbox:
        hostos.posix_only(
            "A worker (hillab worker, or an agent with --builds, --runs or --sandbox)"
        )
    import uvicorn

    from hillab.remote.agent import Agent, create_agent_app

    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    for problem in hostos.windows_problems():
        logging.getLogger("hillab.agent").warning("%s", problem)
    # a worker serves no stations, whatever the config or the directory has
    inv = None if worker else resolve_inventory(inventory, h, Path.cwd(), with_agents=False)
    offers = sorted(set(builds or []))
    takes = sorted(set(runs or []))
    bad = [r for r in takes if r not in RUNS]
    if bad:
        typer.echo(f"--runs takes {', '.join(RUNS)}, not {', '.join(bad)}", err=True)
        raise typer.Exit(2)
    if worker and not coordinator:
        typer.echo(
            "a worker needs --coordinator (or HILLAB_COORDINATOR, or agent.coordinator in "
            "config.yaml)",
            err=True,
        )
        raise typer.Exit(2)
    if takes and not coordinator:
        typer.echo("--runs needs --coordinator: tests reach their stations there", err=True)
        raise typer.Exit(2)
    if (inv is None or not inv.stations) and not offers and not takes:
        typer.echo(
            "no inventory: pass --inventory (or set `inventory:` in config.yaml), "
            "or offer builds (--builds yocto) or other jobs (--runs tests)",
            err=True,
        )
        raise typer.Exit(2)
    if inv is None:
        from hillab.station.inventory import Inventory

        inv = Inventory()
    offerable = offerable_builds()
    unknown = [s for s in offers if s not in offerable]
    if unknown:
        typer.echo(
            f"can't offer builds of {', '.join(unknown)}: only {', '.join(offerable)}", err=True
        )
        raise typer.Exit(2)
    dial_out = bool(coordinator) and not advertise
    listen = listen or ("127.0.0.1:8790" if dial_out else "0.0.0.0:8790")
    host, _, port_s = listen.rpartition(":")
    port = int(port_s)
    agent_name = name or socket.gethostname().split(".")[0]
    url = "tunnel" if dial_out else advertise or f"http://{socket.gethostname()}:{port}"
    tunnel = None
    jobs = None
    if untrusted_only and sandbox is None:
        typer.echo("--untrusted-only needs --sandbox", err=True)
        raise typer.Exit(2)
    from hillab import plugins

    no_workers = "needs the workers plug-in, which isn't loaded (HILLAB_PLUGINS)"
    sb = None
    if sandbox is not None:
        try:
            sb = plugins.worker_sandbox(sandbox, h.config().sandbox, h.root)
        except ValueError as e:
            typer.echo(f"--sandbox {sandbox}: {e}", err=True)
            raise typer.Exit(2) from e
        if sb is None:
            typer.echo(f"--sandbox {no_workers}", err=True)
            raise typer.Exit(2)
    if offers or takes:
        limits = h.config().builds
        jobs = plugins.worker_jobs(
            h,
            offers,
            lambda d: a.artifact_path(d),
            cpus=limits.cpus,
            memory=limits.memory,
            builds_at_once=limits.at_once,
            accept_licenses=limits.accept_licenses,
            runs=takes,
            coordinator=coordinator,
            sandbox=sb,
            untrusted_only=untrusted_only,
            no_secrets=no_secrets,
        )
        if jobs is None:
            typer.echo(f"--builds and --runs {no_workers}", err=True)
            raise typer.Exit(2)
        jobs.recover()  # before it takes a job: a killed worker's unredacted leftovers go
    a = Agent(inv, h.root / "agent", h.locks, name=agent_name, key=_key(h), jobs=jobs)
    a.start_expiry()
    a.start_clean_up(h, h.config().artifacts)
    token = os.environ.get("HILLAB_AGENT_TOKEN")
    if coordinator:
        if not token:
            typer.echo("set HILLAB_AGENT_TOKEN to a coordinator token with scope `agent`", err=True)
            raise typer.Exit(2)
        if dial_out:
            from hillab.remote.tunnel import DialOut

            tunnel = DialOut(coordinator, agent_name, token, port)
            tunnel.start()
        a.start_registration(coordinator, token, url)
    server = uvicorn.Server(
        uvicorn.Config(create_agent_app(a), host=host or "0.0.0.0", port=port, log_level="warning")
    )

    def on_signal(signum: int, frame: Any) -> None:
        a.stopping.set()  # before in-flight requests finish: a canary failing now is the stop's
        server.should_exit = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    typer.echo(
        (
            f"hillab worker {agent_name}"
            if worker
            else f"hillab agent {agent_name}: {len(inv.stations)} stations"
        )
        + (f", builds of {', '.join(offers)}" if offers else "")
        + (f", runs {', '.join(takes)}" if takes else "")
        + (f", untrusted attempts in {sandbox} sandboxes" if sandbox else "")
        + (" (untrusted runs only)" if untrusted_only else "")
        + ("" if jobs is None or jobs.takes_secrets() else ", no secrets")
        + f", serving on {listen}"
        + (" through a tunnel" if dial_out else f" as {url}")
        + (f", registering with {coordinator}" if coordinator else "")
    )
    try:
        server.run()
    finally:
        typer.echo("stopping: tearing down leased stations")
        a.stop()
        if tunnel is not None:
            tunnel.stop()


RUNS = ("sims", "tests")


def offerable_builds() -> tuple[str, ...]:
    """What --builds offers: an installed build system, or "command" (a plan's own build
    command)."""
    from hillab.build import systems

    return ("command", *systems.names())


@app.command()
def worker(
    coordinator: Annotated[
        str | None,
        typer.Option(
            "--coordinator",
            "-c",
            envvar="HILLAB_COORDINATOR",
            help="The daemon's API URL (its api.listen), e.g. http://ci-host:8780.",
        ),
    ] = None,
    runs: Annotated[
        list[str] | None,
        typer.Option(
            "--runs",
            help="The jobs it takes (repeatable): tests, sims. Default: both.",
        ),
    ] = None,
    builds: Annotated[
        list[str] | None,
        typer.Option("--builds", help="Builds of this system too (repeatable; e.g. yocto)."),
    ] = None,
    name: Annotated[
        str | None, typer.Option("--name", help="Worker name (default: the host name).")
    ] = None,
    listen: Annotated[
        str | None, typer.Option("--listen", help="host:port of its local API (127.0.0.1:8790).")
    ] = None,
    sandbox: SandboxOpt = None,
    untrusted_only: UntrustedOnlyOpt = False,
    no_secrets: NoSecretsOpt = False,
    home: HomeOpt = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Run jobs for a coordinator daemon (foreground): test code, simulations,
    builds. It serves no stations and dials out like an agent: nothing listens on the network.

    The coordinator token (scope `agent`) is read from HILLAB_AGENT_TOKEN. Test code reaches
    lab stations through the coordinator with a token for its attempt's stations only.
    """
    _serve(
        coordinator,
        None,
        listen,
        None,
        name,
        builds,
        runs,
        home,
        verbose,
        True,
        sandbox=sandbox,
        untrusted_only=untrusted_only,
        no_secrets=no_secrets,
    )


def _key(h: Home) -> str:
    """The agent's own key, kept across restarts so the coordinator's copy stays valid."""
    path = h.root / "agent" / "key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    return key


# ---------------------------------------------------------------- owners (on the coordinator)
@agent_app.command("adopt")
def adopt(
    name: Annotated[str, typer.Argument(help="The agent's (or worker's) name.")],
    token: Annotated[
        str,
        typer.Option("--token", help="The token it registers with: its name or id (token list)."),
    ],
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Bind an agent name to the token it registers with (on the coordinator).

    A name the coordinator knows (an agent registered before names had owners, or over the Unix
    socket) is refused to every token until it is adopted; then only this token may register
    it. Over the Unix socket, or on the home itself when no daemon runs. Audited."""
    out = _owner_change(home, name, "adopt", token)
    if json_out:
        from hillab.cli.output import emit_json

        emit_json("agent.adopt", out)
        return
    typer.echo(f"agent {name}: bound to token {token} ({out['token']})")


@agent_app.command("disown")
def disown(
    name: Annotated[str, typer.Argument(help="The agent's (or worker's) name.")],
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Unbind an agent name from its token (on the coordinator): no token may register it until
    it is adopted again. Over the Unix socket, or on the home when no daemon runs. Audited."""
    out = _owner_change(home, name, "disown", None)
    if json_out:
        from hillab.cli.output import emit_json

        emit_json("agent.disown", out)
        return
    typer.echo(f"agent {name}: bound to no token (was {out['owner']})")


def _owner_change(home: Path | None, name: str, what: str, token: str | None) -> dict[str, Any]:
    from hillab.sched.client import DaemonClient, DaemonError

    h = Home.resolve(home).ensure()
    client = DaemonClient(h)  # the Unix socket: the API refuses these over TCP
    try:
        if client.alive():
            body = {"token": token} if token is not None else {}
            return client.post(f"/agents/{name}/{what}", body)
        return _owner_change_offline(h, name, what, token)
    except (DaemonError, ValueError) as e:
        typer.echo(f"not done: {e}", err=True)
        raise typer.Exit(1) from e


def _owner_change_offline(h: Home, name: str, what: str, token: str | None) -> dict[str, Any]:
    """No daemon runs: the owner record on the home itself, audited (required) first."""
    from hillab import audit
    from hillab.api.tokens import TokenRegistry
    from hillab.plugins import offline_audit_sink as offline
    from hillab.principal import local
    from hillab.remote.registry import (
        adopt_check,
        find_token,
        read_owners,
        remove_owner,
        write_owner_record,
    )
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    try:
        writer = WriterLock(h).acquire(f"agent {what}")
    except WriterBusy as e:
        raise ValueError(str(e)) from e
    agents_dir = h.root / "agents"
    try:
        current = read_owners(agents_dir).get(name)
        with audit.installed(offline(h)):
            try:
                if what == "adopt":
                    assert token is not None
                    entry = find_token(TokenRegistry(h.tokens).list(), token)
                    owner = adopt_check(name, entry, current)
                    audit.emit(
                        "agent.adopted",
                        actor=local(),
                        subject=audit.Subject("agent", name),
                        owner=owner["token"],
                        token_name=entry.name,
                        labs=owner["labs"],
                        projects=owner["projects"],
                    )
                    write_owner_record(agents_dir, name, owner)
                    return {"agent": name, **owner}
                held = (current or {}).get("token")
                if held is None:
                    raise ValueError(f"agent {name} is bound to no token")
                audit.emit(
                    "agent.disowned",
                    actor=local(),
                    subject=audit.Subject("agent", name),
                    owner=held,
                )
                remove_owner(agents_dir, name)
                return {"agent": name, "owner": held}
            except audit.AuditUnavailable as e:
                raise ValueError(str(e)) from e
    finally:
        writer.release()

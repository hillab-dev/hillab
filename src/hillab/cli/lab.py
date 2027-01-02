"""``hillab lab``: inventory, station state and driver self-checks."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.common import resolve_inventory
from hillab.cli.output import emit_json
from hillab.home import Home

lab_app = typer.Typer(help="Inventory, station state and driver self-checks.", no_args_is_help=True)
app.add_typer(lab_app, name="lab")

InvOpt = Annotated[
    Path | None, typer.Option("--inventory", "-i", help="Inventory file or directory.")
]

# Daemon calls that run canaries: a few minutes for most boards, but a Linux board's writes a whole
# disk image and boots it. The daemon and the agent have the canary's own limits; this is past them.
CANARY_WAIT_S = 3600.0


def _inventory(inventory: Path | None, home: Path | None):
    h = Home.resolve(home)
    inv = resolve_inventory(inventory, h, Path.cwd())
    if inv is None:
        typer.echo(
            "no inventory: pass --inventory, set 'inventory' in config.yaml, or run in a dir with lab/",
            err=True,
        )
        raise typer.Exit(2)
    return h, inv


def station_states(h: Home) -> dict[str, dict]:
    """Current state per station from the index, if one exists."""
    if not h.has_index():
        return {}
    from hillab.cli.common import read_index
    from hillab.sched.state import SchedState

    return SchedState(read_index(h)).station_states()


def _on_hold(h: Home) -> dict[str, str]:
    """The stations behind equipment that is out of service, and why, if a daemon runs here."""
    from hillab.sched.client import DaemonClient, DaemonError

    client = DaemonClient(h)
    try:
        return (client.get("/status", timeout=10).get("held") or {}) if client.alive() else {}
    except (DaemonError, OSError):
        return {}


@lab_app.command("list")
def lab_list(inventory: InvOpt = None, home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """List stations, their labels and state."""
    h, inv = _inventory(inventory, home)
    states = station_states(h)
    held = _on_hold(h)
    rows = []
    for st in inv.stations:
        state = states.get(st.qualified_id, {})
        rows.append(
            {
                "id": st.qualified_id,
                "host": st.host,
                "state": state.get("state", "ready"),
                "health": state.get("health", 0.0),
                "on_hold": held.get(st.qualified_id),
                "targets": [d.target for d in st.devices],
                "labels": st.labels,
            }
        )
    if json_out:
        emit_json("lab.list", rows)
        return
    width = max((len(r["id"]) for r in rows), default=10)
    for r in rows:
        labels = " ".join(f"{k}={v}" for k, v in r["labels"].items())
        hold = f"  on hold: {r['on_hold']}" if r["on_hold"] else ""
        typer.echo(
            f"{r['id']:<{width}}  {r['state']:<11}  {', '.join(r['targets'])}  {labels}{hold}"
        )


@lab_app.command("drivers")
def lab_drivers(json_out: JsonOpt = False) -> None:
    """The drivers installed here, HIL Lab's own and other packages'."""
    from hillab.station.drivers import registry

    rows = [
        {"slot": d.slot, "name": d.name, "maturity": d.maturity, "source": d.source}
        for d in registry.drivers()
    ]
    failed = registry.failed()
    if json_out:
        emit_json("lab.drivers", {"drivers": rows, "failed": failed})
        return
    for r in rows:
        typer.echo(f"{r['slot']:<10} {r['name']:<12} {r['maturity']:<12} {r['source']}")
    for name, why in failed.items():
        typer.echo(f"{name}: did not load ({why})", err=True)


def _equipment(h: Home, inv: Any) -> list[dict]:
    from hillab.sched.equipment import of_home

    return of_home(h.root / "agents", inv)


def _piece_line(p: dict) -> str:
    name = f"  {p['name']}" if p.get("name") else ""
    label = f"  label {p['label']}" if p.get("label") else ""
    return f"{p['id']}{name}{label}"


def _check_line(p: dict) -> str:
    """The inventory's own check of a piece, and how it last went."""
    word = {True: "passes", False: "fails", None: "hasn't run yet"}[p.get("check_ok")]
    return f"{p['check']} check {word}"


@lab_app.command("equipment")
def lab_equipment(
    inventory: InvOpt = None, home: HomeOpt = None, json_out: JsonOpt = False
) -> None:
    """List shared equipment (hubs, hub ports, network plugs), each under what it's behind,
    with the stations that depend on it."""
    from hillab.sched.equipment import tree

    h, inv = _inventory(inventory, home)
    pieces = _equipment(h, inv)
    if json_out:
        emit_json("lab.equipment", pieces)
        return
    if not pieces:
        typer.echo("no shared equipment: no station's drivers or inventory name any")
        return
    for depth, p in tree(pieces):
        typer.echo(
            "  " * depth
            + _piece_line(p)
            + f"  ({', '.join(p['stations']) or 'no stations'})"
            + (f"  [{_check_line(p)}]" if p.get("check") else "")
        )


def _piece_path(piece_id: str) -> str:
    """A piece's id in a daemon route: ``~`` for ``/``, ``#`` escaped."""
    from urllib.parse import quote

    from hillab.station.equipment import split

    try:
        split(piece_id)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    return quote(piece_id.replace("/", "~"), safe=":~")


def _equipment_op(h: Home, piece_id: str, op: str, body: dict, json_out: bool) -> None:
    """requalify, drain, undrain a piece of shared equipment: through the daemon only (its
    check runs on the piece's agent)."""
    from hillab.sched.client import DaemonClient, DaemonError

    path = f"/equipment/{_piece_path(piece_id)}/{op}"
    client = DaemonClient(h)
    if not client.alive():
        typer.echo(f"{op} of equipment needs the daemon running", err=True)
        raise typer.Exit(2)
    try:
        res = client.post(path, body, timeout=CANARY_WAIT_S)
    except DaemonError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    if json_out:
        emit_json(f"lab.{op}", res)
        return
    for s in res.get("steps") or []:
        mark = {True: "ok", False: "!!", None: "--"}[s["ok"]]
        typer.echo(f"  [{mark}] {s['step']}: {s['message']}")
    typer.echo(f"{res['equipment']}: {res['state']}")
    if op == "requalify" and not res.get("ok"):
        raise typer.Exit(1)


def _show_equipment(h: Home, inv: Any, piece_id: str, json_out: bool) -> None:
    from hillab.station.equipment import split

    try:
        split(piece_id)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    pieces = {p["id"]: p for p in _equipment(h, inv)}
    p = pieces.get(piece_id)
    if p is None:
        typer.echo(f"no equipment {piece_id!r} (see `hillab lab equipment`)", err=True)
        raise typer.Exit(2)
    from hillab.sched.equipment import read_events, read_states

    under = sorted(q["id"] for q in pieces.values() if q["behind"] == piece_id)
    state = read_states(h.root / "equipment").get(piece_id, {"state": "ready"})
    events = read_events(h.root / "equipment", piece_id, limit=20)
    data = {**p, "under": under, "state": state, "events": events}
    if json_out:
        emit_json("lab.show", data)
        return
    typer.echo(_piece_line(p) + f"  state={state['state']}")
    if state.get("detail"):
        typer.echo(f"  why: {state['detail']}")
    if p.get("behind"):
        typer.echo(f"  behind: {p['behind']}")
    for q in under:
        typer.echo(f"  holds: {q}")
    typer.echo(f"  stations: {', '.join(p['stations']) or 'none'}")
    if p.get("check"):
        typer.echo(f"  {_check_line(p)}")
    elif p.get("declared") == "inventory":
        typer.echo("  named in the inventory only, without a check")
    for ev in events:
        what = ev.get("state") or ev.get("code") or ""
        who = f" on {ev['station']}" if ev.get("station") else ""
        typer.echo(f"  {ev['at']}  {ev['kind']:<15} {what}{who}  {ev.get('detail') or ''}".rstrip())


@lab_app.command("show")
def lab_show(
    station: str, inventory: InvOpt = None, home: HomeOpt = None, json_out: JsonOpt = False
) -> None:
    """Show one station (devices, drivers, state and recent events), or a piece of shared
    equipment by its id (``pi/hub:1-1.2``)."""
    h, inv = _inventory(inventory, home)
    if ":" in station:
        _show_equipment(h, inv, station, json_out)
        return
    try:
        st = inv.get(station)
    except KeyError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    state = station_states(h).get(st.qualified_id, {})
    events: list[dict] = []
    if h.has_index():
        from hillab.cli.common import read_index
        from hillab.sched.state import SchedState

        events = SchedState(read_index(h)).station_events(st.qualified_id, limit=20)
    from hillab.station.drivers import experimental_drivers

    data = {
        "station": st.model_dump(),
        "state": state,
        "events": events,
        "experimental": experimental_drivers(st),
        "missing_drivers": (lacks := _lacking_drivers(h, st)),
    }
    if json_out:
        emit_json("lab.show", data)
        return
    typer.echo(
        f"{st.qualified_id}  host={st.host}  state={state.get('state', 'ready')}  health={state.get('health', 0.0):.2f}"
    )
    typer.echo("  labels: " + " ".join(f"{k}={v}" for k, v in st.labels.items()))
    for d in st.devices:
        typer.echo(f"  device {d.role}: {d.target}  serial={d.serial}")
        for where, cap, cfg in d.drivers():
            if cap in ("flash", "console", "power"):
                mark = " (default)" if getattr(cfg, "default", False) else ""
                typer.echo(f"    {where}: {cfg.driver} {cfg.settings}{mark}")
    for inst in st.instruments:
        typer.echo(f"  instrument {inst.id}: {inst.kind} via {inst.driver}")
    if st.canary:
        typer.echo(f"  canary: {st.canary.image} expects {st.canary.expect!r}")
    for line in experimental_drivers(st):
        typer.echo(f"  warning: {line}")
    if lacks:
        typer.echo(f"  warning: {lacks}")
    for ev in events:
        typer.echo(f"  {ev['at']}  {ev['kind']:<12} {ev.get('detail') or ''}")


class _StationDone(Exception):
    """lab check: nothing more to check on this station."""


def _lacking_drivers(h: Any, st: Any) -> str | None:
    """What a remote station's agent lacks of its drivers, by the agent's last profile
    (decision 0021): the scheduler gives such a station no jobs."""
    from hillab.remote.registry import read_profiles
    from hillab.station.drivers import missing_on_agent

    lacks = missing_on_agent(st, read_profiles(h.root / "agents"))
    if not lacks:
        return None
    assert st.agent is not None
    return (
        f"agent {st.agent.name} has no {', '.join(lacks)} driver installed: "
        "the station gets no jobs until it has"
    )


@lab_app.command("check")
def lab_check(
    station: Annotated[str | None, typer.Argument(help="Station id; default all.")] = None,
    canary: Annotated[
        bool,
        typer.Option("--canary/--no-canary", help="Also flash the canary and expect its banner."),
    ] = True,
    wiring: Annotated[
        bool,
        typer.Option(
            "--wiring/--no-wiring",
            help="Switch each board's power off and on to prove it's wired to that switch.",
        ),
    ] = True,
    inventory: InvOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Driver self-check per station, then (by default) power-cycle, flash the canary and expect its banner."""
    from hillab.station.canary import run_canary
    from hillab.station.drivers import experimental_drivers
    from hillab.station.drivers.base import DriverError
    from hillab.station.handle import _power_up_for_console, check_power_wiring, open_station
    from hillab.station.lock import StationBusy, StationLock

    h, inv = _inventory(inventory, home)
    h.ensure()
    stations = [inv.get(station)] if station else inv.stations
    results = []
    all_ok = True
    for st in stations:
        res: dict = {
            "station": st.qualified_id,
            "checks": [],
            "canary": None,
            "experimental": experimental_drivers(st),
            # settings its drivers don't have (decision 0021): ignored, maybe a typo
            "ignored_settings": [w for w in inv.warnings if f": station {st.id}: " in w],
        }
        try:
            with StationLock(h.locks, st.qualified_id):
                try:
                    handle = open_station(st, open_consoles=False)
                except DriverError as e:
                    # one station's driver that won't open (not installed, unreachable) fails
                    # that station; the others are still checked
                    res["checks"].append(
                        {"node": "-", "capability": "open", "ok": False, "message": str(e)}
                    )
                    raise _StationDone from None
                try:
                    for node in handle.nodes.values():
                        # A board left off by station teardown has no console port until powered.
                        try:
                            _power_up_for_console(node)
                        except DriverError as e:
                            res["checks"].append(
                                {
                                    "node": node.role,
                                    "capability": "power",
                                    "ok": False,
                                    "message": str(e),
                                }
                            )
                        for cap, ok, msg in node.self_check():
                            res["checks"].append(
                                {"node": node.role, "capability": cap, "ok": ok, "message": msg}
                            )
                        if wiring:
                            try:
                                wired = check_power_wiring(node)
                            except DriverError as e:
                                wired = (False, str(e))
                            if wired is not None:
                                res["checks"].append(
                                    {
                                        "node": node.role,
                                        "capability": "wiring",
                                        "ok": wired[0],
                                        "message": wired[1],
                                    }
                                )
                finally:
                    # before the canary: a remote station's handle holds a lease, and the
                    # agent runs the canary under its own (it would find the station locked)
                    handle.close()
                if canary and st.canary:
                    out = run_canary(
                        st,
                        h.work / "lab-check" / st.qualified_id.replace("/", "__"),
                        inventory_root=st.source_dir,
                    )
                    res["canary"] = {
                        "ok": out.ok,
                        "message": out.message,
                        "duration_s": out.duration_s,
                    }
        except StationBusy as e:
            res["checks"].append(
                {"node": "-", "capability": "lock", "ok": False, "message": str(e)}
            )
        except _StationDone:
            pass
        if lacks := _lacking_drivers(h, st):
            res["checks"].append(
                {"node": "-", "capability": "drivers", "ok": False, "message": lacks}
            )
        ok = all(c["ok"] for c in res["checks"]) and (res["canary"] is None or res["canary"]["ok"])
        res["ok"] = ok
        all_ok &= ok
        results.append(res)
        if not json_out:
            typer.echo(f"{st.qualified_id}: {'ok' if ok else 'FAILED'}")
            for c in res["checks"]:
                typer.echo(
                    f"  [{'ok' if c['ok'] else '!!'}] {c['node']}.{c['capability']}: {c['message']}"
                )
            if res["canary"]:
                c = res["canary"]
                typer.echo(
                    f"  [{'ok' if c['ok'] else '!!'}] canary: {c['message']} ({c['duration_s']:.1f}s)"
                )
            elif canary and not st.canary:
                typer.echo("  [--] canary: none configured")
            for line in res["experimental"]:
                typer.echo(f"  [--] warning: {line}")
            for line in res["ignored_settings"]:
                typer.echo(f"  [--] warning: {line.split(': ', 1)[-1]}")
    from hillab.station.equipment import check as check_piece
    from hillab.station.equipment import of_inventory, one_point

    # the inventory's own checks of equipment on this host
    for spec in [] if station else [e for e in inv.equipment if e.check is not None]:
        ok, message = check_piece([], spec.id, [spec])
        all_ok &= ok is not False
        mark = {True: "ok", False: "!!", None: "--"}[ok]
        typer.echo(f"[{mark}] equipment {spec.id}: {message}", err=json_out)
    # shared equipment (decision 0039, D86): a warning, the lab works
    spof = [] if station else one_point(inv.stations, of_inventory(inv))
    for line in spof:
        typer.echo(f"[--] warning: {line}", err=json_out)
    if json_out:
        emit_json("lab.check", results, ok=all_ok)
    raise typer.Exit(0 if all_ok else 1)


@lab_app.command("requalify")
def lab_requalify(
    station: str,
    cycles: Annotated[
        int | None, typer.Option("--cycles", min=1, help="Canary cycles that must all pass.")
    ] = None,
    drained_for: Annotated[
        str | None,
        typer.Option(
            "--drained-for",
            help="End only the drain asked for with this reason. If somebody else drained the "
            "station too, it stays drained and no canary runs.",
        ),
    ] = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Return a quarantined (or suspect) station to ready after repeated canary cycles pass;
    or shared equipment (``pi/hub:1-1.2``) after its check and a canary per port behind it."""
    from hillab.records.index import Index
    from hillab.records.writer import ResultsTree
    from hillab.sched.client import DaemonClient
    from hillab.sched.health import HealthKeeper
    from hillab.sched.state import SchedState
    from hillab.sched.stations import StationBook
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    h, inv = _inventory(inventory, home)
    h.ensure()
    if ":" in station:  # shared equipment: its check, then a canary per port behind it
        if drained_for is not None:
            typer.echo("--drained-for is for stations, not shared equipment", err=True)
            raise typer.Exit(2)
        _equipment_op(h, station, "requalify", {}, json_out)
        return
    sid = inv.get(station).qualified_id
    client = DaemonClient(h)
    if client.alive():
        # 3 canary cycles; through an agent each is ~20 s (hub power cycle, upload, flash)
        res = client.post(
            f"/stations/{sid.replace('/', '~')}/requalify",
            {
                **({"cycles": cycles} if cycles else {}),
                **({"drained_for": drained_for} if drained_for is not None else {}),
            },
            timeout=CANARY_WAIT_S * max(1.0, (cycles or 3) / 3),
        )
    else:
        try:
            writer = WriterLock(h).acquire("lab requalify")
        except WriterBusy as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from e
        try:
            cfg = h.config()
            index = Index(h.index_location)
            state = SchedState(index)
            book = StationBook(
                inv,
                h.locks,
                ResultsTree(h.results),
                persist=state.save_station,
                record_event=state.station_event,
                initial=state.station_states(),
            )
            keeper = HealthKeeper(book, inv, h, cfg.health)
            if not book.acquire(
                sid,
                "requalify",
                allow_states={"ready", "suspect", "quarantined", "drained", "leased"},
                lease=False,
            ):
                typer.echo(f"{sid} is busy", err=True)
                raise typer.Exit(2)
            try:
                with _audited(h):  # a canary may quarantine it
                    r = keeper.requalify(sid, cycles, drained_for)
            finally:
                book.release(sid)
            res = {
                "ok": r.ok,
                "state": book.state(sid),
                "cycles": [{"ok": c.ok, "message": c.message} for c in r.cycles],
                **({"kept": r.kept} if r.kept else {}),
            }
            _audit(
                h,
                "station.requalified",
                sid,
                outcome="ok" if r.ok else "error",
                state=res["state"],
                cycles=len(r.cycles),
            )
        finally:
            writer.release()
    if json_out:
        emit_json("lab.requalify", res, ok=res["ok"])
    else:
        for i, c in enumerate(res.get("cycles", []), 1):
            typer.echo(f"  cycle {i}: {'ok' if c['ok'] else 'FAILED'}  {c['message']}")
        if res.get("kept"):
            typer.echo(f"{sid}: not requalified, still {res['state']}: {'; '.join(res['kept'])}")
            raise typer.Exit(0)
        typer.echo(
            f"{sid}: {'requalified, now ' if res['ok'] else 'not requalified, still '}{res.get('state')}"
        )
    raise typer.Exit(0 if res["ok"] else 1)


def _offline_book(h: Home, inv):
    """A station book over the index, for commands run while no daemon is up."""
    from hillab.records.index import Index
    from hillab.records.writer import ResultsTree
    from hillab.sched.state import SchedState
    from hillab.sched.stations import StationBook

    index = Index(h.index_location)
    state = SchedState(index)
    cfg = h.config()
    book = StationBook(
        inv,
        h.locks,
        ResultsTree(h.results),
        ewma_alpha=cfg.health.ewma_alpha,
        quarantine_threshold=cfg.health.quarantine_threshold,
        quarantine_min_jobs=cfg.health.quarantine_min_jobs,
        persist=state.save_station,
        record_event=state.station_event,
        initial=state.station_states(),
    )
    return index, book, cfg


def _audited(h: Home):
    """This process's events (a canary's quarantine) go to the home's audit log, as the
    daemon's would (no daemon runs)."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink as offline

    return audit.installed(offline(h))


def _audit(
    h: Home,
    kind: str,
    sid: str,
    *,
    subject: tuple[str, str] | None = None,
    outcome: str = "ok",
    **details: Any,
) -> None:
    """An audit event from this process (no daemon runs). A required one that can't be
    written stops the command before its change."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink as offline
    from hillab.principal import local

    with audit.installed(offline(h)):
        try:
            audit.emit(
                kind,
                actor=local(),
                subject=audit.Subject(*(subject or ("station", sid))),
                lab=sid.split("/", 1)[0] if "/" in sid else None,
                outcome=outcome,  # type: ignore[arg-type]
                **details,
            )
        except audit.AuditUnavailable as e:
            typer.echo(f"not done: {e}", err=True)
            raise typer.Exit(1) from e


def _writer(h: Home, who: str):
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    try:
        return WriterLock(h).acquire(who)
    except WriterBusy as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e


@lab_app.command("drain")
def lab_drain(
    station: str,
    reason: Annotated[str, typer.Option("--reason", "-r", help="Why; kept in its history.")] = "",
    inventory: InvOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Take a station out of scheduling (a busy one finishes its job first), or shared
    equipment and every station behind it."""
    import getpass

    from hillab.sched.client import DaemonClient

    h, inv = _inventory(inventory, home)
    h.ensure()
    by = getpass.getuser()
    if ":" in station:  # shared equipment: holds every station behind it
        _equipment_op(h, station, "drain", {"reason": reason, "by": by}, json_out)
        return
    sid = inv.get(station).qualified_id
    client = DaemonClient(h)
    if client.alive():
        res = client.post(f"/stations/{sid.replace('/', '~')}/drain", {"reason": reason, "by": by})
    else:
        writer = _writer(h, "lab drain")
        try:
            _, book, _ = _offline_book(h, inv)
            # required, before the change (decision 0016)
            _audit(h, "station.drained", sid, reason=reason, by=by)
            state = book.drain(sid, f"drained by {by}" + (f": {reason}" if reason else ""))
            res = {"station": sid, "state": state, "pending": False}
        finally:
            writer.release()
    if json_out:
        emit_json("lab.drain", res)
        return
    if res.get("pending"):
        typer.echo(f"{sid}: busy; drains when its current job or lease ends")
    else:
        typer.echo(f"{sid}: {res['state']}")


@lab_app.command("undrain")
def lab_undrain(
    station: str, inventory: InvOpt = None, home: HomeOpt = None, json_out: JsonOpt = False
) -> None:
    """Return a drained station (or piece of shared equipment) to scheduling."""
    import getpass

    from hillab.sched.client import DaemonClient, DaemonError

    h, inv = _inventory(inventory, home)
    h.ensure()
    by = getpass.getuser()
    if ":" in station:
        _equipment_op(h, station, "undrain", {"by": by}, json_out)
        return
    sid = inv.get(station).qualified_id
    client = DaemonClient(h)
    try:
        if client.alive():
            res = client.post(
                f"/stations/{sid.replace('/', '~')}/undrain", {"by": by}, timeout=CANARY_WAIT_S
            )
        else:
            writer = _writer(h, "lab undrain")
            try:
                _, book, _ = _offline_book(h, inv)
                if book.state(sid) != "drained":
                    raise DaemonError(f"{sid} is {book.state(sid)}, not drained")
                _audit(h, "station.returned", sid, by=by)  # required, before the change
                res = {"station": sid, "state": book.undrain(sid, f"returned by {by}")}
            finally:
                writer.release()
    except DaemonError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    if json_out:
        emit_json("lab.undrain", res)
        return
    typer.echo(f"{sid}: {res['state']}")


@lab_app.command("forget")
def lab_forget(
    station: Annotated[str, typer.Argument(help="Its full id, as `hillab status` showed it.")],
    inventory: InvOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Forget a station that's no longer in the inventory, so the station list and the report
    stop showing it. Its events and results stay."""
    import getpass

    from hillab.sched.client import DaemonClient, DaemonError

    h, inv = _inventory(inventory, home)
    h.ensure()
    sid = station.replace("~", "/")
    by = getpass.getuser()
    client = DaemonClient(h)
    try:
        if client.alive():
            res = client.post(f"/stations/{sid.replace('/', '~')}/forget", {"by": by})
        else:
            try:
                live = inv.get(sid).qualified_id
            except KeyError:
                live = None
            if live is not None:
                raise DaemonError(
                    f"{live} is in the inventory; take it out of its station file first"
                )
            writer = _writer(h, "lab forget")
            try:
                from hillab.cli.common import read_index
                from hillab.sched.state import SchedState

                state = SchedState(read_index(h))
                if sid not in state.station_states():
                    raise DaemonError(f"no station {sid}")
                _audit(h, "station.forgotten", sid, by=by)  # required, before the change
                state.forget_station(sid)
                res = {"station": sid, "forgotten": True}
            finally:
                writer.release()
    except DaemonError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    if json_out:
        emit_json("lab.forget", res)
        return
    typer.echo(f"{sid}: forgotten")


LEASE_BANNER = """\
Station {sid} is yours until {until} (lease {lid}).
  station      the station handle; station.dut, station.node("role")
  dut          the dut node: dut.power.cycle(), dut.console.expect("..."), dut.reset()
  flash(path)  flash a .hex/.bin/.elf on the dut (guardrails apply)
Exit (Ctrl-D) to give it back{after}."""

HOLD_BANNER = """\
Station {sid} is yours until {until} (lease {lid}).
From another terminal: hillab lab console|power|flash|reset {short}
Ctrl-C to give it back{after}."""

UrlOpt = Annotated[
    str | None,
    typer.Option(
        "--url",
        envvar="HILLAB_URL",
        help="A coordinator's API, to lease one of its stations from this machine "
        "(HILLAB_TOKEN or `hillab login`). Default: this machine's daemon.",
    ),
]


def _coordinator(url: str):
    """A client for the coordinator at ``url``, with this machine's credential for it."""
    from hillab.sched.client import DaemonClient, check_transport, credential_for

    credential = credential_for(url)
    if not credential:
        typer.echo(
            f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`",
            err=True,
        )
        raise typer.Exit(2)
    warning = check_transport(url, credential)
    if warning:
        typer.echo(warning, err=True)
    return DaemonClient(None, url=url, token=credential)


class LeaseSession:
    """A lease this command holds (``_leased``): its id, station, how to open the station, and
    whether it was lost (out of time, idle or revoked)."""

    def __init__(self, lid: str, sid: str, opener: Any, after: str, lost: Any) -> None:
        self.lid, self.sid, self.open, self.after, self.lost = lid, sid, opener, after, lost
        self.state = "?"


@contextlib.contextmanager
def _leased(
    selector: str,
    seconds: float,
    *,
    url: str | None,
    inventory: Path | None,
    home: Path | None,
    record: bool,
    shell: bool = False,
):
    """Lease a station for the ``with`` block: through a coordinator (``url``), this machine's
    daemon, or with no daemon the inventory itself. ``record``: note it in the held leases
    (decision 0022), for ``lab console|power|flash|reset`` from other terminals; ``shell``:
    this terminal opens the station itself (a Python shell), not only holds it."""
    import getpass
    import threading
    import time

    from hillab.remote import held
    from hillab.sched.client import DaemonClient, DaemonError
    from hillab.sched.operator import OperatorError, give_back, take

    by = getpass.getuser()
    stop = threading.Event()
    lost = threading.Event()
    if url is not None:
        h = Home.resolve(home)
        client = _coordinator(url)
        coordinator = url.rstrip("/")
        inv = None
    else:
        h, inv = _inventory(inventory, home)
        h.ensure()
        client = DaemonClient(h)
        coordinator = f"unix:{h.socket}"
    rec: dict[str, Any] | None = None

    if url is not None or client.alive():
        body: dict[str, Any] = {
            "selector": selector,
            "seconds": seconds,
            "via_proxy": url is not None,
        }
        if url is None:
            body["by"] = by
        try:
            res = client.post("/leases", body, timeout=CANARY_WAIT_S)  # may run a canary first
        except DaemonError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
        except OSError as e:
            typer.echo(f"can't reach {url}: {e}", err=True)
            raise typer.Exit(2) from e
        lid, sid = res["lease_id"], res["station"]
        rec = {
            "lease_id": lid,
            "station": sid,
            "coordinator": coordinator,
            "token": res.get("token", ""),
            "proxy": res.get("proxy", ""),
            "agent": res.get("agent", True),
            "shell": shell,
            "station_config": res.get("station_config", {}),
            "consoles": res.get("consoles", {}),
            "until": time.time() + seconds,
        }
        if record:
            held.record(rec)

        def beat() -> None:
            while not stop.wait(15):
                try:
                    client.post(f"/leases/{lid}/heartbeat", {})
                except DaemonError:
                    lost.set()
                    typer.echo(f"\nlease {lid} ended (out of time, idle or revoked)", err=True)
                    return
                except OSError:
                    continue  # the coordinator's out of reach: its sweeper decides

        def end() -> str:
            try:
                # teardown, and the canary reflash for stations that have one
                return client.post(f"/leases/{lid}/end", {}, timeout=CANARY_WAIT_S).get(
                    "state", "?"
                )
            except (DaemonError, OSError) as e:
                return f"? ({e})"

        writer = None
    else:
        assert inv is not None
        if record and not shell:
            typer.echo(
                "--hold needs a daemon (or --url): with none, other terminals can't share the "
                "lease. Start the daemon, or use the shell.",
                err=True,
            )
            raise typer.Exit(2)
        writer = _writer(h, "lab lease")
        try:
            _, book, cfg = _offline_book(h, inv)
            with _audited(h):  # an idle canary may quarantine it
                taken = take(book, inv, selector, f"lease:{by}")
        except OperatorError as e:
            writer.release()
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
        lid, sid = "local", taken.sid
        deadline = time.monotonic() + seconds
        _audit(h, "lease.granted", sid, subject=("lease", lid), station=sid, seconds=seconds)

        def beat() -> None:
            while not stop.wait(1):
                if time.monotonic() > deadline:
                    lost.set()
                    typer.echo(
                        "\nlease time is up; exit the shell to give the station back", err=True
                    )
                    return

        def end() -> str:
            from hillab.sched.health import HealthKeeper

            keeper = HealthKeeper(book, inv, h, cfg.health)
            with _audited(h):  # the reflash's canary may quarantine it
                state = give_back(
                    book,
                    keeper,
                    taken.station,
                    reflash=cfg.health.reflash_after_job,
                    why="ended by the holder",
                )
            _audit(h, "lease.released", sid, subject=("lease", lid), station=sid, state=state)
            return state

    def opener(open_consoles: bool = True):
        attachments = h.work / "leases" / lid
        attachments.mkdir(parents=True, exist_ok=True)
        if url is not None:
            from hillab.remote.client import open_remote_station

            assert rec is not None
            return open_remote_station(
                held.station(rec), attachments=attachments, holder=by, open_consoles=open_consoles
            )
        from hillab.station.handle import open_station

        assert inv is not None
        return open_station(inv.get(sid), attachments=attachments)

    after = (
        ": its canary runs if you flashed it"
        if url is not None
        else "; it's reflashed with its canary before the next job"
    )
    session = LeaseSession(lid, sid, opener, after, lost)
    threading.Thread(target=beat, daemon=True).start()
    try:
        yield session
    finally:
        stop.set()
        if record:
            held.forget(lid)
        session.state = end()
        if writer is not None:
            writer.release()


@lab_app.command("lease")
def lab_lease(
    selector: Annotated[str, typer.Argument(help="Station id, or labels: board=nrf52840dk")],
    duration: Annotated[str, typer.Option("--for", help="How long, e.g. 30m, 2h.")] = "30m",
    command: Annotated[
        str | None, typer.Option("--command", "-c", help="Run this Python instead of a shell.")
    ] = None,
    hold: Annotated[
        bool,
        typer.Option(
            "--hold",
            help="Hold the lease with no shell, for `hillab lab console|power|flash|reset` "
            "from other terminals.",
        ),
    ] = False,
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Lease a station and drop into a Python shell with its handle, or hold it.

    With --url the station is a coordinator's, driven from this machine through its station
    proxy: its canary runs at the end only if the lease flashed it, and the lease ends after
    the coordinator's leases.idle (30 minutes) unused.
    """

    from hillab.util.timefmt import parse_duration

    seconds = parse_duration(duration)
    failed = False
    with _leased(
        selector, seconds, url=url, inventory=inventory, home=home, record=True, shell=not hold
    ) as s:
        try:
            if hold:
                _hold(s.lid, s.sid, seconds, s.after, s.lost)
            else:
                _lease_shell(s.open, s.lid, s.sid, seconds, command, s.after)
        except Exception as e:  # -c code, or the station wouldn't open: still give it back
            typer.echo(f"error: {type(e).__name__}: {e}", err=True)
            failed = True
    typer.echo(f"{s.sid}: lease ended, now {s.state}")
    if failed or (s.lost.is_set() and command is not None):
        raise typer.Exit(1)


def _hold(lid: str, sid: str, seconds: float, after: str, lost) -> None:
    """Hold the lease until Ctrl-C, a SIGTERM, or its end."""
    import signal
    from datetime import datetime, timedelta

    def interrupt(*_: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    until = (datetime.now() + timedelta(seconds=seconds)).strftime("%H:%M")
    typer.echo(
        HOLD_BANNER.format(sid=sid, until=until, lid=lid, short=sid.split("/", 1)[-1], after=after)
    )
    try:
        while not lost.wait(1):
            pass
    except KeyboardInterrupt:
        typer.echo("")
    finally:
        signal.signal(signal.SIGTERM, previous)


def _lease_shell(opener, lid: str, sid: str, seconds: float, command, after: str) -> None:
    import code
    from datetime import datetime, timedelta

    from hillab.station.drivers.base import FlashImage

    handle = opener()
    try:
        try:
            dut = handle.dut
        except KeyError:
            dut = None

        def flash(path: str) -> None:
            if dut is None:
                raise RuntimeError("this station has no dut node; use station.node(role)")
            dut.flash(FlashImage.from_file(Path(path).expanduser()))

        ns = {"station": handle, "dut": dut, "flash": flash, "FlashImage": FlashImage}
        if command is not None:
            exec(compile(command, "<lab lease -c>", "exec"), ns)
            return
        until = (datetime.now() + timedelta(seconds=seconds)).strftime("%H:%M")
        code.interact(
            banner=LEASE_BANNER.format(sid=sid, until=until, lid=lid, after=after),
            local=ns,
            exitmsg="",
        )
    finally:
        handle.close()

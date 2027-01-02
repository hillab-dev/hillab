"""``hillab lab power|flash|reset|console``: drive a leased station from any terminal
(decision 0022, section 2).

Each uses the lease ``hillab lab lease`` holds for the station, if there is one (on this
machine; on ``--url``'s coordinator, if given). Without one, ``power``, ``reset`` and
``console`` take a short lease of their own for the command's length; ``flash`` refuses, since
a short lease's canary would put the old firmware straight back.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt
from hillab.cli.lab import InvOpt, UrlOpt, _leased, lab_app

RoleOpt = Annotated[str, typer.Option("--role", help="The device's role on the station.")]
StationArg = Annotated[str, typer.Argument(help="Station id (lab/name or name)")]
SHORT_S = 600.0  # a command's own lease: at most this long
ESCAPE = b"\x1d"  # Ctrl-]


@contextlib.contextmanager
def _station(
    station: str,
    *,
    url: str | None,
    inventory: Path | None,
    home: Path | None,
    open_consoles: bool,
    short: bool,
) -> Iterator[Any]:
    """The station's handle: through its held lease, or (``short``) a lease of its own."""
    import getpass

    from hillab.remote import held

    rec = held.find(station, url.rstrip("/") if url else None)
    if rec is not None:
        handle = _open_held(rec, inventory, home, getpass.getuser(), open_consoles)
        try:
            yield handle
        finally:
            handle.close()
        return
    if not short:
        typer.echo(
            f"no lease held on {station}: hold one first (`hillab lab lease {station} "
            "--hold`), so the canary doesn't undo the flash when a short lease ends",
            err=True,
        )
        raise typer.Exit(1)
    with _leased(station, SHORT_S, url=url, inventory=inventory, home=home, record=False) as s:
        handle = s.open(open_consoles)
        try:
            yield handle
        finally:
            handle.close()
    typer.echo(f"{s.sid}: lease ended, now {s.state}", err=True)


def _open_held(rec: dict[str, Any], inventory: Path | None, home: Path | None, by: str, consoles):
    from hillab.remote import held
    from hillab.remote.client import open_remote_station
    from hillab.station.handle import open_station

    if rec.get("shell") and str(rec.get("coordinator", "")).startswith("unix:"):
        # a local shell lease opened the station itself (its serial port, its own agent lease)
        typer.echo(
            f"{rec['station']} is open in the shell of `hillab lab lease`: use it there, "
            "or hold the lease with --hold to drive it from other terminals",
            err=True,
        )
        raise typer.Exit(1)
    if not rec.get("agent", True):
        # a station this machine's daemon serves itself: open it here, as its holder would
        if not str(rec.get("coordinator", "")).startswith("unix:"):
            typer.echo(f"{rec['station']} isn't reachable from this machine", err=True)
            raise typer.Exit(1)
        from hillab.cli.lab import _inventory

        _, inv = _inventory(inventory, home)
        return open_station(inv.get(rec["station"]))
    return open_remote_station(held.station(rec), holder=by, open_consoles=consoles)


def _node(handle: Any, role: str) -> Any:
    try:
        return handle.node(role)
    except KeyError:
        typer.echo(f"{handle.id} has no device with role {role!r}", err=True)
        raise typer.Exit(1) from None


def _fail(e: Exception) -> typer.Exit:
    typer.echo(f"error: {e}", err=True)
    return typer.Exit(1)


@lab_app.command("power")
def lab_power(
    station: StationArg,
    action: Annotated[str, typer.Argument(help="on, off or cycle")],
    role: RoleOpt = "dut",
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Switch a leased station's device on, off, or off and on."""
    from hillab.station.drivers.base import DriverError

    if action not in ("on", "off", "cycle"):
        typer.echo("power: on, off or cycle", err=True)
        raise typer.Exit(2)
    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=True
    ) as h:
        try:
            getattr(_node(h, role).power, action)()
        except DriverError as e:
            raise _fail(e) from e
    typer.echo(f"{station} {role}: power {action}")


@lab_app.command("reset")
def lab_reset(
    station: StationArg,
    role: RoleOpt = "dut",
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Reset a leased station's device."""
    from hillab.station.drivers.base import DriverError

    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=True
    ) as h:
        try:
            _node(h, role).reset()
        except DriverError as e:
            raise _fail(e) from e
    typer.echo(f"{station} {role}: reset")


@lab_app.command("flash")
def lab_flash(
    station: StationArg,
    image: Annotated[Path, typer.Argument(help="The image: .hex, .bin, .elf, .wic, ...")],
    role: RoleOpt = "dut",
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Flash an image on a station you hold a lease on (`hillab lab lease --hold`)."""
    from hillab.station.drivers.base import DriverError, FlashImage

    path = image.expanduser()
    if not path.is_file():
        typer.echo(f"no such file: {path}", err=True)
        raise typer.Exit(2)
    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=False
    ) as h:
        try:
            _node(h, role).flash(FlashImage.from_file(path))
        except DriverError as e:
            raise _fail(e) from e
    typer.echo(f"{station} {role}: flashed {path.name}")


@lab_app.command("console")
def lab_console(
    station: StationArg,
    role: RoleOpt = "dut",
    name: Annotated[
        str | None,
        typer.Option("--name", help="Which of the device's `consoles` (default: its default)."),
    ] = None,
    log: Annotated[
        Path | None, typer.Option("--log", help="Keep a copy of the output in this file.")
    ] = None,
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """A leased station's console, interactive: what you type goes to the board; Ctrl-] leaves.

    It says first, on stderr, what it opened: the driver and its port, or its probe. Without a
    terminal, what comes on stdin is sent, and the command leaves a second after it ends."""
    from hillab.station.drivers.base import DriverError, described

    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=True
    ) as h:
        node = _node(h, role)
        if not node.has_console:
            typer.echo(f"{h.id} {role} has no console", err=True)
            raise typer.Exit(1)
        try:
            console = node.console if name is None else node.consoles[name]
        except DriverError as e:
            raise _fail(e) from e
        shown = role if name is None else f"{role} {name}"
        names = list(node.consoles) if name is None else []
        typer.echo(f"[{shown}: {described(console)}]", err=True)
        if len(names) > 1:
            typer.echo(f"[its consoles: {', '.join(names)}; --name picks one]", err=True)
        copy = log.expanduser().open("a", encoding="utf-8") if log else None
        try:
            _attach(console, copy)
        finally:
            if copy is not None:
                copy.close()


@lab_app.command("identify")
def lab_identify(
    station: StationArg,
    role: RoleOpt = "dut",
    seconds: Annotated[
        float, typer.Option("--seconds", help="How long to listen after the reset (1 to 60).")
    ] = 5.0,
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Which port is the board's console: open each one, reset the board, show what they print.

    It suggests the inventory's `console` line. It flashes nothing, sends nothing to the board's
    ports and doesn't change the inventory."""
    from hillab.station.drivers.base import DriverError
    from hillab.station.identify import identify, other_devices, suggestion

    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=True
    ) as h:
        node = _node(h, role)
        st = h.station
        device = next(d for d in st.devices if d.role == role)
        try:
            if hasattr(node, "identify"):  # an agent's station: its ports are there
                result = node.identify(seconds)
            else:
                from hillab.cli.lab import _inventory

                _, inv = _inventory(inventory, home)
                others = other_devices(st, role, inv.stations)
                result = identify(node, device, others, seconds)
        except DriverError as e:
            raise _fail(e) from e
    found = result["ports"]
    if not found:
        typer.echo(f"{station} {role}: no serial port found for it", err=True)
        raise typer.Exit(1)
    if not result["known"]:
        typer.echo(
            "its inventory entry names no connected USB device (`serial`), so these are the ports "
            "no station has:",
            err=True,
        )
    for p in found:
        now = f" (now `{p['name']}`)" if p["name"] else ""
        typer.echo(f"{p['about']}{now}")
        if p["readable"]:
            for line in p["lines"]:
                typer.echo(f"    {line}")
        elif p["error"]:
            typer.echo(f"    error: {p['error']}")
        elif p["chars"]:
            typer.echo(f"    {p['chars']} characters that aren't text: another baud rate?")
        else:
            typer.echo("    printed nothing")
    if result["not_reset"]:
        typer.echo(f"the board could not be reset: {result['not_reset']}", err=True)
    canary = st.canary.expect if st.canary else None
    line = suggestion(result, canary)
    if line is None:
        typer.echo(
            "no port printed text: does its firmware print anything after a reset?", err=True
        )
        raise typer.Exit(1)
    typer.echo("\nfor the inventory:\n" + "\n".join(f"  {row}" for row in line.splitlines()))


def _attach(console: Any, copy: Any) -> None:
    import os
    import threading
    import time

    gone = threading.Event()
    out = sys.stdout

    def tap(kind: str, payload: Any) -> None:
        if kind == "data":
            out.write(payload)
            out.flush()
            if copy is not None:
                copy.write(payload)
                copy.flush()
        elif kind == "gone":
            out.write(f"\r\n[console gone: {payload}]\r\n")
            out.flush()
            gone.set()

    def note(text: str, standing: bool) -> None:
        from hillab.report.evidence import clean

        # \r: the terminal is raw while someone types
        sys.stderr.write(f"\r\n[{clean(text)}]\r\n")
        sys.stderr.flush()

    if standing := console.watch_notes(note):
        note(standing, True)
    console.subscribe(tap)
    try:
        if not sys.stdin.isatty():
            for line in sys.stdin:
                console.send(line)
            time.sleep(1.0)  # what the last line made the board say
            return
        if sys.platform == "win32":
            typer.echo("[console: Ctrl-] to leave]", err=True)
            _keys_windows(console, gone)
            out.write("\r\n")
            return
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        typer.echo("[console: Ctrl-] to leave]", err=True)
        tty.setraw(fd)
        try:
            while not gone.is_set():
                ready, _, _ = select.select([fd], [], [], 0.25)
                if not ready:
                    continue
                data = os.read(fd, 1024)
                if not data or ESCAPE in data:
                    before = data.split(ESCAPE, 1)[0]
                    if before:
                        console.send(before)
                    return
                console.send(data)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            out.write("\r\n")
    finally:
        console.unsubscribe(tap)
        console.unwatch_notes(note)


def _keys_windows(console: Any, gone: Any) -> None:
    """The console's keyboard on Windows (no termios): each key as the board expects it, until
    Ctrl-] or the console goes. The terminal is told to interpret the board's ANSI sequences, and
    to leave Ctrl-C to us: it's for the board."""
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32")
    k.GetStdHandle.restype = wintypes.HANDLE
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    before: list[tuple[Any, int]] = []
    try:
        for std, on, off in (
            (-11, 0x0004, 0),  # output: ENABLE_VIRTUAL_TERMINAL_PROCESSING
            # input: ENABLE_VIRTUAL_TERMINAL_INPUT, an arrow key as its ANSI sequence; not
            # ENABLE_PROCESSED_INPUT, Ctrl-C as an interrupt
            (-10, 0x0200, 0x0001),
        ):
            handle, mode = k.GetStdHandle(std), wintypes.DWORD()
            if k.GetConsoleMode(handle, ctypes.byref(mode)):
                before.append((handle, mode.value))
                k.SetConsoleMode(handle, (mode.value | on) & ~off)
        _send_windows_keys(console, gone)
    finally:
        for handle, value in before:
            k.SetConsoleMode(handle, value)


def _send_windows_keys(console: Any, gone: Any) -> None:
    import msvcrt
    import time

    keys: Any = msvcrt  # its functions exist on Windows only
    while not gone.is_set():
        if not keys.kbhit():
            time.sleep(0.02)
            continue
        key = keys.getwch().encode("utf-8", "replace")
        if key == ESCAPE:
            return
        console.send(key)


@lab_app.command("forward")
def lab_forward(
    station: StationArg,
    ports: Annotated[str, typer.Argument(help="LOCAL:DEVICE, e.g. 2222:22")],
    role: RoleOpt = "dut",
    url: UrlOpt = None,
    inventory: InvOpt = None,
    home: HomeOpt = None,
) -> None:
    """Forward a local port to a port on a leased station's device (one its inventory entry's
    `forward` allows), until Ctrl-C: `hillab lab forward frdm 2222:22`, then
    `ssh -p 2222 root@127.0.0.1`. Hold a lease first; its canary runs when it ends."""
    import asyncio

    try:
        local_s, remote_s = ports.split(":")
        local, remote = int(local_s), int(remote_s)
    except ValueError:
        typer.echo("forward: LOCAL:DEVICE ports, e.g. 2222:22", err=True)
        raise typer.Exit(2) from None
    with _station(
        station, url=url, inventory=inventory, home=home, open_consoles=False, short=False
    ) as h:
        lease = getattr(h, "lease", None)
        if lease is None:
            typer.echo(f"{h.id} isn't served by an agent: nothing to forward to", err=True)
            raise typer.Exit(1)
        _node(h, role)

        async def run() -> None:
            server = await serve_forward(lease.client, lease.id, role, remote, local)
            typer.echo(
                f"forwarding 127.0.0.1:{local} to {h.id} {role} port {remote}; Ctrl-C to stop",
                err=True,
            )
            async with server:
                await server.serve_forever()

        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            pass
        except OSError as e:
            typer.echo(f"can't listen on 127.0.0.1:{local}: {e}", err=True)
            raise typer.Exit(1) from e


async def serve_forward(client: Any, lease_id: str, role: str, port: int, local: int) -> Any:
    """Listen on 127.0.0.1:``local``; carry each connection to ``role``'s ``port`` through
    the lease's stream (``/leases/{lease}/streams/tcp/{role}/{port}``)."""
    import asyncio

    async def bridge(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            ws = await _connect(client, f"/leases/{lease_id}/streams/tcp/{role}/{port}")
        except Exception as e:
            reason = getattr(getattr(e, "rcvd", None), "reason", "") or str(e)
            typer.echo(f"forward refused: {reason}", err=True)
            writer.close()
            return

        async def up() -> None:
            while data := await reader.read(64 * 1024):
                await ws.send(data)

        async def down() -> None:
            async for msg in ws:
                writer.write(msg if isinstance(msg, bytes) else msg.encode())
                await writer.drain()

        tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                await ws.close()
            with contextlib.suppress(Exception):
                writer.close()

    return await asyncio.start_server(bridge, "127.0.0.1", local)


async def _connect(client: Any, path: str) -> Any:
    from websockets.asyncio.client import connect, unix_connect

    headers = {"Authorization": f"Bearer {client.ref.resolved_key()}"}
    if client.unix is not None:  # this machine's daemon
        sock, prefix = client.unix
        return await unix_connect(
            sock, "ws://localhost" + prefix + path, additional_headers=headers, max_size=None
        )
    return await connect(
        client.base.replace("http", "ws", 1) + path, additional_headers=headers, max_size=None
    )

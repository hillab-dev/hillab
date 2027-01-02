"""``hillab init``: scaffold ``hillab.yaml`` and a sample hardware test for a Zephyr or an
ESP-IDF app."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

import typer

from hillab.build.provenance import find_zephyr_sdk
from hillab.cli import app
from hillab.station.detect import (
    DetectedPort,
    Detection,
    board_family,
    esp_chip,
    find,
    on_nordic_board,
    udev_rule,
)
from hillab.util import hostos

PLAN = """\
schema_version: "1"
name: {name}

defaults:
  toolchain: "{toolchain}"
  timeout: 10m

builds:
  - id: app
    source: {source}
    targets: [{board}, qemu_cortex_m3]

tests:
  - id: smoke
    build: app
    runner: hillab
    entry: tests/hil/smoke.py:test
    variants:
      emu: {{ provider: qemu, target: qemu_cortex_m3 }}
      hw:
        provider: lab
        requires: {{ board: {board_name} }}

gates:
  - id: must-pass
    tests: [smoke]
    rule: passed

events:
  push:
    branches: [main]
  manual: {{}}
"""

# ``--emulated``: the same plan with nothing in it that needs a board
PLAN_EMULATED = """\
schema_version: "1"
name: {name}

defaults:
  toolchain: "{toolchain}"
  timeout: 10m

builds:
  - id: app
    source: {source}
    targets: [qemu_cortex_m3]       # add your board's target when you have one

tests:
  - id: smoke
    build: app
    runner: hillab
    entry: tests/hil/smoke.py:test
    variants:
      emu: {{ provider: qemu, target: qemu_cortex_m3 }}
      # hw: {{ provider: lab, requires: {{ board: nrf52840dk }} }}    # the same test on a board

gates:
  - id: must-pass
    tests: [smoke]
    rule: passed

events:
  push:
    branches: [main]
  manual: {{}}
"""

SMOKE = '''\
"""Smoke test: the app boots on the board (or in QEMU) and prints its banner."""

from hillab import Measurement, measures, phase, test, units


@phase(kind="setup")
def flash_and_boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect(r"\\*\\*\\* Booting Zephyr", timeout="10s")


@phase
@measures(Measurement("boot_to_ready").with_unit(units.SECOND).in_range(maximum="5s"))
def ready(t):
    t0 = t.clock()
    t.dut.console.expect(r"ready|Hello World", timeout="10s")
    t.measure("boot_to_ready", t.clock() - t0)


@phase(kind="teardown")
def power_off(t):
    t.dut.power.off()


test = test("smoke", phases=[flash_and_boot, ready, power_off])
'''

PLAN_IDF = """\
schema_version: "1"
name: {name}

defaults:
  toolchain: "{toolchain}"
  timeout: 10m

builds:
  - id: app
    system: esp-idf
    source: {source}
    targets: [{chip}]
{unit_build}
tests:
  - id: smoke
    build: app
    runner: hillab
    entry: tests/hil/smoke.py:test
    variants:
{variants}
{unit_test}
gates:
  - id: must-pass
    tests: [{gate_tests}]
    rule: passed

events:
  push:
    branches: [main]
  manual: {{}}
"""

PLAN_IDF_UNIT_BUILD = """
  - id: unit
    system: esp-idf
    source: {test_source}
    targets: [{chip}]
"""

PLAN_IDF_UNIT_TEST = """
  - id: unit
    build: unit
    runner: hillab
    entry: tests/hil/unit.py:test
    variants:
{variants}
"""

IDF_HW = "      hw: {{ provider: lab }}       # any station whose chip is {chip}"
IDF_EMULATED = """\
      emu: {{ provider: qemu }}
      # hw: {{ provider: lab }}     # the same test on a board: any station whose chip is {chip}"""

SMOKE_IDF = '''\
"""Smoke test: the app boots on the board (or in QEMU) and reaches app_main."""

from hillab import Measurement, measures, phase, test, units


@phase(kind="setup")
def flash_and_boot(t):
    t.dut.flash(t.artifact)  # every image in flasher_args.json; esptool resets the chip after
    t.dut.console.expect(r"ESP-ROM:|ets ", timeout="10s")


@phase
@measures(Measurement("boot_to_ready").with_unit(units.SECOND).in_range(maximum="5s"))
def ready(t):
    t0 = t.clock()
    t.dut.console.expect(r"main_task: Calling app_main\\(\\)", timeout="10s")
    t.measure("boot_to_ready", t.clock() - t0)


test = test("smoke", phases=[flash_and_boot, ready])
'''

UNIT_IDF = '''\
"""The Unity tests in the test app ({test_source}/), run on the board (or in QEMU)."""

from hillab import phase, test
from hillab.testkit import unity


@phase(kind="setup")
def flash(t):
    t.dut.flash(t.artifact)


@phase
def unit_tests(t):
    unity.run(t, "*", timeout="60s")  # or a tag: "[mytag]"


test = test("unit", phases=[flash, unit_tests])
'''

STATIONS_HEAD = """\
# Lab inventory: owned by whoever runs the hardware. Projects never reference it.
# {how}
lab: my-bench

stations:
"""

STATION = """\
  - id: {sid}
    labels: {{ board: {board_name} }}
    devices:
      - role: dut
        target: {board}
{device}        power: {power}
"""

DEVICE = {
    "nrf": """\
        serial: "{serial}"            # J-Link serial number (nrfutil device list)
        flash: {{ driver: west, runner: nrfutil }}
        console: {{ driver: serial, port: {port}, baud: 115200 }}{more}
""",
    # ESP32 DevKitC: flashing and the console share one UART; DTR/RTS drive the chip's reset
    # and boot pins, so the console opens with both released.
    "esp32": """\
        flash: {{ driver: esptool, port: {port}, chip: {chip} }}
        console: {{ driver: serial, port: {port}, baud: 115200, dtr: false, rts: false }}{more}
""",
    "other": """\
        serial: "{serial}"            # probe serial number
        flash: {{ driver: west }}       # west's default runner for this board
        console: {{ driver: serial, port: {port}, baud: 115200 }}{more}
""",
}


def is_idf_project(d: Path) -> bool:
    """An ESP-IDF project's CMakeLists.txt includes ESP-IDF's ``project.cmake``."""
    try:
        text = (d / "CMakeLists.txt").read_text(errors="replace", encoding="utf-8")
    except OSError:
        return False
    return "tools/cmake/project.cmake" in text


def idf_chip(d: Path) -> str | None:
    """``CONFIG_IDF_TARGET`` from the project's ``sdkconfig.defaults``, if it sets one."""
    try:
        text = (d / "sdkconfig.defaults").read_text(errors="replace", encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^CONFIG_IDF_TARGET="?([a-z0-9]+)"?', text, re.MULTILINE)
    return m.group(1) if m else None


NO_POWER = "{ driver: none }"
if not hostos.WINDOWS:  # where uhubctl can't switch a hub
    NO_POWER += '     # or { driver: uhubctl, hub: "1-1", port: 2 }'


def _sysfs() -> bool:
    return Path("/sys/class/tty").is_dir()


def choose_boards(
    board: str, det: Detection, serials: list[str] | None = None
) -> tuple[list[DetectedPort], list[str]]:
    """The detected boards that are ``board``, as far as USB can say, and messages about the
    rest. ``serials``: the ones the user picked, whatever they look like."""
    name = board.split("/")[0]

    def plain(serial: str | None) -> str:
        return (serial or "").lstrip("0").lower()

    if serials:
        wanted = [plain(s) for s in serials]
        missing = [s for s in serials if plain(s) not in {plain(p.serial) for p in det.ports}]
        if missing:
            have = ", ".join(p.serial for p in det.ports if p.serial) or "none"
            raise typer.BadParameter(
                f"no USB device with serial number {', '.join(missing)} (found: {have})",
                param_hint="--serial",
            )
        return [p for p in det.ports if plain(p.serial) in wanted], []
    family = board_family(board)
    found = [p for p in det.ports if p.family == family]
    if family != "nrf":
        return found, []

    def what(p: DetectedPort) -> str:
        return f"{p.serial} ({p.probe or p.product or 'J-Link'})"

    msgs = []
    for p in found:
        if on_nordic_board(p) is False:
            msgs.append(
                f"note: left out {what(p)}: it's on another maker's board. If it is wired to a "
                f"{name}, add `--serial {p.serial}`"
            )
    left = [p for p in found if on_nordic_board(p) is not False]
    unsure = [p for p in left if on_nordic_board(p) is None]
    if len(left) > 1 and unsure:
        msgs.append(
            f"can't tell which of these is a {name}: {', '.join(what(p) for p in unsure)}. Run "
            "`hillab init --force --serial <serial number>` with the right one (repeat --serial "
            "for more)"
        )
        left = [p for p in left if p not in unsure]
    return left, msgs


# Boards whose console isn't on the J-Link's first serial port, and which one it is
CONSOLE_PORT = {"nrf54l15dk": 1}


def console_port(p: DetectedPort, board_name: str) -> tuple[str, list[str]]:
    """(the console's port, the board's other ports)."""
    ports = [p.by_id, *p.others]
    i = CONSOLE_PORT.get(board_name, 0)
    if i >= len(ports):
        i = 0
    return ports[i], ports[:i] + ports[i + 1 :]


def render_stations(
    board: str,
    det: Detection | None,
    sysfs: bool | None = None,
    serials: list[str] | None = None,
) -> tuple[str, list[str]]:
    """The inventory for ``board``: one station per detected board of its family, else a
    template to fill in. Returns the text and messages for the user. ``sysfs``: whether this
    machine has Linux's sysfs and ``/dev/serial/by-id`` (default: look); without them (macOS,
    Windows) the template names ports the way that works there, ``usb:<serial>``."""
    if sysfs is None:
        sysfs = _sysfs()
    board_name = board.split("/")[0]
    family = board_family(board)
    found, msgs = choose_boards(board, det, serials) if det else ([], [])
    if not found:
        how = "Fill in the CHANGE-ME values (https://hillab.run/docs/bench-guide/#find-the-identifiers)."
        body = STATION.format(
            sid=f"{board_name}-a",
            board_name=board_name,
            board=board,
            device=DEVICE[family].format(
                serial="CHANGE-ME",
                port="/dev/serial/by-id/CHANGE-ME" if sysfs else "usb:CHANGE-ME",
                chip=esp_chip(board),
                more="",
            ),
            power=NO_POWER,
        )
        if not sysfs:
            msgs.append(
                "lab/stations.yaml is a template: "
                "name each port as `usb:<the board's USB serial number>` "
                "(`uvx --from pyserial pyserial-ports -v` lists them)."
            )
        if det is not None and not msgs:  # else they say what was found instead
            ls = "ls /dev/serial/by-id/" if sysfs else "uvx --from pyserial pyserial-ports -v"
            check = {
                "nrf": "`nrfutil device list` should list its J-Link",
                "esp32": f"`{ls}` should show its USB-UART",
            }.get(family, f"`{ls}` should show its console port")
            msgs.append(
                f"no {board_name} board found on USB: wrote a template to fill in. Is the board "
                f"plugged in and powered? ({check}.) Then run `hillab init --force` to "
                "detect it again."
            )
        return STATIONS_HEAD.format(how=how) + body, msgs
    how = "Generated by `hillab init` from the boards connected when it ran."
    body = ""
    for i, p in enumerate(found):
        port, others = console_port(p, board_name)
        switchable = det is not None and p.hub in det.switchable_hubs
        power = (
            f'{{ driver: uhubctl, hub: "{p.hub}", port: {p.hub_port} }}' if switchable else NO_POWER
        )
        body += STATION.format(
            sid=f"{board_name}-{chr(ord('a') + i)}",
            board_name=board_name,
            board=board,
            device=DEVICE[family].format(
                serial=p.serial or "CHANGE-ME",
                port=port if port.startswith("/") else f'"{port}"',
                chip=esp_chip(board),
                more=f"  # if it stays silent, try {' or '.join(others)}" if others else "",
            ),
            power=power,
        )
        where = f"hub {p.hub} port {p.hub_port}" if switchable else "no switchable hub port"
        msgs.append(
            f"found {board_name}-{chr(ord('a') + i)}: {p.probe or p.product or p.vendor} "
            f"{p.serial or ''} ({where})"
        )
        if others:
            msgs.append(
                f"note: it has {len(others) + 1} serial ports. The inventory uses {port}; if "
                f"the console stays silent, `hillab lab identify {board_name}-{chr(ord('a') + i)}` "
                f"shows which one prints (or try {' or '.join(others)})"
            )
    if len(found) > 1 and not serials:
        msgs.append(
            f"note: USB doesn't say which model a board is. Check that all {len(found)} are "
            f"{board_name}s; `--serial <serial number>` picks one"
        )
    return STATIONS_HEAD.format(how=how) + body, msgs


@app.command()
def init(
    path: Annotated[Path, typer.Argument(help="Repository root.")] = Path("."),
    board: Annotated[
        str | None,
        typer.Option(
            "--board",
            "-b",
            help="Zephyr board target of the stations (default nrf52840dk/nrf52840, or the "
            "chip's DevKitC for ESP-IDF).",
        ),
    ] = None,
    chip: Annotated[
        str | None,
        typer.Option("--chip", help="ESP-IDF projects: the chip to build for (e.g. esp32s3)."),
    ] = None,
    source: Annotated[
        str | None, typer.Option("--source", help="App directory relative to the root.")
    ] = None,
    emulated: Annotated[
        bool,
        typer.Option(
            "--emulated",
            help="No board yet: a test that runs in QEMU only, and no lab inventory.",
        ),
    ] = False,
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing files.")] = False,
    detect_boards: Annotated[
        bool,
        typer.Option(
            "--detect/--no-detect",
            help="Fill lab/stations.yaml from the boards connected now.",
        ),
    ] = True,
    serial: Annotated[
        list[str] | None,
        typer.Option(
            "--serial",
            help="Use the connected board with this USB serial number, when several are plugged "
            "in or `init` doesn't recognize it. Repeatable.",
        ),
    ] = None,
) -> None:
    """Scaffold hillab.yaml, a sample test and a lab inventory template, for a Zephyr or an
    ESP-IDF project."""
    root = path.resolve()
    if serial and (emulated or not detect_boards):
        raise typer.BadParameter(
            "it picks a connected board: leave out --emulated and --no-detect",
            param_hint="--serial",
        )
    if emulated and board:
        raise typer.BadParameter(
            "it writes a plan with no board in it: leave out --board", param_hint="--emulated"
        )
    idf_source = next((c for c in (source or ".", "app") if is_idf_project(root / c)), None)
    if idf_source is not None and (source is None or source == idf_source):
        _init_esp_idf(root, idf_source, board, chip, force, detect_boards, emulated, serial)
        return
    if emulated and chip:
        raise typer.BadParameter(
            "--chip is for ESP-IDF projects, and this isn't one", param_hint="--emulated"
        )
    board = board or "nrf52840dk/nrf52840"
    if source is None:
        source = next(
            (
                c
                for c in (".", "app")
                if (root / c / "CMakeLists.txt").exists() and (root / c / "prj.conf").exists()
            ),
            "app",
        )
    sdk, _ = find_zephyr_sdk()
    name = root.name.lower().replace(" ", "-") or "app"
    toolchain = f"zephyr-sdk@{sdk or '1.0.1'}"
    smoke = root / "tests" / "hil" / "smoke.py"
    if emulated:
        plan = PLAN_EMULATED.format(name=name, toolchain=toolchain, source=source)
        _write(root, {root / "hillab.yaml": plan, smoke: SMOKE}, force)
        typer.echo("next: `hillab check`, then `hillab run`")
        return
    det = find() if detect_boards else None
    stations, found_msgs = render_stations(board, det, serials=serial)
    files = {
        root / "hillab.yaml": PLAN.format(
            name=name,
            toolchain=toolchain,
            source=source,
            board=board,
            board_name=board.split("/")[0],
        ),
        smoke: SMOKE,
        root / "lab" / "stations.yaml": stations,
    }
    _write_and_report(root, files, force, found_msgs, det)


def _write(root: Path, files: dict[Path, str], force: bool) -> None:
    for p, text in files.items():
        if p.exists() and not force:
            typer.echo(f"exists, kept: {p.relative_to(root)} (--force overwrites it)")
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {p.relative_to(root)}")


def _write_and_report(
    root: Path,
    files: dict[Path, str],
    force: bool,
    found_msgs: list[str],
    det: Detection | None,
) -> None:
    _write(root, files, force)
    for m in found_msgs:
        typer.echo(m)
    if det is not None:
        for n in det.notes:
            typer.echo(f"note: {n}")
        if det.ports_off:
            ports = ", ".join(f"{h} port {p}" for h, p in det.ports_off)
            typer.echo(
                f"note: hub ports switched off ({ports}); boards on them aren't visible. "
                "Switch them on (`uhubctl -a on -l <hub> -p <port>`"
                + (", or write 0 to the port's sysfs 'disable' file" if _sysfs() else "")
                + ") and run init again with --force."
            )
        if det.unwritable_disable:
            typer.echo(
                "note: to switch hub ports without root, Linux needs the ports' sysfs 'disable' "
                "files writable (otherwise it powers a port straight back on). Install this rule, "
                "then `sudo udevadm control --reload && sudo udevadm trigger` and replug the hub:"
            )
            typer.echo(udev_rule(det.unwritable_disable))
    typer.echo("next: check lab/stations.yaml, then `hillab check` and `hillab lab check`")


def _init_esp_idf(
    root: Path,
    source: str,
    board: str | None,
    chip: str | None,
    force: bool,
    detect_boards: bool,
    emulated: bool,
    serial: list[str] | None = None,
) -> None:
    from hillab.build.systems import idf_path, idf_version
    from hillab.station.providers.esp_qemu import CHIPS, find_qemu, install_hint

    chip = chip or idf_chip(root / source) or (esp_chip(board) if board else "esp32c3")
    if emulated and chip not in CHIPS:
        raise typer.BadParameter(
            f"Espressif's QEMU has no {chip}, only {', '.join(CHIPS)}. Pick one of those with "
            "--chip if the app builds for it, or check that it builds with `hillab init` and "
            "`hillab run --builds-only`",
            param_hint="--emulated",
        )
    board = board or f"{chip}_devkitc/{chip}"
    found = idf_path()
    version = idf_version(found) if found else None
    release = ".".join(version.split(".")[:2]) if version else "6.1"
    test_source = "test" if source == "." else f"{source}/test"
    has_unit = is_idf_project(root / test_source)
    variants = (IDF_EMULATED if emulated else IDF_HW).format(chip=chip)
    files = {
        root / "hillab.yaml": PLAN_IDF.format(
            name=root.name.lower().replace(" ", "-") or "app",
            toolchain=f"esp-idf@v{release}",
            source=source,
            chip=chip,
            unit_build=PLAN_IDF_UNIT_BUILD.format(test_source=test_source, chip=chip)
            if has_unit
            else "",
            variants=variants,
            unit_test=PLAN_IDF_UNIT_TEST.format(variants=variants) if has_unit else "",
            gate_tests="smoke, unit" if has_unit else "smoke",
        ),
        root / "tests" / "hil" / "smoke.py": SMOKE_IDF,
    }
    if has_unit:
        files[root / "tests" / "hil" / "unit.py"] = UNIT_IDF.format(test_source=test_source)
    typer.echo(
        f"ESP-IDF project ({source}) for {chip}"
        + (f", ESP-IDF {version} at {found}" if found else ", no ESP-IDF found (set IDF_PATH)")
        + (f"; Unity test app in {test_source}/" if has_unit else "")
    )
    if emulated:
        _write(root, files, force)
        if find_qemu(chip) is None:
            typer.echo(f"note: {install_hint(chip)}")
        typer.echo("next: `hillab check`, then `hillab run`")
        return
    det = find() if detect_boards else None
    stations, found_msgs = render_stations(board, det, serials=serial)
    files[root / "lab" / "stations.yaml"] = stations
    _write_and_report(root, files, force, found_msgs, det)

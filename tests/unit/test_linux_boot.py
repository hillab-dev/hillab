"""The Linux boot sequence and the console shell (decision 0012, M6 step 2), on a scripted
board (tests/helpers/linuxboard.py)."""

from __future__ import annotations

import re

import pytest

from hillab.station import linux
from hillab.station.inventory import Boot
from hillab.station.linux import BootFailed, BootSequence, ConsoleShell, Stage
from tests.helpers import linuxboard
from tests.helpers.linuxboard import FakeBoard


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch):
    """A stage that never comes fails in a second, not minutes. Not less: the fake board's
    autoboot is a 0.15 s timer, and a loaded macOS runner wakes it late (0.3 s flaked)."""
    t = 1.0
    for name in ("BOOTLOADER", "KERNEL", "KERNEL_AFTER_BOOTLOADER", "LOGIN"):
        s = getattr(linux, name)
        monkeypatch.setattr(linux, name, Stage(s.name, s.pattern, t, s.code))
    monkeypatch.setattr(linux, "SHELL_TIMEOUT_S", t)
    monkeypatch.setattr(linux, "UBOOT_PROMPT_TIMEOUT_S", t)


def test_a_board_boots_through_uboot_to_a_root_shell():
    b = FakeBoard()
    result = BootSequence(b.console, b.power).to_shell()
    assert list(result.reached) == ["bootloader", "kernel", "login", "shell"]
    assert b.state == "shell"
    assert "dmesg -n 1; PS1='HL-SHELL# '\n" in b.sent


def test_qemu_has_no_bootloader_stage():
    b = FakeBoard(uboot=False)
    result = BootSequence(b.console, b.power, bootloader=False).to_shell()
    assert "bootloader" not in result.reached and b.state == "shell"


def test_stopping_in_uboot_then_booting_from_there():
    b = FakeBoard()
    seq = BootSequence(b.console, b.power)
    seq.to_bootloader()
    assert b.state == "uboot"
    assert "ran mmc list" in seq.command("mmc list")
    seq.to_shell(from_bootloader=True)
    assert b.state == "shell"


@pytest.mark.parametrize(
    ("fail_at", "uboot", "code", "stage"),
    [
        ("bootloader", True, "bootloader_timeout", "bootloader"),
        ("kernel", True, "bootloader_timeout", "kernel"),  # U-Boot ran, no kernel started
        ("kernel", False, "kernel_timeout", "kernel"),  # QEMU: no bootloader stage
        ("panic", True, "kernel_panic", "login"),
        # power lost mid-boot: the second boot's login prompt isn't taken for the first's
        ("reset", True, "unexpected_reset", "login"),
        ("login", True, "login_timeout", "login"),
        ("shell", True, "shell_timeout", "shell"),
    ],
)
def test_each_boot_failure_names_its_step(fail_at, uboot, code, stage):
    b = FakeBoard(fail_at=fail_at, uboot=uboot)
    with pytest.raises(BootFailed) as e:
        BootSequence(b.console, b.power, bootloader=uboot).to_shell()
    assert (e.value.code, e.value.stage) == (code, stage)
    if code == "kernel_panic":
        assert "Unable to mount root fs" in str(e.value)


def test_barebox_is_stopped_with_ctrl_c_and_booted_from_its_prompt():
    b = FakeBoard(barebox=True)
    seq = BootSequence(b.console, b.power, boot=Boot(bootloader="barebox"))
    seq.to_bootloader()
    assert b.state == "uboot" and b.sent == ["\x03"]
    assert "ran devinfo" in seq.command("devinfo")
    seq.to_shell(from_bootloader=True)
    assert b.state == "shell"


def test_a_barebox_board_that_resets_mid_boot_is_named():
    b = FakeBoard(barebox=True, fail_at="reset")
    with pytest.raises(BootFailed) as e:
        BootSequence(b.console, b.power, boot=Boot(bootloader="barebox")).to_shell()
    assert e.value.code == "unexpected_reset" and "barebox's banner" in str(e.value)


@pytest.mark.parametrize(
    "text",
    [
        "\r\nHit any to stop autoboot:    3",
        "\r\nHit m for menu or any to stop autoboot:    3",
        "\r\nHit any key to stop autoboot:    3",
    ],
)
def test_bareboxs_countdowns_are_all_recognised(text):
    assert re.search(linux.BAREBOX_AUTOBOOT_RX, text)


@pytest.mark.parametrize(
    ("text", "is_prompt"),
    [
        ("barebox:", True),
        ("barebox:/ ", True),
        ("barebox@Some Board:/ ", True),
        (linuxboard.BAREBOX_PROMPT, True),
        ("barebox 2026.12.0 #1 Tue Dec 1 10:00:00 UTC 2026", False),
    ],
)
def test_bareboxs_prompts(text, is_prompt):
    assert bool(re.search(linux.BAREBOX_PROMPT_RX, "\r\n" + text, re.M)) is is_prompt


def test_a_boards_own_patterns_replace_the_usual_ones():
    """A U-Boot with its own prompt and stop key, and an image whose login prompt differs."""
    b = FakeBoard(login="\r\nWelcome to ACME\r\nacme user> ")
    b.banner = "ACME loader 7\r\nPress s to stay: "
    b.prompt = "ACME$ "
    boot = Boot(
        banner="ACME loader",
        autoboot="Press s to stay",
        interrupt="s",
        prompt=r"ACME\$ $",
        login="user> ?",
    )
    seq = BootSequence(b.console, b.power, boot=boot)
    seq.to_bootloader()
    assert b.sent == ["s"]
    seq.to_shell(from_bootloader=True)
    assert b.state == "shell"


def test_a_boards_own_timeouts_replace_the_usual_ones():
    seq = BootSequence(None, boot=Boot(login_timeout="10m", kernel_timeout=90))
    assert (seq.login.timeout_s, seq.kernel.timeout_s) == (600, 90)
    assert seq.banner.timeout_s == linux.BOOTLOADER.timeout_s
    assert seq.kernel.code == "bootloader_timeout"


def _inventory(tmp_path, flash, boot):
    from hillab.station.inventory import Inventory

    (tmp_path / "s.yaml").write_text(
        "lab: l\nstations:\n  - id: a\n    devices:\n"
        f"      - {{ target: t, flash: {flash}, boot: {boot} }}\n"
    )
    return Inventory.load(tmp_path)


RECOVERY = '{ driver: recovery, usb: "1-1", recovery_block: 1000'


@pytest.mark.parametrize(
    ("flash", "boot", "says"),
    [
        (RECOVERY + " }", '{ prompt: "(" }', "not a usable regular expression"),
        (RECOVERY + " }", '{ login: ".*" }', "matches empty text"),
        (RECOVERY + " }", "{ login_timeout: soon }", "invalid duration"),
        (RECOVERY + " }", "{ login_timeout: 0 }", "more than 0"),
        (RECOVERY + " }", "{ bootloader: grub }", "barebox"),
        (RECOVERY + " }", "{ bootloader: barebox }", "recovery_command"),
        ("{ driver: fastboot }", "{ bootloader: barebox }", "U-Boot's"),
    ],
)
def test_boot_settings_that_cant_work_are_refused_when_the_inventory_loads(
    tmp_path, flash, boot, says
):
    from hillab.station.inventory import InventoryError

    with pytest.raises(InventoryError) as e:
        _inventory(tmp_path, flash, boot)
    assert says in str(e.value)


def test_boot_settings_reach_the_boards_node_here_and_on_an_agent(tmp_path):
    from hillab.remote.agent import station_json
    from hillab.remote.client import RemoteNode
    from hillab.station.drivers.base import ActionLog
    from hillab.station.handle import open_station
    from hillab.station.inventory import Station

    flash = RECOVERY + ', recovery_command: "bootm /dev/mmc0.recovery" }'
    st = _inventory(tmp_path, flash, "{ bootloader: barebox, login_timeout: 10m }").stations[0]
    here = open_station(st, open_consoles=False)
    assert here.dut.boot == st.devices[0].boot
    sent = Station.model_validate(station_json(st))
    far = RemoteNode(None, "dut", sent.devices[0], {}, ActionLog(), None)  # type: ignore[arg-type]
    assert far.boot is not None and far.boot.bootloader == "barebox"


def test_an_agent_leaves_out_boot_settings_no_board_has(tmp_path):
    """A coordinator of an earlier release refuses a station with a key it doesn't know."""
    from hillab.remote.agent import station_json
    from hillab.station.inventory import Device, Station

    st = Station(id="a", lab="l", devices=[Device(target="t")])
    assert "boot" not in station_json(st)["devices"][0]


def test_boot_settings_on_a_board_without_a_bootloader_stage_warn(tmp_path):
    inv = _inventory(tmp_path, "{ driver: none }", "{ login_timeout: 10m }")
    assert any("boot: not used" in w for w in inv.warnings)


def test_uboot_without_a_prompt_is_a_bootloader_timeout():
    b = FakeBoard()
    seq = BootSequence(b.console, b.power)
    seq.to_bootloader()
    with pytest.raises(BootFailed) as e:
        seq.command("fastboot 0", timeout_s=0.3)  # it doesn't come back by itself
    assert e.value.code == "bootloader_timeout"


def test_the_console_shell_runs_commands_with_their_exit_codes():
    b = FakeBoard()
    BootSequence(b.console, b.power).to_shell()
    sh = ConsoleShell(b.console)
    r = sh.run("uname")
    assert (r.rc, r.output) == (0, "Linux\n")
    assert sh.run("false").rc == 1
    assert sh.run("nosuchtool").rc == 127


def test_the_console_shell_copies_files_both_ways(tmp_path):
    b = FakeBoard()
    BootSequence(b.console, b.power).to_shell()
    sh = ConsoleShell(b.console)
    sh.CHUNK = 16  # several lines, as a real file takes
    data = bytes(range(256)) * 3
    (tmp_path / "blob").write_bytes(data)
    sh.put(tmp_path / "blob", "/tmp/blob")
    assert b.files["/tmp/blob"] == data and "/tmp/blob.hl-b64" not in b.files
    assert sh.get("/tmp/blob") == data
    with pytest.raises(linux.ShellError) as e:
        sh.get("/tmp/missing")
    assert e.value.code == "command_failed"


def test_ssh_that_never_answers_is_ssh_unreachable(monkeypatch):
    import subprocess

    def refuse(*a, **k):
        return subprocess.CompletedProcess(
            a[0], 255, "", "ssh: connect to host x port 22: Connection refused"
        )

    monkeypatch.setattr(linux, "run_group", refuse)
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(BootFailed) as e:
        linux.SshShell("192.0.2.1").wait_reachable(timeout_s=0.05)
    assert e.value.code == "ssh_unreachable" and "Connection refused" in str(e.value)


def test_ssh_runs_commands_as_root_without_host_key_checks(monkeypatch):
    import subprocess

    seen = {}

    def ok(argv, *a, **k):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, "hi\n", "")

    monkeypatch.setattr(linux, "run_group", ok)
    r = linux.SshShell("169.254.7.2").run("echo hi")
    assert (r.rc, r.output) == (0, "hi\n")
    assert "root@169.254.7.2" in seen["argv"] and "StrictHostKeyChecking=no" in seen["argv"]


def test_scp_puts_an_ipv6_address_in_brackets(monkeypatch, tmp_path):
    """The recovery link is IPv6 link-local: scp read ``root@fe80::1%usb0:/tmp/f`` as host
    ``fe80`` (found on the bench, M6)."""
    import subprocess

    seen = []

    def ok(argv, *a, **k):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(linux, "run_group", ok)
    linux.SshShell("fe80::4a:57ff:fe00:1%usb0").put(tmp_path / "f", "/tmp/f")
    linux.SshShell("fe80::4a:57ff:fe00:1%usb0").get("/tmp/f", tmp_path / "g")
    linux.SshShell("169.254.7.2").put(tmp_path / "f", "/tmp/f")
    assert seen[0][-1] == "root@[fe80::4a:57ff:fe00:1%usb0]:/tmp/f"
    assert seen[1][-2] == "root@[fe80::4a:57ff:fe00:1%usb0]:/tmp/f"
    assert seen[2][-1] == "root@169.254.7.2:/tmp/f"


def test_qemu_has_no_bootloader_banner_to_take_for_a_reset():
    b = FakeBoard(fail_at="reset", uboot=False)  # the kernel twice, no U-Boot
    BootSequence(b.console, b.power, bootloader=False).to_shell()
    assert b.state == "shell"


def test_a_boot_only_reads_what_came_after_its_power_on():
    # A remote board's console on the coordinator: the write ran on the agent (U-Boot, the
    # recovery Linux's kernel) and nothing here read past it. Those lines must not be taken
    # for this boot's, nor this boot's U-Boot for a reset.
    from tests.helpers.linuxboard import KERNEL, UBOOT

    b = FakeBoard()
    b.say(UBOOT + "\r\nStarting kernel ...\r\n" + KERNEL + "HL-RECOVERY-READY\r\n")
    r = BootSequence(b.console, b.power, bootloader=True).to_shell()
    assert b.state == "shell" and set(r.reached) >= {"bootloader", "kernel", "login"}


# ------------------------------------------------------------------ dut.shell (decision 0025)
def test_a_timeout_kills_what_the_command_started(tmp_path):
    """D60: ssh's and oe-test's own children die with them, not only the direct child."""
    import os
    import subprocess
    import time

    pidfile = tmp_path / "pid"
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        linux.run_group(["sh", "-c", f"sleep 30 & echo $! > {pidfile}; wait"], 0.5)
    assert time.monotonic() - t0 < 5
    pid = int(pidfile.read_text())
    for _ in range(50):  # the kill is asynchronous
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"the grandchild {pid} outlived the timeout")


def test_run_group_returns_like_subprocess_run():
    r = linux.run_group(["sh", "-c", "echo out; echo err >&2; exit 3"], 5)
    assert (r.returncode, r.stdout, r.stderr) == (3, "out\n", "err\n")


def _console_node(b):
    from types import SimpleNamespace

    return SimpleNamespace(role="dut", has_console=True, console=b.console, _flash=None)


def test_node_shell_over_the_console(tmp_path):
    from hillab.station.drivers.base import DriverError
    from hillab.station.shell import NodeShell

    b = FakeBoard()
    BootSequence(b.console, b.power).to_shell()
    sh = NodeShell(_console_node(b))
    rc, out = sh.run("uname")
    assert (rc, out, sh.via) == (0, "Linux\n", "console")
    assert sh.run("false").rc == 1  # an exit code is an answer, not an error
    assert sh.run_ok("uname") == "Linux\n"
    with pytest.raises(DriverError) as e:
        sh.run_ok("nosuchtool")
    assert e.value.code == "command_failed" and "exited 127" in str(e.value)
    (tmp_path / "f").write_bytes(b"\x00\x01hillab")
    sh.put(tmp_path / "f", "/tmp/f")
    assert sh.get("/tmp/f") == b"\x00\x01hillab"


def test_node_shell_over_ssh_when_the_board_has_a_link(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from hillab.station.drivers.base import DriverError
    from hillab.station.shell import NodeShell
    from hillab.testkit.diagnosers import diagnose_exception

    class LinkedFlash:
        def ssh_host(self):
            return "169.254.7.2"

    node = SimpleNamespace(
        role="dut", has_console=True, _flash=LinkedFlash(), network_host=lambda: "169.254.7.2"
    )
    seen = []

    def fake(argv, timeout_s, **k):
        seen.append((argv, timeout_s))
        if argv[-1] == "down":
            return subprocess.CompletedProcess(argv, 255, "", "No route to host")
        if argv[-1] == "hang":
            raise subprocess.TimeoutExpired(argv, timeout_s)
        return subprocess.CompletedProcess(argv, 0, "6.18.54\n", "")

    monkeypatch.setattr(linux, "run_group", fake)
    sh = NodeShell(node)
    assert tuple(sh.run("uname -r", timeout="5s")) == (0, "6.18.54\n") and sh.via == "ssh"
    assert "root@169.254.7.2" in seen[0][0] and seen[0][1] == 5.0
    with pytest.raises(DriverError) as e:
        sh.run("down")
    assert e.value.code == "ssh_unreachable"
    assert diagnose_exception(e.value, "p", "main", True).kind == "station"
    with pytest.raises(DriverError) as e:
        sh.run("hang", timeout=1)
    assert e.value.code == "shell_timeout"
    assert diagnose_exception(e.value, "p", "main", True).kind == "code"


def test_a_node_without_link_or_console_has_no_shell():
    from types import SimpleNamespace

    from hillab.station.drivers.base import DriverError
    from hillab.station.shell import NodeShell
    from hillab.testkit.diagnosers import diagnose_exception

    sh = NodeShell(SimpleNamespace(role="dut", has_console=False, _flash=None))
    with pytest.raises(DriverError) as e:
        sh.run("true")
    assert e.value.code == "no_shell"
    d = diagnose_exception(e.value, "p", "main", False)
    assert (d.code, d.kind) == ("no_shell", "test")


class _AdbTransport:
    """A transport a driver brings: adb, say."""

    via = "adb"

    def __init__(self):
        self.files: dict[str, bytes] = {}

    def run(self, command, timeout_s):
        from hillab.station.linux import Result

        if command == "hang":
            raise linux.ShellError("shell_timeout", "adb: no answer")
        return Result(0, f"adb ran {command} in {timeout_s:g}s\n")

    def put(self, local, remote, timeout_s):
        self.files[remote] = local.read_bytes()

    def get(self, remote, timeout_s):
        return self.files[remote]


def test_a_flash_drivers_own_transport_comes_before_ssh(tmp_path, monkeypatch):
    """A driver's shell_transport() wins over SSH and the console; None falls through."""
    from types import SimpleNamespace

    from hillab.station.drivers.base import DriverError
    from hillab.station.shell import NodeShell, ShellTransport

    adb = _AdbTransport()
    assert isinstance(adb, ShellTransport)

    class AdbFlash:
        def ssh_host(self):
            raise AssertionError("SSH must not be tried")

        def shell_transport(self):
            return adb

    monkeypatch.setattr(linux, "run_group", lambda *a, **k: pytest.fail("ssh was run"))
    node = SimpleNamespace(role="dut", has_console=True, _flash=AdbFlash(), _console=None)
    sh = NodeShell(node)
    assert tuple(sh.run("getprop", timeout="5s")) == (0, "adb ran getprop in 5s\n")
    assert sh.via == "adb"
    (tmp_path / "f").write_bytes(b"\x00data")
    sh.put(tmp_path / "f", "/data/f")
    assert sh.get("/data/f") == b"\x00data"
    with pytest.raises(DriverError) as e:
        sh.run("hang")
    assert e.value.code == "shell_timeout"

    class LinkedFlash:  # offers nothing on this node: SSH as before
        def ssh_host(self):
            return "169.254.7.2"

        def shell_transport(self):
            return None

    node = SimpleNamespace(
        role="dut",
        has_console=False,
        _flash=LinkedFlash(),
        _console=None,
        network_host=lambda: "169.254.7.2",
    )
    sh = NodeShell(node)
    sh._shell()
    assert sh.via == "ssh"


def test_a_console_drivers_transport_and_a_bad_one():
    from types import SimpleNamespace

    from hillab.station.drivers.base import DriverError
    from hillab.station.shell import NodeShell

    adb = _AdbTransport()

    class TelnetConsole:
        name = "telnet"
        opened = False

        def shell_transport(self):
            return adb if self.opened else None

    class Node:  # as station.handle.Node: console opens the driver on first use
        role, has_console, _flash = "dut", True, None
        _console = TelnetConsole()

        @property
        def console(self):
            self._console.opened = True
            return self._console

    node = Node()
    sh = NodeShell(node)
    assert sh.run("uname").rc == 0 and sh.via == "adb"

    class Broken:
        name = "broken"

        def shell_transport(self):
            return object()

    sh = NodeShell(SimpleNamespace(role="dut", has_console=False, _flash=Broken()))
    with pytest.raises(DriverError) as e:
        sh.run("true")
    assert e.value.code == "bad_config" and "'broken'" in str(e.value)


def test_a_boot_that_fails_in_a_test_is_the_labs_with_its_step():
    """dut.boot_to_shell() in a pytest test: a missing step is a station diagnosis (retried
    elsewhere, counted against the board), with the step's code, as in ptest."""
    from hillab.records.models import DiagnosisRecord
    from hillab.testkit.diagnosers import diagnose_exception, status_from

    err = BootFailed("login_timeout", "no login prompt within 300s", "login")
    d = diagnose_exception(err, "main", "main", True)
    assert (d.code, d.kind) == ("login_timeout", "station")
    assert status_from([d], any_failure=True) == "broken"
    assert isinstance(d, DiagnosisRecord)


@pytest.mark.parametrize("where", ["local", "remote"])
def test_a_node_boots_to_its_shell_from_a_test(where):
    """``dut.boot_to_shell()``: what the ptest runner does, for a pytest test (decision 0027),
    on a station here and on one an agent serves alike."""
    from types import SimpleNamespace

    from hillab.remote.client import RemoteNode
    from hillab.station.handle import Node

    cls = Node if where == "local" else RemoteNode
    b = FakeBoard()
    took = cls.boot_to_shell(SimpleNamespace(console=b.console, power=b.power, bootloader=True))  # type: ignore[arg-type]
    assert b.state == "shell" and took >= 0
    b = FakeBoard(uboot=False)
    cls.boot_to_shell(SimpleNamespace(console=b.console, power=b.power, bootloader=False))  # type: ignore[arg-type]
    assert b.state == "shell"
    b = FakeBoard(fail_at="login")
    with pytest.raises(BootFailed) as e:
        cls.boot_to_shell(SimpleNamespace(console=b.console, power=b.power, bootloader=True))  # type: ignore[arg-type]
    assert e.value.code == "login_timeout"

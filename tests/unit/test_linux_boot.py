"""The Linux boot sequence and the console shell (decision 0012, M6 step 2), on a scripted
board (tests/helpers/linuxboard.py)."""

from __future__ import annotations

import pytest

from jigworks.station import linux
from jigworks.station.linux import BootFailed, BootSequence, ConsoleShell, Stage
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
    assert "dmesg -n 1; PS1='JW-SHELL# '\n" in b.sent


def test_qemu_has_no_bootloader_stage():
    b = FakeBoard(uboot=False)
    result = BootSequence(b.console, b.power, bootloader=False).to_shell()
    assert "bootloader" not in result.reached and b.state == "shell"


def test_stopping_in_uboot_then_booting_from_there():
    b = FakeBoard()
    seq = BootSequence(b.console, b.power)
    seq.to_bootloader()
    assert b.state == "uboot"
    assert "ran mmc list" in seq.uboot("mmc list")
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


def test_uboot_without_a_prompt_is_a_bootloader_timeout():
    b = FakeBoard()
    seq = BootSequence(b.console, b.power)
    seq.to_bootloader()
    with pytest.raises(BootFailed) as e:
        seq.uboot("fastboot 0", timeout_s=0.3)  # it doesn't come back by itself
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
    assert b.files["/tmp/blob"] == data and "/tmp/blob.jw-b64" not in b.files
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
    b.say(UBOOT + "\r\nStarting kernel ...\r\n" + KERNEL + "JW-RECOVERY-READY\r\n")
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
    from jigworks.station.drivers.base import DriverError
    from jigworks.station.shell import NodeShell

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
    (tmp_path / "f").write_bytes(b"\x00\x01jigworks")
    sh.put(tmp_path / "f", "/tmp/f")
    assert sh.get("/tmp/f") == b"\x00\x01jigworks"


def test_node_shell_over_ssh_when_the_board_has_a_link(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from jigworks.station.drivers.base import DriverError
    from jigworks.station.shell import NodeShell
    from jigworks.testkit.diagnosers import diagnose_exception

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

    from jigworks.station.drivers.base import DriverError
    from jigworks.station.shell import NodeShell
    from jigworks.testkit.diagnosers import diagnose_exception

    sh = NodeShell(SimpleNamespace(role="dut", has_console=False, _flash=None))
    with pytest.raises(DriverError) as e:
        sh.run("true")
    assert e.value.code == "no_shell"
    d = diagnose_exception(e.value, "p", "main", False)
    assert (d.code, d.kind) == ("no_shell", "test")


def test_a_boot_that_fails_in_a_test_is_the_labs_with_its_step():
    """dut.boot_to_shell() in a pytest test: a missing step is a station diagnosis (retried
    elsewhere, counted against the board), with the step's code, as in ptest."""
    from jigworks.records.models import DiagnosisRecord
    from jigworks.testkit.diagnosers import diagnose_exception, status_from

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

    from jigworks.remote.client import RemoteNode
    from jigworks.station.handle import Node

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

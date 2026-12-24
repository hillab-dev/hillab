"""The ``qemu`` provider: a node handle backed by a QEMU process.

* ``flash(image)`` records which kernel to boot.
* ``power.on()`` starts QEMU in its own process group with stdio on a PTY; ``off()`` kills the group.
* ``console`` reads and writes that PTY.

The QEMU command line comes from the build (``ninja -t commands run``, captured into the artifact
metadata, or a ``qemu-command.json`` written by a custom build command), with ``{kernel}`` and
``{workdir}`` placeholders. A small built-in table covers common targets as a fallback.

A Yocto image (one with a ``*.qemuboot.conf``) boots through its build's own ``runqemu``,
from a boot dir laid out in the attempt's work dir (``build/yocto.py``, decision 0011).

An ESP-IDF build boots in Espressif's QEMU, from a flash image laid out there (``esp_qemu.py``).
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from hillab.placement import Requirement
from hillab.station.drivers.base import ActionLog, Console, DriverError, FlashImage
from hillab.station.handle import Node, StationHandle
from hillab.station.providers import esp_qemu
from hillab.util import hostos
from hillab.util.hosttime import here

BUILTIN_COMMANDS: dict[str, list[str]] = {
    "qemu_cortex_m3": [
        "qemu-system-arm",
        "-cpu",
        "cortex-m3",
        "-machine",
        "lm3s6965evb",
        "-nographic",
        "-vga",
        "none",
        "-net",
        "none",
        "-icount",
        "shift=6,align=off,sleep=off",
        "-rtc",
        "clock=vm",
        "-serial",
        "mon:stdio",
        "-kernel",
        "{kernel}",
    ],
    "qemu_x86": [
        "qemu-system-i386",
        "-m",
        "32",
        "-cpu",
        "qemu32,+nx,+pae",
        "-machine",
        "q35",
        "-device",
        "isa-debug-exit,iobase=0xf4,iosize=0x04",
        "-nographic",
        "-no-reboot",
        "-net",
        "none",
        "-serial",
        "mon:stdio",
        "-kernel",
        "{kernel}",
    ],
    "qemu_riscv32": [
        "qemu-system-riscv32",
        "-nographic",
        "-machine",
        "virt",
        "-bios",
        "none",
        "-net",
        "none",
        "-serial",
        "mon:stdio",
        "-kernel",
        "{kernel}",
    ],
    "qemu_cortex_a53": [
        "qemu-system-aarch64",
        "-cpu",
        "cortex-a53",
        "-nographic",
        "-machine",
        "virt,secure=on,gic-version=3",
        "-net",
        "none",
        "-serial",
        "mon:stdio",
        "-kernel",
        "{kernel}",
    ],
}


def requirements(target: str | None = None) -> list[Requirement]:
    """QEMU runs wherever it's installed; which ``qemu-system-*`` a build runs is in its
    build (often the Zephyr SDK's own), so there's nothing to require before it's built. An
    ESP32 needs Espressif's."""
    return esp_qemu.requirements(target) if target in esp_qemu.CHIPS else []


def capture_qemu_command(build_dir: Path) -> list[str] | None:
    """The QEMU argv for this build, with ``{kernel}``/``{workdir}`` placeholders, if knowable."""
    hook = build_dir / "qemu-command.json"
    if hook.exists():
        return list(json.loads(hook.read_text(encoding="utf-8")))
    if not (build_dir / "build.ninja").exists() or shutil.which("ninja") is None:
        return None
    try:
        out = subprocess.run(
            ["ninja", "-C", str(build_dir), "-t", "commands", "run"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in reversed(out.splitlines()):
        if "qemu-system-" not in line:
            continue
        return _placeholders(split_command(line), build_dir)
    return None


def split_command(line: str, windows: bool = hostos.WINDOWS) -> list[str]:
    """The argv of the last command in a line of ninja's. On Windows the line is
    ``cmd.exe /C "cd /D <dir> && <command>"``, and a backslash is part of a path."""
    cmd = line.split("&&")[-1].strip()
    if not windows:
        return shlex.split(cmd)
    if cmd.count('"') % 2:
        cmd = cmd.removesuffix('"')  # the end of cmd.exe's own argument
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=False)
    lex.whitespace_split, lex.escape, lex.quotes, lex.commenters = True, "", '"', ""
    return list(lex)


def _placeholders(argv: list[str], build_dir: Path) -> list[str]:
    # CMake writes a path either way on Windows; elsewhere the two are the same
    kernel, root = build_dir / "zephyr" / "zephyr.elf", build_dir
    for path, name in ((kernel, "{kernel}"), (root, "{workdir}")):
        for text in (str(path), path.as_posix()):
            argv = [a.replace(text, name) for a in argv]
    return argv


def _pty_chardev(argv: list[str]) -> list[str]:
    """Make sure the guest's console is on stdio, which we attach to a PTY."""
    joined = " ".join(argv)
    if "stdio" in joined:
        return argv
    return [*argv, "-serial", "mon:stdio"]


class QemuInstance:
    def __init__(
        self,
        target: str,
        workdir: Path,
        actions: ActionLog,
        command: list[str] | None,
        qemu_bin: str | None = None,
    ):
        self.target = target
        self.workdir = workdir
        self.actions = actions
        self.command = command
        self.qemu_bin = qemu_bin
        self.kernel: Path | None = None
        # like a board: powered with no image does nothing until flashed. An ESP32's tests only
        # flash it (esptool resets it into the app), as on a bench, where it has power already.
        self.powered = target in esp_qemu.CHIPS
        self.proc: subprocess.Popen[bytes] | None = None
        # the console: one PTY for both, or two pipes on Windows
        self.read_fd: int | None = None
        self.write_fd: int | None = None
        self.console: QemuConsole | None = None
        self.boot: Path | None = None  # laid out for the image (Yocto, ESP32): argv is complete

    def argv(self) -> list[str]:
        if self.boot is not None and self.command is not None:
            return list(self.command)
        base = self.command or BUILTIN_COMMANDS.get(self.target.split("/")[0])
        if base is None:
            raise DriverError(
                f"don't know how to start QEMU for {self.target!r}; build it with west so the command can be captured",
                code="sim_setup_failed",
            )
        if self.kernel is None:
            raise DriverError("no image: call flash() before power.on()", code="not_supported")
        argv = [
            a.replace("{kernel}", str(self.kernel)).replace("{workdir}", str(self.workdir))
            for a in base
        ]
        if self.qemu_bin:
            argv[0] = self.qemu_bin
        return _pty_chardev(argv)

    def start(self) -> None:
        self.powered = True
        if self.kernel is None:
            return
        if self.proc is not None and self.proc.poll() is None:
            return
        argv = self.argv()
        if shutil.which(argv[0]) is None and not os.path.exists(argv[0]):
            raise DriverError(f"{argv[0]} not found on PATH", code="tool_missing")
        self.workdir.mkdir(parents=True, exist_ok=True)
        if hostos.WINDOWS:
            self._start_on_pipes(argv)
        else:
            self._start_on_pty(argv)
        assert self.proc is not None
        from hillab.station.children import register

        register(self.proc.pid, type(self).__name__)
        if self.console is not None and self.read_fd is not None:
            self.console._attach(self.read_fd)

    def _start_on_pipes(self, argv: list[str]) -> None:
        proc: Any = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            cwd=self.workdir,
            **hostos.group_popen_kwargs(),
        )
        hostos.group_started(proc)
        self.proc = proc
        self.read_fd, self.write_fd = proc.stdout.fileno(), proc.stdin.fileno()

    def _start_on_pty(self, argv: list[str]) -> None:
        # imported here: placement and plan checks import this module on Windows too
        import pty
        import termios

        master, slave = pty.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[1] &= ~termios.ONLCR  # what the guest sends, as it is: no second CR before its LF
        attrs[3] &= ~termios.ECHO  # no local echo of what we send
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        self.proc = subprocess.Popen(
            argv,
            stdin=slave,
            stdout=slave,
            stderr=subprocess.STDOUT,
            cwd=self.workdir,
            start_new_session=True,
        )
        os.close(slave)
        self.read_fd = self.write_fd = master

    def stop(self, power_off: bool = True) -> None:
        if power_off:
            self.powered = False
        if self.console is not None:
            self.console._detach()
        if hostos.WINDOWS:
            self._stop_on_pipes()
            return
        if self.proc is not None:
            if self.proc.poll() is None:
                # macOS answers EPERM, not ESRCH, for a group whose processes just exited (and
                # are not yet reaped): a simulated node may end on its own at any moment.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.proc.pid, signal.SIGTERM)
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait(timeout=5)
            self.proc = None
        if self.read_fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.read_fd)
            self.read_fd = self.write_fd = None

    def _stop_on_pipes(self) -> None:
        proc, self.proc = self.proc, None
        self.read_fd = self.write_fd = None
        if proc is None:
            return
        hostos.kill_group(proc)  # a console program can't be asked: its window's Ctrl-Break only
        proc.wait(timeout=5)
        if self.console is not None:
            self.console._drained()  # it reads the pipe until its end: then it's safe to close
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()

    def verify_stopped(self) -> bool:
        return self.proc is None

    def cleanup(self) -> None:
        """Remove the image's boot dir (a Yocto image's rootfs is hundreds of MB)."""
        if self.boot is not None:
            shutil.rmtree(self.boot.parent, ignore_errors=True)
            self.boot = None


class QemuConsole(Console):
    name = "qemu"

    def __init__(self, instance: QemuInstance, log_path: Path | None, actions: ActionLog):
        super().__init__(log_path, actions)
        self.instance = instance
        instance.console = self
        self._fd: int | None = None
        self._thread: threading.Thread | None = None
        self._gen = 0
        self._primed = False

    def _open(self) -> None:
        if self.instance.read_fd is not None:
            self._attach(self.instance.read_fd)

    def _attach(self, fd: int) -> None:
        self._gen += 1
        gen = self._gen
        self._fd = fd
        self._gone = None  # a QEMU that died at its last start
        self._primed = False
        self._thread = threading.Thread(
            target=self._reader, args=(fd, gen), daemon=True, name="qemu-console"
        )
        self._thread.start()

    def _detach(self) -> None:
        self._gen += 1
        self._fd = None

    def _drained(self) -> None:
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def _reader(self, fd: int, gen: int) -> None:
        import select

        got = False
        while not self._closed and gen == self._gen:
            try:
                # Windows: select takes only sockets, and a killed QEMU ends the read
                if not hostos.WINDOWS:
                    r, _, _ = select.select([fd], [], [], 0.1)
                    if not r:
                        continue
                data = os.read(fd, 4096)
            except OSError:
                data = b""  # QEMU exited or the PTY closed
            if not data:
                if not got:
                    self._died(gen)
                return
            got = True
            self._feed(data)

    def _died(self, gen: int) -> None:
        """QEMU ended without a word: say so at once, not "console silent" after a timeout."""
        proc = self.instance.proc
        if gen != self._gen or proc is None or type(self.instance) is not QemuInstance:
            return  # stopped by us, or a simulated node, whose program is the test's own
        try:
            code = proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return
        if code and gen == self._gen:
            self._set_gone(
                DriverError(
                    f"{self.instance.argv()[0]} exited at once, with {describe_exit(code)}",
                    code="sim_setup_failed",
                )
            )

    # Observed with QEMU 10.0 (lm3s6965evb, mux'ed stdio console): the first chunk written to
    # a freshly started QEMU's console never reaches the guest, whatever its size. Prime it with a
    # NUL, which shells ignore, so the test's first command isn't lost. Not an ESP32: its UART
    # loses nothing, and the app reads the NUL as the start of its first line.
    PRIME = b"\x00"
    PRIME_SETTLE_S = 0.1
    # ESP-IDF's Unity menu drops what arrives just after its prompt (unity_gets empties the UART
    # first). A serial line is too slow to hit that; here the answer is there at once, and got
    # lost 20 times in 24. 20 ms was enough on a quiet machine.
    ESP_SETTLE_S = 0.1

    def _write(self, data: bytes) -> None:
        fd = self.instance.write_fd
        if self._fd is None or fd is None:
            raise DriverError(f"{self.name} node is not running", code="not_supported")
        if self.instance.target in esp_qemu.CHIPS:
            time.sleep(self.ESP_SETTLE_S)
            self.sent_at = here()  # a response time doesn't count the wait
        elif self.PRIME and not self._primed:
            os.write(fd, self.PRIME)
            time.sleep(self.PRIME_SETTLE_S)
            self._primed = True
        os.write(fd, data)


def describe_exit(code: int) -> str:
    if code & 0xFFFFFFFF == 0xC0000135:
        # short: a run's summary cuts a long reason
        return "status 0xC0000135: a DLL is missing. Set QEMU_BIN_PATH to another QEMU's folder"
    return f"status {code}"


class QemuPower:
    name = "qemu"

    def __init__(self, instance: QemuInstance, actions: ActionLog):
        self.instance = instance
        self.actions = actions

    def on(self) -> None:
        with self.actions.track(self.name, "on", self.instance.target):
            self.instance.start()

    def off(self) -> None:
        with self.actions.track(self.name, "off", self.instance.target):
            self.instance.stop()

    def cycle(self) -> None:
        with self.actions.track(self.name, "cycle", self.instance.target):
            self.instance.stop()
            self.instance.start()


class QemuFlash:
    name = "qemu"

    def __init__(self, instance: QemuInstance, actions: ActionLog):
        self.instance = instance
        self.actions = actions

    def flash(self, image: FlashImage) -> None:
        with self.actions.track(self.name, "flash"):
            if image.pick(".qemuboot.conf") is not None:
                self._yocto(image)
                return
            if self.instance.target in esp_qemu.CHIPS:
                self._esp(image)
                return
            kernel = image.pick("zephyr.elf", ".elf", ".exe", ".bin")
            if kernel is None:
                raise DriverError(
                    "no .elf in the artifact to boot in QEMU", code="sim_setup_failed"
                )
            self.instance.kernel = kernel
            if self.instance.powered:
                self.instance.stop(power_off=False)
                self.instance.start()  # like a real board: flashing resets into the new image

    def _yocto(self, image: FlashImage) -> None:
        from hillab.build import yocto

        inst = self.instance
        if image.build_dir is None:
            raise DriverError("the image has no build dir to boot from", code="sim_setup_failed")
        if inst.powered:
            inst.stop(power_off=False)
        try:
            argv, conf = yocto.boot_dir(
                image.files, image.build_dir, inst.target, inst.workdir / "boot"
            )
        except (OSError, subprocess.CalledProcessError) as e:
            raise DriverError(
                f"can't lay out the image for QEMU: {e}", code="sim_setup_failed"
            ) from e
        inst.command, inst.kernel, inst.boot = argv, conf, conf
        if inst.powered:
            inst.start()

    def _esp(self, image: FlashImage) -> None:
        inst = self.instance
        if inst.powered:
            inst.stop(power_off=False)
        into = inst.workdir / "boot"
        argv = esp_qemu.lay_out(image, inst.target, into)
        inst.command = argv
        inst.kernel = inst.boot = into / "flash.bin"
        if inst.powered:
            inst.start()

    def erase(self) -> None:
        self.instance.kernel = None

    def reset(self) -> None:
        with self.actions.track(self.name, "reset"):
            self.instance.stop(power_off=False)
            self.instance.start()

    def device_id(self) -> str | None:
        return f"qemu:{self.instance.target}"


def open_qemu(
    target: str,
    workdir: Path,
    attachments: Path | None,
    command: list[str] | None,
    actions: ActionLog | None = None,
    qemu_bin: str | None = None,
) -> tuple[StationHandle, QemuInstance]:
    actions = actions or ActionLog(path=attachments / "driver-actions.log" if attachments else None)
    inst = QemuInstance(target, workdir, actions, command, qemu_bin)
    console = QemuConsole(inst, attachments / "console-dut.log" if attachments else None, actions)
    console.open()
    node = Node(
        "dut",
        target,
        {"target": target, "provider": "qemu"},
        QemuPower(inst, actions),
        QemuFlash(inst, actions),
        console,
        actions,
    )
    return StationHandle(id=f"qemu/{target}", nodes={"dut": node}, actions=actions), inst

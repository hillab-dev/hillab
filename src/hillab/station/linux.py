"""Linux targets: the boot sequence and the shell (decision 0012, sections 4 and 5).

One state machine boots every Linux target, a board or QEMU, so both are verified the same way:

    off -> bootloader -> kernel -> login -> shell (-> network)

Each step waits for its own sign on the console with its own timeout. A step that doesn't come
names itself; every one is station-kind (a lab failure, ``broken``, never ``failed``):

* ``bootloader_timeout``: no bootloader banner after power-on, no prompt after stopping
  autoboot, or the bootloader ran but no kernel started.
* ``kernel_timeout``: no kernel on a target without a bootloader stage (QEMU's ``runqemu``
  starts the kernel itself).
* ``kernel_panic``: ``Kernel panic - not syncing`` at any point after the kernel started.
* ``unexpected_reset``: the bootloader's banner again after the kernel started (a board that lost
  power or reset mid-boot; its second boot's login prompt isn't taken for the first's).
* ``login_timeout``: the kernel started, but no login prompt.
* ``shell_timeout``: a login prompt, but ``root`` got no shell.
* ``ssh_unreachable``: a shell on the console, but SSH doesn't answer.

The bootloader is U-Boot unless the device's ``boot`` settings say otherwise (``Loader``); they
also replace any one pattern, key or timeout for a board that differs.

Images log ``root`` in without a password (Yocto's ``empty-root-password``). After login the
shell gets a prompt nothing else prints, and kernel messages stay off the console, so commands'
output can be cut out reliably.
"""

from __future__ import annotations

import base64
import contextlib
import re
import shlex
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hillab.station.drivers.base import ExpectTimeout

if TYPE_CHECKING:
    from hillab.station.inventory import Boot


@dataclass(frozen=True)
class Stage:
    name: str
    pattern: str
    timeout_s: float
    code: str


# U-Boot's banner (SPL's first on i.MX), its autoboot countdown and its prompt
BOOTLOADER = Stage("bootloader", r"U-Boot (?:SPL )?\d{4}\.\d{2}", 30, "bootloader_timeout")
AUTOBOOT_RX = r"Hit any key to stop autoboot"
UBOOT_PROMPT_RX = r"=> ?$"
UBOOT_PROMPT_TIMEOUT_S = 30
# barebox's banner ("barebox 2024.05.0 #1 ..."), its countdown ("Hit any to stop autoboot",
# "Hit m for menu or ctrl-c to stop autoboot"; older ones "any key") and its prompt: "barebox:" or
# "barebox@<board>:/ ", which ends in a colour reset when it's in colour
BAREBOX_BANNER_RX = r"barebox \d{4}\.\d{2}"
BAREBOX_AUTOBOOT_RX = r"Hit [^\r\n]{1,60}? to stop autoboot"
BAREBOX_PROMPT_RX = r"barebox(?:@[^\r\n]*)?:[^\r\n]*$"
# after U-Boot: the kernel; a board's U-Boot loads it in seconds, QEMU's TCG takes longer
KERNEL_AFTER_BOOTLOADER = Stage("kernel", r"Linux version \S+", 60, "bootloader_timeout")
KERNEL = Stage("kernel", r"Linux version \S+", 60, "kernel_timeout")
LOGIN = Stage("login", r"login: ?", 300, "login_timeout")
PANIC_RX = r"Kernel panic - not syncing[^\r\n]*"
PROMPT = "HL-SHELL# "
SHELL_TIMEOUT_S = 30


@dataclass(frozen=True)
class Loader:
    """What the boot sequence needs to know of a bootloader."""

    name: str
    banner: str
    autoboot: str
    interrupt: str  # sent to stop the countdown
    prompt: str
    command: str  # boots the installed image from the prompt


def loader(boot: Boot | None = None) -> Loader:
    """The bootloader a device's ``boot`` settings describe (None: U-Boot, as it usually is)."""
    if boot is not None and boot.bootloader == "barebox":
        # Ctrl-C stops the countdown whether it takes any key or only Ctrl-C; a newline doesn't
        base = Loader(
            "barebox", BAREBOX_BANNER_RX, BAREBOX_AUTOBOOT_RX, "\x03", BAREBOX_PROMPT_RX, "boot"
        )
    else:
        # any key; a newline also gives a fresh prompt
        base = Loader("U-Boot", BOOTLOADER.pattern, AUTOBOOT_RX, "\n", UBOOT_PROMPT_RX, "boot")
    if boot is None:
        return base
    return Loader(
        base.name,
        boot.banner or base.banner,
        boot.autoboot or base.autoboot,
        boot.interrupt or base.interrupt,
        boot.prompt or base.prompt,
        boot.command or base.command,
    )


def _limit(default: float, own: str | int | None) -> float:
    from hillab.util.timefmt import parse_duration

    return default if own is None else parse_duration(own)


def _stage(stage: Stage, pattern: str | None = None, timeout: str | int | None = None) -> Stage:
    """``stage`` with a board's own pattern or timeout, where it has one."""
    return replace(
        stage,
        pattern=pattern or stage.pattern,
        timeout_s=_limit(stage.timeout_s, timeout),
    )


def boot_limits(boot: Boot | None = None) -> tuple[float, float]:
    """The longest a board's ``boot`` settings let it take from power-on: to its bootloader's
    prompt, and to a root shell."""
    seq = BootSequence(None, boot=boot)
    return (
        2 * seq.banner.timeout_s + seq.prompt_timeout_s,  # the banner, then the countdown
        seq.banner.timeout_s
        + seq.kernel.timeout_s
        + seq.login.timeout_s
        + 3 * seq.shell_timeout_s,  # _log_in's steps
    )


class BootFailed(Exception):
    """A boot step that didn't come: ``code`` is its diagnosis (station kind)."""

    def __init__(self, code: str, message: str, stage: str):
        super().__init__(message)
        self.code = code
        self.stage = stage


@dataclass
class BootResult:
    """Seconds from power-on to each step reached, and in all."""

    reached: dict[str, float] = field(default_factory=dict)

    @property
    def total_s(self) -> float:
        return max(self.reached.values(), default=0.0)


# flash drivers that write a board through its bootloader: its boot shows that first
BOOTLOADER_FLASH = frozenset({"fastboot", "recovery"})


class BootSequence:
    """Boot one Linux target over its console: ``to_bootloader()`` (stop in the bootloader,
    to write an image), ``to_shell()`` (all the way to a root shell), or both in turn.

    ``bootloader``: the target has a bootloader stage to verify (a board); False for QEMU, whose
    ``runqemu`` starts the kernel itself. ``power`` is anything with ``on()``; None when the
    target is already powered (a QEMU instance that started when it was flashed). ``boot``: the
    device's own boot settings, if it has any.
    """

    def __init__(
        self,
        console: Any,
        power: Any = None,
        *,
        bootloader: bool = True,
        boot: Boot | None = None,
    ):
        self.console = console
        self.power = power
        self.bootloader = bootloader
        self.loader = loader(boot)
        self.banner = _stage(BOOTLOADER, self.loader.banner, boot and boot.bootloader_timeout)
        self.kernel = _stage(
            KERNEL_AFTER_BOOTLOADER if bootloader else KERNEL, None, boot and boot.kernel_timeout
        )
        self.login = _stage(LOGIN, boot and boot.login, boot and boot.login_timeout)
        self.prompt_timeout_s = _limit(UBOOT_PROMPT_TIMEOUT_S, boot and boot.prompt_timeout)
        self.shell_timeout_s = _limit(SHELL_TIMEOUT_S, boot and boot.shell_timeout)
        self.result = BootResult()
        self._t0: float | None = None
        self._kernel_started = False

    @classmethod
    def of(cls, node: Any) -> BootSequence:
        """The sequence for a station's node, with its device's boot settings."""
        return cls(
            node.console,
            node.power,
            bootloader=node.bootloader,
            boot=getattr(node, "boot", None),
        )

    # ------------------------------------------------------------------ steps
    def _start(self) -> None:
        if self._t0 is None:
            self._t0 = time.monotonic()
            # only what this power-on brings: a remote board's console here may still hold the
            # write's bootloader and recovery kernel, unread (the agent read them), which would be
            # taken for this boot's, and this boot's bootloader for a reset
            self.console.mark()
            if self.power is not None:
                # a board may already be running (at a prompt, in a recovery Linux): only a
                # power cycle brings the bootloader's banner. QEMU (no bootloader stage) is started.
                if self.bootloader and hasattr(self.power, "cycle"):
                    self.power.cycle()
                else:
                    self.power.on()

    def _reached(self, name: str) -> None:
        assert self._t0 is not None
        self.result.reached[name] = round(time.monotonic() - self._t0, 3)

    def _wait(self, stage: Stage) -> re.Match[str]:
        """The stage's sign, or a panic (once the kernel runs), whichever comes first."""
        rx = f"(?P<want>{stage.pattern})"
        if self._kernel_started:
            rx += f"|(?P<panic>{PANIC_RX})"
            if self.bootloader:
                rx += f"|(?P<reset>{self.banner.pattern})"
        try:
            m = self.console.expect(re.compile(rx, re.M), timeout=stage.timeout_s)
        except ExpectTimeout as e:
            raise BootFailed(
                stage.code, f"no {stage.name} within {stage.timeout_s:.0f}s ({e})", stage.name
            ) from e
        if m.groupdict().get("panic"):
            raise BootFailed("kernel_panic", m.group("panic").strip(), stage.name)
        if m.groupdict().get("reset"):
            raise BootFailed(
                "unexpected_reset",
                f"the board restarted while waiting for {stage.name} ({self.loader.name}'s banner "
                "again after the kernel started: lost power, or reset)",
                stage.name,
            )
        self._reached(stage.name)
        return m

    def to_bootloader(self) -> float:
        """Power on, wait for the bootloader, stop its autoboot and wait for its prompt. Returns
        the seconds from power-on; the target then sits there (send it commands with
        ``command()``)."""
        if not self.bootloader:
            raise ValueError("this target has no bootloader stage")
        self._start()
        self._wait(self.banner)
        self._wait(replace(self.banner, name="autoboot", pattern=self.loader.autoboot))
        self.console.send(self.loader.interrupt)
        prompt = Stage(
            "bootloader_prompt", self.loader.prompt, self.prompt_timeout_s, BOOTLOADER.code
        )
        self._wait(prompt)
        return self.result.total_s

    def command(self, command: str, timeout_s: float = 30) -> str:
        """Run a command at the bootloader's prompt; returns what it printed."""
        start = len(self.console.output)
        self.console.mark()
        self.console.send(command + "\n")
        try:
            self.console.expect(re.compile(self.loader.prompt, re.M), timeout=timeout_s)
        except ExpectTimeout as e:
            raise BootFailed(
                "bootloader_timeout",
                f"{self.loader.name} didn't finish {command!r} within {timeout_s:.0f}s ({e})",
                "bootloader",
            ) from e
        return self.console.output[start:]

    def to_shell(self, *, from_bootloader: bool = False) -> BootResult:
        """Boot to a root shell. From power-off by default; ``from_bootloader``: the target sits
        at the bootloader's prompt (after ``to_bootloader()``) and is told to ``boot``."""
        if from_bootloader:
            self.console.send(self.loader.command + "\n")
        else:
            self._start()
            if self.bootloader:
                self._wait(self.banner)
        self._wait(self.kernel)
        self._kernel_started = True
        self._wait(self.login)
        self._log_in()
        return self.result

    def _log_in(self) -> None:
        c = self.console
        stage = Stage("shell", "", self.shell_timeout_s, "shell_timeout")
        try:
            # a newline first: getty answers it with a fresh prompt, and whatever came before
            # (a console's primer byte, line noise) isn't taken for the user name
            c.send("\n")
            self._wait(Stage("shell", self.login.pattern, self.shell_timeout_s, stage.code))
            c.send("root\n")
            self._wait(Stage("shell", r"# ?$", self.shell_timeout_s, stage.code))
            # kernel messages off the console; a prompt nothing else prints
            c.send(f"dmesg -n 1; PS1='{PROMPT}'\n")
            self._wait(Stage("shell", re.escape(PROMPT), self.shell_timeout_s, stage.code))
        except BootFailed as e:
            if e.code in ("kernel_panic", "unexpected_reset"):
                raise
            raise BootFailed(
                "shell_timeout",
                f"no shell: each step after the login prompt has {self.shell_timeout_s:g}s ({e})",
                "shell",
            ) from e


class ShellError(Exception):
    """A shell that stopped answering (not a command that failed: that's its exit code)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Result:
    rc: int
    output: str

    def __iter__(self) -> Iterator[Any]:  # rc, out = shell.run(...)
        return iter((self.rc, self.output))

    @property
    def out(self) -> str:
        return self.output


class ConsoleShell:
    """Commands and small files over a logged-in console (after ``BootSequence.to_shell``).

    Each command ends by echoing its exit code behind a numbered marker; the console echoes the
    command line itself too, but there the marker is followed by ``$?``, not digits.
    """

    CHUNK = 768  # base64 characters per line sent: well under a tty's 4095-byte line limit

    def __init__(self, console: Any):
        self.console = console
        self._n = 0

    def run(self, command: str, timeout_s: float = 60) -> Result:
        self._n += 1
        marker = f"HL-RC-{self._n}"
        start = len(self.console.output)
        self.console.send(f"{command}; echo {marker}=$?\n")
        try:
            m = self.console.expect(rf"{marker}=(\d+)", timeout=timeout_s)
        except ExpectTimeout as e:
            raise ShellError(
                "shell_timeout", f"no answer to {command!r} within {timeout_s:.0f}s ({e})"
            ) from e
        text = self.console.output[start : m.start()]
        return Result(int(m.group(1)), _strip_echo(text, command, marker))

    def put(self, local: Path, remote: str, timeout_s: float = 120) -> None:
        """Copy a file to the target: base64, a line at a time, decoded there."""
        data = base64.b64encode(Path(local).read_bytes()).decode()
        tmp = f"{remote}.hl-b64"
        q = shlex.quote
        self._check(self.run(f": > {q(tmp)}"), f"can't write {remote}")
        for i in range(0, len(data), self.CHUNK):
            self._check(
                self.run(f"echo {data[i : i + self.CHUNK]} >> {q(tmp)}", timeout_s),
                f"copying {local.name}",
            )
        self._check(
            self.run(f"base64 -d {q(tmp)} > {q(remote)} && rm -f {q(tmp)}", timeout_s),
            f"decoding {remote} (is base64 in the image?)",
        )

    def get(self, remote: str, timeout_s: float = 120) -> bytes:
        """A file from the target, base64 over the console."""
        r = self.run(f"base64 {shlex.quote(remote)}", timeout_s)
        self._check(r, f"reading {remote}")
        return base64.b64decode("".join(r.output.split()))

    @staticmethod
    def _check(r: Result, what: str) -> None:
        if r.rc != 0:
            raise ShellError("command_failed", f"{what}: exit {r.rc}: {r.output.strip()[:200]}")


def _strip_echo(text: str, command: str, marker: str) -> str:
    """The command's output: without the console's echo of the command line and the prompt."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = [ln for ln in lines if marker not in ln and not ln.startswith(PROMPT)]
    while out and not out[0].strip():
        out.pop(0)
    return "\n".join(out).rstrip("\n") + ("\n" if any(o.strip() for o in out) else "")


# OpenSSH against Yocto's dropbear: root, no password ("none" auth, which dropbear allows for an
# empty password), a throwaway host key each boot
SSH_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "LogLevel=ERROR",
    "-o", "ConnectTimeout=5",
    # a board that loses power mid-transfer never closes the connection: without these ssh
    # waits on it until the caller's timeout (15 min in the power-cut drill, M6 step 5)
    "-o", "ServerAliveInterval=5",
    "-o", "ServerAliveCountMax=3",
)  # fmt: skip


def run_group(argv: list[str], timeout_s: float, **kw: Any) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` whose timeout kills the whole process group: what the command started
    too (ssh's ProxyCommand, oe-test's ssh and scp), not only the command, so nothing is left
    holding the board's link after a timeout."""
    import os
    import signal

    kw.setdefault("stdout", subprocess.PIPE)
    kw.setdefault("stderr", subprocess.PIPE)
    with subprocess.Popen(argv, text=True, errors="replace", start_new_session=True, **kw) as proc:
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as e:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            raise subprocess.TimeoutExpired(argv, timeout_s, output=out, stderr=err) from e
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


class SshShell:
    """Commands and files over SSH (decision 0012, section 5): for targets with a network."""

    def __init__(self, host: str, *, user: str = "root", port: int = 22):
        self.host = host
        self.user = user
        self.port = port

    def _ssh(self) -> list[str]:
        return ["ssh", *SSH_OPTIONS, "-p", str(self.port), f"{self.user}@{self.host}"]

    def run(self, command: str, timeout_s: float = 60) -> Result:
        try:
            p = run_group([*self._ssh(), command], timeout_s)
        except subprocess.TimeoutExpired as e:
            raise ShellError(
                "shell_timeout", f"no answer to {command!r} within {timeout_s:.0f}s"
            ) from e
        if p.returncode == 255:  # ssh's own failure, not the command's
            raise ShellError("ssh_unreachable", f"ssh {self.host}: {p.stderr.strip()[:200]}")
        return Result(p.returncode, p.stdout)

    def wait_reachable(self, timeout_s: float = 60) -> float:
        """Until SSH answers; ``ssh_unreachable`` (station kind) if it doesn't in time."""
        t0 = time.monotonic()
        last = ""
        while time.monotonic() - t0 < timeout_s:
            try:
                if self.run("true", timeout_s=15).rc == 0:
                    return time.monotonic() - t0
            except ShellError as e:
                last = str(e)
            time.sleep(1)
        raise BootFailed(
            "ssh_unreachable",
            f"SSH to {self.host} didn't answer within {timeout_s:.0f}s ({last or 'no answer'})",
            "network",
        )

    def _scp(self, args: list[str], timeout_s: float) -> None:
        # -O: the scp protocol; dropbear has no sftp server for scp's default
        cmd = ["scp", "-O", *SSH_OPTIONS, "-P", str(self.port), *args]
        try:
            p = run_group(cmd, timeout_s)
        except subprocess.TimeoutExpired as e:
            raise ShellError("shell_timeout", f"scp didn't finish within {timeout_s:.0f}s") from e
        if p.returncode != 0:
            code = "ssh_unreachable" if p.returncode == 255 else "command_failed"
            raise ShellError(code, f"scp: {p.stderr.strip()[:200]}")

    def _target(self, remote: str) -> str:
        # an IPv6 address (the recovery link's fe80::...%usb0) in brackets, or scp takes the
        # first colon for the end of the host
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.user}@{host}:{remote}"

    def put(self, local: Path, remote: str, timeout_s: float = 300) -> None:
        self._scp([str(local), self._target(remote)], timeout_s)

    def get(self, remote: str, local: Path, timeout_s: float = 300) -> None:
        self._scp([self._target(remote), str(local)], timeout_s)

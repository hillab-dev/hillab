"""``dut.shell``: commands and files on a Linux node (decision 0025, section 5; D60).

::

    rc, out = dut.shell.run("uname -r")
    dut.shell.run_ok("systemctl is-active app")      # raises command_failed on a non-zero exit
    dut.shell.put(Path("fixture.bin"), "/tmp/fixture.bin")
    data = dut.shell.get("/var/log/app.log")

The way there is a transport (``ShellTransport``: ``run``, ``put``, ``get``), chosen on first
use, first that applies:

1. the flash driver's own, then the console driver's: a driver with a ``shell_transport()``
   method that returns one (adb, telnet: a way core doesn't know). None means "not on this node";
2. SSH, when the station has a network link to the board (its flash driver gives one with
   ``ssh_host()``: the FRDM-IMX93's USB network, decision 0012);
3. the console, which must be at a logged-in Linux shell (after booting it:
   ``station.linux.BootSequence``).

A node with none of them has no shell.

Errors are driver errors, diagnosed as any other: ``ssh_unreachable`` is the station's (the link
to the board); ``shell_timeout`` (the command didn't finish) and ``command_failed`` (``run_ok``)
are the code's; ``no_shell`` is the test's (it asked a node without one).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from hillab.station.drivers.base import DriverError
from hillab.station.linux import ConsoleShell, Result, ShellError, SshShell
from hillab.util.timefmt import parse_duration

__all__ = ["ConsoleTransport", "NodeShell", "Result", "ShellTransport", "SshTransport"]


@runtime_checkable
class ShellTransport(Protocol):
    """A way to a node's shell. ``via`` names it (``ssh``, ``console``, ``adb``...: shown as
    ``dut.shell.via``). Timeouts are seconds. A transport that stops answering raises
    ``ShellError`` (``shell_timeout``, ``ssh_unreachable``, or a code of its own); a command's
    non-zero exit is its answer, in the ``Result``."""

    via: str

    def run(self, command: str, timeout_s: float) -> Result: ...

    def put(self, local: Path, remote: str, timeout_s: float) -> None: ...

    def get(self, remote: str, timeout_s: float) -> bytes: ...


class SshTransport:
    """Over SSH to the board's address on this host's link to it."""

    via = "ssh"

    def __init__(self, host: str):
        self.ssh = SshShell(host)

    def run(self, command: str, timeout_s: float) -> Result:
        return self.ssh.run(command, timeout_s)

    def put(self, local: Path, remote: str, timeout_s: float) -> None:
        self.ssh.put(local, remote, timeout_s)

    def get(self, remote: str, timeout_s: float) -> bytes:
        with tempfile.TemporaryDirectory(prefix="hl-shell-") as d:
            local = Path(d) / "file"
            self.ssh.get(remote, local, timeout_s)
            return local.read_bytes()


class ConsoleTransport:
    """Over a console at a logged-in shell (markers and base64: ``ConsoleShell``)."""

    via = "console"

    def __init__(self, console: Any):
        self.console = ConsoleShell(console)

    def run(self, command: str, timeout_s: float) -> Result:
        return self.console.run(command, timeout_s)

    def put(self, local: Path, remote: str, timeout_s: float) -> None:
        self.console.put(local, remote, timeout_s)

    def get(self, remote: str, timeout_s: float) -> bytes:
        return self.console.get(remote, timeout_s)


def _seconds(timeout: str | float) -> float:
    s = parse_duration(timeout)
    if s <= 0:
        raise ValueError(f"shell timeout must be positive, not {timeout!r}")
    return s


def _driver_error(e: ShellError) -> DriverError:
    return DriverError(str(e), code=e.code)


def _driver_transport(node: Any) -> ShellTransport | None:
    """A transport the node's flash driver, else its console driver, offers."""
    for attr in ("_flash", "_console"):
        driver = getattr(node, attr, None)
        offer = getattr(driver, "shell_transport", None)
        if not callable(offer):
            continue
        if attr == "_console":
            driver = node.console  # opened, as for the console transport
            offer = driver.shell_transport
        transport = offer()
        if transport is None:
            continue
        if not isinstance(transport, ShellTransport) or not getattr(transport, "via", None):
            raise DriverError(
                f"node {node.role!r}: {getattr(driver, 'name', attr)!r}'s shell_transport() "
                "gave no transport (needs via, run, put and get)",
                code="bad_config",
            )
        return transport
    return None


class NodeShell:
    """A node's shell; the way there (``via``) is chosen on first use."""

    def __init__(self, node: Any):
        self._node = node
        self._impl: ShellTransport | None = None
        self.via: str | None = None

    def _shell(self) -> ShellTransport:
        if self._impl is not None:
            return self._impl
        node = self._node
        impl = _driver_transport(node)
        if impl is None and hasattr(getattr(node, "_flash", None), "ssh_host"):
            impl = SshTransport(node.network_host())
        elif impl is None and getattr(node, "has_console", False):
            impl = ConsoleTransport(node.console)
        if impl is None:
            raise DriverError(
                f"node {node.role!r} has no shell: no network link to its board and no console",
                code="no_shell",
            )
        self._impl, self.via = impl, impl.via
        return impl

    def run(self, command: str, timeout: str | float = "60s") -> Result:
        """``(rc, out)``: a non-zero exit is the command's answer, not an error."""
        try:
            return self._shell().run(command, _seconds(timeout))
        except ShellError as e:
            raise _driver_error(e) from e

    def run_ok(self, command: str, timeout: str | float = "60s") -> str:
        """The output; a non-zero exit raises ``command_failed`` (the code's)."""
        r = self.run(command, timeout)
        if r.rc != 0:
            raise DriverError(
                f"{command!r} exited {r.rc}: {r.output.strip()[-500:]}", code="command_failed"
            )
        return r.output

    def put(self, local: Path | str, remote: str, timeout: str | float = "300s") -> None:
        try:
            self._shell().put(Path(local), remote, _seconds(timeout))
        except ShellError as e:
            raise _driver_error(e) from e

    def get(self, remote: str, timeout: str | float = "300s") -> bytes:
        try:
            return self._shell().get(remote, _seconds(timeout))
        except ShellError as e:
            raise _driver_error(e) from e

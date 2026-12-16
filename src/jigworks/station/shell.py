"""``dut.shell``: commands and files on a Linux node (decision 0025, section 5; D60).

::

    rc, out = dut.shell.run("uname -r")
    dut.shell.run_ok("systemctl is-active app")      # raises command_failed on a non-zero exit
    dut.shell.put(Path("fixture.bin"), "/tmp/fixture.bin")
    data = dut.shell.get("/var/log/app.log")

Over SSH when the station has a network link to the board (its flash driver gives one: the
FRDM-IMX93's USB network, decision 0012), else over the console, which must be at a logged-in
Linux shell (after booting it: ``station.linux.BootSequence``). A node with neither has no shell.

Errors are driver errors, diagnosed as any other: ``ssh_unreachable`` is the station's (the link
to the board); ``shell_timeout`` (the command didn't finish) and ``command_failed`` (``run_ok``)
are the code's; ``no_shell`` is the test's (it asked a node without one).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from jigworks.station.drivers.base import DriverError
from jigworks.station.linux import ConsoleShell, Result, ShellError, SshShell
from jigworks.util.timefmt import parse_duration

__all__ = ["NodeShell", "Result"]


def _seconds(timeout: str | float) -> float:
    s = parse_duration(timeout)
    if s <= 0:
        raise ValueError(f"shell timeout must be positive, not {timeout!r}")
    return s


def _driver_error(e: ShellError) -> DriverError:
    return DriverError(str(e), code=e.code)


class NodeShell:
    """A node's shell; the way there (``via``: ``ssh`` or ``console``) is chosen on first use."""

    def __init__(self, node: Any):
        self._node = node
        self._impl: SshShell | ConsoleShell | None = None
        self.via: str | None = None

    def _shell(self) -> SshShell | ConsoleShell:
        if self._impl is not None:
            return self._impl
        node = self._node
        if hasattr(getattr(node, "_flash", None), "ssh_host"):
            self._impl, self.via = SshShell(node.network_host()), "ssh"
        elif getattr(node, "has_console", False):
            self._impl, self.via = ConsoleShell(node.console), "console"
        else:
            raise DriverError(
                f"node {node.role!r} has no shell: no network link to its board and no console",
                code="no_shell",
            )
        return self._impl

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
        shell = self._shell()
        try:
            if isinstance(shell, ConsoleShell):
                return shell.get(remote, _seconds(timeout))
            with tempfile.TemporaryDirectory(prefix="jw-shell-") as d:
                local = Path(d) / "file"
                shell.get(remote, local, _seconds(timeout))
                return local.read_bytes()
        except ShellError as e:
            raise _driver_error(e) from e

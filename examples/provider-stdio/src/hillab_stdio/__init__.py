"""A HIL Lab provider for simulators whose UART is on standard input and output.

A separately installed package, as any team's own provider would be. The variant says how to
start the simulator, and the test drives it as it would a board::

    tests:
      - id: smoke
        build: app
        entry: tests/smoke.py:test
        variants:
          sim:
            provider: stdio
            with: { command: [my-sim, --load, "{image}"] }

Settings (``with:``): ``command``, the simulator's argv, where ``{image}`` is the build's file
and ``{plan}`` the plan's directory; ``image``, the ending of the file to load (``.elf``).

The parts: ``Simulator`` owns the process, three small drivers (power, flash, console) work on
it, and ``StdioProvider.open`` puts them together for an attempt.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hillab.station.children import register
from hillab.station.drivers.base import ActionLog, Console, DriverError, FlashImage
from hillab.station.handle import Node, StationHandle
from hillab.station.providers.base import Opened, Opening

__all__ = ["Simulator", "StdioProvider", "StdioSettings"]

STOP_TIMEOUT_S = 5.0


class StdioSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(min_length=1, description="The simulator's argv")
    image: str = Field(default=".elf", description="The ending of the build's file to load")

    @field_validator("command")
    @classmethod
    def _loads_the_image(cls, command: list[str]) -> list[str]:
        if not any("{image}" in arg for arg in command):
            raise ValueError("needs {image}, where the simulator takes the build's file")
        return command


class Simulator:
    """The simulator's process: started when the board has both power and an image."""

    def __init__(self, command: list[str], workdir: Path):
        self.command = command
        self.workdir = workdir
        self.image: Path | None = None
        self.powered = False
        self.console: StdioConsole | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None

    def start(self) -> None:
        if not self.powered or self.image is None or self._proc is not None:
            return
        self.workdir.mkdir(parents=True, exist_ok=True)
        argv = [arg.replace("{image}", str(self.image)) for arg in self.command]
        try:
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=self.workdir,
                start_new_session=True,  # its own process group, so stop() reaches its children
            )
        except OSError as e:
            raise DriverError(f"can't start {argv[0]}: {e}", code="sim_setup_failed") from e
        # If the test is killed at its timeout, stop() never runs: HIL Lab stops what's in here.
        register(self._proc.pid, "stdio")
        self._reader = threading.Thread(target=self._read, args=(self._proc,), daemon=True)
        self._reader.start()

    def _read(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        while data := os.read(proc.stdout.fileno(), 4096):
            if self.console is not None:
                self.console.feed(data)

    def write(self, data: bytes) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise DriverError("the simulated board is off, or has no image", code="not_supported")
        # A simulator that ended by itself is firmware that crashed. As with a board, what's sent
        # is lost, and the test fails when no answer comes.
        with contextlib.suppress(BrokenPipeError):
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

    def stop(self) -> bool:
        """Stop the process and what it started. False if it's still running."""
        proc = self._proc
        if proc is None:
            return True
        for sig in (signal.SIGTERM, signal.SIGKILL):
            # macOS answers EPERM for a group that has just exited
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, sig)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=STOP_TIMEOUT_S)
                break
        else:
            return False
        if self._reader is not None:
            self._reader.join(timeout=1)  # its last output comes before the next boot's
        if proc.stdin is not None:
            with contextlib.suppress(BrokenPipeError):
                proc.stdin.close()
        self._proc = None
        return True


class StdioPower:
    name = "stdio"

    def __init__(self, sim: Simulator, actions: ActionLog):
        self.sim = sim
        self.actions = actions

    def on(self) -> None:
        with self.actions.track(self.name, "on"):
            self.sim.powered = True
            self.sim.start()

    def off(self) -> None:
        with self.actions.track(self.name, "off"):
            self.sim.powered = False
            self.sim.stop()

    def cycle(self) -> None:
        self.off()
        self.on()


class StdioFlash:
    name = "stdio"

    def __init__(self, sim: Simulator, suffix: str, actions: ActionLog):
        self.sim = sim
        self.suffix = suffix
        self.actions = actions

    def flash(self, image: FlashImage) -> None:
        with self.actions.track(self.name, "flash"):
            path = image.pick(self.suffix)
            if path is None:
                raise DriverError(
                    f"no *{self.suffix} file in the build's artifact", code="sim_setup_failed"
                )
            self.sim.stop()
            self.sim.image = path
            self.sim.start()  # like a board: with power on, flashing boots the new image

    def erase(self) -> None:
        with self.actions.track(self.name, "erase"):
            self.sim.stop()
            self.sim.image = None

    def reset(self) -> None:
        with self.actions.track(self.name, "reset"):
            self.sim.stop()
            self.sim.start()

    def device_id(self) -> str | None:
        return None


class StdioConsole(Console):
    """HIL Lab's ``Console`` does the buffering, ``expect`` and the log. This gives it bytes."""

    name = "stdio"

    def __init__(self, sim: Simulator, log_path: Path, actions: ActionLog):
        super().__init__(log_path, actions)
        self.sim = sim
        sim.console = self

    def feed(self, data: bytes) -> None:
        self._feed(data)

    def _write(self, data: bytes) -> None:
        self.sim.write(data)


class StdioProvider:
    name = "stdio"
    kind = "emulated"
    Settings = StdioSettings

    def requires(self, target: str | None) -> list[Any]:
        return []  # any machine that has the simulator

    # No realizes(): which targets work depends on the simulator, so the variant says.

    def open(self, ctx: Opening) -> Opened:
        settings = ctx.settings
        assert isinstance(settings, StdioSettings)
        command = [arg.replace("{plan}", str(ctx.spec.plan_root)) for arg in settings.command]
        if shutil.which(command[0]) is None:
            raise DriverError(f"{command[0]} not found on PATH", code="sim_setup_failed")

        workdir = ctx.workdir("stdio")
        actions = ActionLog(path=ctx.attachments / "driver-actions.log")
        sim = Simulator(command, workdir)
        console = StdioConsole(sim, ctx.attachments / "console-dut.log", actions)
        console.open()
        node = Node(
            "dut",
            ctx.spec.target,
            {"target": ctx.spec.target or "", "provider": self.name},
            StdioPower(sim, actions),
            StdioFlash(sim, settings.image, actions),
            console,
            actions,
        )
        handle = StationHandle(
            id=f"stdio/{ctx.spec.target or 'sim'}", nodes={"dut": node}, actions=actions
        )

        def stop() -> list[str]:
            if not sim.stop():
                return ["simulator"]
            shutil.rmtree(workdir, ignore_errors=True)
            return []

        return Opened(handle, stop)

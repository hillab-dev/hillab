"""A HIL Lab build system for CMake projects.

A separately installed package, as any team's own build system would be. For each target it
configures the build's ``source`` and builds it, and keeps the ELF, binary and hex files at the
top of the build directory.

Plan::

    builds:
      - id: app
        system: cmake
        targets: [stm32f4_disco, nucleo_f411re]
        with: { preset: release, jobs: 8 }

Settings (``with:``): ``preset``, a configure preset from the project's ``CMakePresets.json``;
``target_variable``, the CMake variable that gets the target's name (``BOARD``); ``jobs``, how
many compile jobs to run at once.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hillab.build.systems import BaseBuildSystem
from hillab.placement import Requirement

__all__ = ["CMake", "CMakeSettings"]


class CMakeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: str | None = Field(default=None, description="A configure preset of the project")
    target_variable: str = Field(
        default="BOARD",
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="The CMake variable that gets the target's name",
    )
    jobs: int | None = Field(default=None, ge=1, description="Compile jobs to run at once")


class CMake(BaseBuildSystem):
    name = "cmake"
    runner = "cmake"
    tool_name = "cmake"
    # The top of the build directory only: CMake leaves .bin files of its own in CMakeFiles/.
    default_artifacts = ("*.elf", "*.bin", "*.hex")
    Settings = CMakeSettings

    def command(
        self,
        build: Any,
        target: str,
        build_dir: Path,
        source: Path,
        plan_root: Path | None = None,
        workspace: Path | None = None,
        settings: Any = None,
    ) -> list[str]:
        configure = ["cmake", "-S", str(source), "-B", str(build_dir)]
        if settings.preset:
            configure += ["--preset", settings.preset]  # -B wins over the preset's binaryDir
        configure += [f"-D{settings.target_variable}={target}", *build.extra_args]
        compile_ = ["cmake", "--build", str(build_dir)]
        if settings.jobs:
            compile_ += ["--parallel", str(settings.jobs)]
        # One argv for two steps. The shell exits 127 when there's no cmake, which HIL Lab
        # reports as a missing tool (broken), not a failed build.
        return ["sh", "-c", f"{shlex.join(configure)} && {shlex.join(compile_)}"]

    def tool_versions(self) -> dict[str, str]:
        """CMake's version, for the run's provenance."""
        try:
            out = subprocess.run(
                ["cmake", "--version"], capture_output=True, text=True, timeout=10, check=False
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return {}
        m = re.search(r"cmake version (\S+)", out)
        return {"cmake": m.group(1)} if m else {}

    def preflight(self, plan_root: Path) -> str | None:
        return None if shutil.which("cmake") else "cmake isn't on PATH"

    def requirements(self, target: str | None, in_container: bool) -> list[Requirement]:
        if in_container:
            return []  # the image has it
        return [Requirement("tool", "cmake", "a CMake build", hint="install CMake")]

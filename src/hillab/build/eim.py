"""ESP-IDF installed with Espressif's Installation Manager (``eim``), on any system.

It lays its tools out differently from ESP-IDF's ``install.sh``, so ``idf_tools.py export`` doesn't
find them. What it leaves instead: ``eim_idf.json``, with a record per installed ESP-IDF, and an
activation script for each, which prints the variables it would set when run with ``-e``.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hillab.util import hostos


@dataclass(frozen=True)
class Installed:
    path: Path  # the ESP-IDF
    python: Path
    tools: Path
    activation: Path

    def variables(self) -> dict[str, str]:
        """What activating it would set; ``PATH`` is only what goes in front. Raises
        ``OSError`` or ``subprocess.SubprocessError``."""
        shell = (
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
            if hostos.WINDOWS
            else ["sh"]
        )
        out = subprocess.run(
            [*shell, str(self.activation), "-e"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout
        found = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        found.pop("SYSTEM_PATH", None)  # the PATH there was when it was installed
        return found


def _records() -> Path:
    default = Path("C:/Espressif/tools") if hostos.WINDOWS else Path.home() / ".espressif" / "tools"
    tools = os.environ.get("IDF_TOOLS_PATH")
    own = Path(tools) / "eim_idf.json" if tools else None
    return own if own is not None and own.is_file() else default / "eim_idf.json"


def installed() -> list[Installed]:
    """Every ESP-IDF ``eim`` has finished installing, the selected one first."""
    try:
        data: Any = json.loads(_records().read_text(encoding="utf-8"))
        entries = sorted(
            data["idfInstalled"], key=lambda e: e.get("id") != data.get("idfSelectedId")
        )
        return [
            Installed(
                Path(e["path"]),
                Path(e["python"]),
                Path(e["idfToolsPath"]),
                Path(e["activationScript"]),
            )
            for e in entries
            if e.get("status", "finished") == "finished"
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []  # none, or a format we don't know


def find(root: Path) -> Installed | None:
    """The record of the ESP-IDF at ``root``, if ``eim`` installed it."""
    at = root.resolve()
    return next((i for i in installed() if i.path.resolve() == at), None)

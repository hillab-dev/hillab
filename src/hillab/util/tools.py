"""Find external tools: on PATH, or next to HIL Lab's own Python (a venv's bin/, where pip puts
west, esptool and pyocd even when the venv isn't activated).

On Windows (decision 0038, D76) a tool may have another name (SEGGER's ``JLinkExe`` is
``JLink.exe``) and a vendor's own folder that isn't on PATH (SEGGER's, Nordic's nrfutil)."""

from __future__ import annotations

import glob
import os
import shutil
import sys

# Linux and macOS names -> Windows names
WINDOWS_NAMES = {
    "JLinkExe": "JLink",
    "JLinkGDBServerCLExe": "JLinkGDBServerCL",
    "JLinkRTTClientExe": "JLinkRTTClient",
}


def _windows_dirs() -> list[str]:
    """Vendor folders searched after PATH on Windows, newest SEGGER first."""
    out: list[str] = []
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
        if base:
            out += sorted(glob.glob(os.path.join(base, "SEGGER", "JLink*")), reverse=True)
    home = os.path.expanduser("~")
    out += [os.path.join(home, ".nrfutil", "bin")]
    return [d for d in out if os.path.isdir(d)]


def which(name: str) -> str | None:
    if sys.platform == "win32":
        name = WINDOWS_NAMES.get(name, name)
    found = shutil.which(name) or shutil.which(name, path=os.path.dirname(sys.executable))
    if found or sys.platform != "win32":
        return found
    dirs = _windows_dirs()
    return shutil.which(name, path=os.pathsep.join(dirs)) if dirs else None


def tool(name: str) -> str:
    """The path to ``name`` if it can be found, else ``name`` (so errors still name the tool)."""
    return which(name) or name

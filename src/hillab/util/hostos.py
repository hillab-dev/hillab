"""What differs between the operating systems HIL Lab runs on (decision 0038, D73).

The rest of HIL Lab calls these and doesn't test ``sys.platform`` itself. On Windows, only the
agent and the CLI's client commands run (D71); the rest refuse through ``posix_only``.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal

WINDOWS = sys.platform == "win32"

# Windows locks byte ranges, and a locked byte can't be read by another process. The lock files
# hold their holder ("pid 123") for others to read, so the lock is one byte far past the end.
_LOCK_OFFSET = 1 << 30


def lock(fd: int, *, shared: bool = False, blocking: bool = True) -> bool:
    """Lock an open file. True when locked; False when ``blocking`` is off and another process
    holds it. Windows has no shared lock: ``shared`` is exclusive there (an audit chain's
    readers, which only the coordinator has, take turns)."""
    if sys.platform == "win32":
        return _win_lock(fd, blocking)
    else:
        import fcntl

        op = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        try:
            fcntl.flock(fd, op if blocking else op | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def unlock(fd: int) -> None:
    if sys.platform == "win32":
        _win_unlock(fd)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _win_lock(fd: int, blocking: bool) -> bool:
    assert sys.platform == "win32"
    import msvcrt

    where = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        while True:
            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if not blocking:
                    return False
                time.sleep(0.05)
    finally:
        os.lseek(fd, where, os.SEEK_SET)


def _win_unlock(fd: int) -> None:
    assert sys.platform == "win32"
    import msvcrt

    where = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass  # not locked
    finally:
        os.lseek(fd, where, os.SEEK_SET)


def pid_alive(pid: int) -> bool:
    """Whether a process with this id exists. Never ``os.kill(pid, 0)`` on Windows: there it
    terminates the process."""
    if pid <= 0:
        return False
    if WINDOWS:
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists; it's another user's
    return True


def _win_pid_alive(pid: int) -> bool:
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    process_query_limited_information, still_active, error_access_denied = 0x1000, 259, 5
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return ctypes.get_last_error() == error_access_denied  # exists, but not ours to query
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


Kind = Literal["data", "config", "state"]
_XDG = {
    "data": ("XDG_DATA_HOME", (".local", "share")),
    "config": ("XDG_CONFIG_HOME", (".config",)),
    "state": ("XDG_STATE_HOME", (".local", "state")),
}


def user_dir(kind: Kind) -> Path:
    """HIL Lab's directory of this kind for the current user: the XDG directories on Linux and
    macOS; under ``%LOCALAPPDATA%\\hillab`` on Windows (data is the home itself; config and
    state are folders in it). Not roaming: it holds tokens and machine-specific state."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA")
        root = (Path(local) if local else Path.home() / "AppData" / "Local") / "hillab"
        return root if kind == "data" else root / kind
    var, default = _XDG[kind]
    xdg = os.environ.get(var)
    return (Path(xdg).expanduser() if xdg else Path.home().joinpath(*default)) / "hillab"


def mine(st: os.stat_result) -> bool:
    """Whether a file is this user's. On Windows, ``st_uid`` is always 0; the temporary
    directory it's used on is per-user there already."""
    if sys.platform == "win32":
        return True
    return st.st_uid == os.getuid()


def locks_dir() -> Path:
    """Host-wide station locks for this user (two homes must never drive one board)."""
    if sys.platform == "win32":
        import getpass

        return Path(tempfile.gettempdir()) / f"hillab-locks-{getpass.getuser()}"
    return Path("/tmp") / f"hillab-locks-{os.getuid()}"


def posix_only(what: str) -> None:
    """Refuse, with one line and exit status 2, what HIL Lab doesn't run on Windows (D71)."""
    if WINDOWS:
        print(
            f"{what} runs on Linux or macOS; on Windows, use WSL or a container. "
            "Here, HIL Lab runs the agent (hillab agent, without --builds, --runs or "
            "--sandbox) and the client commands with --url.",
            file=sys.stderr,
        )
        raise SystemExit(2)

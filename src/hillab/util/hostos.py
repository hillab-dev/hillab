"""What differs between the operating systems HIL Lab runs on (decision 0038, D73).

The rest of HIL Lab calls these and doesn't test ``sys.platform`` itself. On Windows, local
runs, the agent and the CLI's client commands run (decision 0042); the rest refuse through
``posix_only``.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal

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


O_BINARY: int = getattr(os, "O_BINARY", 0)  # Windows: no newline translation by os.read/write


def pread(fd: int, n: int, offset: int) -> bytes:
    """``os.pread``. Windows has none: there it moves the file's position, so the caller must be
    the only one using ``fd``."""
    if sys.platform != "win32":
        return os.pread(fd, n, offset)
    os.lseek(fd, offset, os.SEEK_SET)
    return os.read(fd, n)


def pwrite(fd: int, data: bytes, offset: int) -> int:
    """``os.pwrite``, with ``pread``'s limit on Windows."""
    if sys.platform != "win32":
        return os.pwrite(fd, data, offset)
    os.lseek(fd, offset, os.SEEK_SET)
    return os.write(fd, data)


def others_can_read(st: os.stat_result) -> bool:
    """Whether a file's mode lets other users at it. On Windows the mode says nothing (access
    lists do), so this is False there."""
    return not WINDOWS and bool(st.st_mode & 0o077)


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


def open_page(path: Path) -> bool:
    """Open a local HTML file as a double-click on it would. False when this machine can't: no
    display (an SSH session, a server), or nothing to open it with."""
    if sys.platform == "win32":
        try:
            os.startfile(path)
        except OSError:
            return False
        return True
    if sys.platform == "darwin":
        opener = "open"
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        opener = "xdg-open"
    else:
        return False  # xdg-open would start a text browser in this terminal, if there is one
    try:
        proc = subprocess.Popen(
            [opener, str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # Ctrl+C here leaves the browser alone
        )
    except OSError:
        return False
    try:
        return proc.wait(timeout=5) == 0
    except subprocess.TimeoutExpired:
        return True  # xdg-open can last as long as the browser it started


def posix_only(what: str) -> None:
    """Refuse, with one line and exit status 2, what HIL Lab doesn't run on Windows."""
    if WINDOWS:
        print(
            f"{what} runs on Linux or macOS. On Windows, HIL Lab has hillab run, "
            "the agent (hillab agent, without --builds, --runs or --sandbox) and the client "
            "commands with --url.",
            file=sys.stderr,
        )
        raise SystemExit(2)


def windows_problems() -> list[str]:
    """What about this Windows host the docs say isn't supported. The agent warns of each and
    runs all the same: these are untried, not known to fail. Empty on other systems."""
    if sys.platform != "win32":
        return []
    return judge_windows(
        sys.getwindowsversion().build, _win_native_arm(), sys.version_info[:2], sys.base_prefix
    )


def judge_windows(build: int, arm: bool, python: tuple[int, int], prefix: str) -> list[str]:
    out = []
    if build < 22000:  # Windows 11's first build
        out.append(f"Windows build {build} is older than Windows 11, the one HIL Lab supports")
    if arm:
        out.append("HIL Lab doesn't support Windows on ARM")
    if "\\windowsapps\\" in prefix.lower() + "\\":
        out.append("HIL Lab doesn't support the Microsoft Store's Python: use Python 3.12 from uv")
    elif python < (3, 12):
        out.append(
            f"HIL Lab is tested on Windows with Python 3.12, not {python[0]}.{python[1]}: "
            "use Python 3.12 from uv"
        )
    return out


def _win_native_arm() -> bool:
    """Whether the machine itself is ARM64, also under an x64 Python that Windows emulates
    (``platform.machine()`` may then say AMD64)."""
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    process, native = wintypes.USHORT(), wintypes.USHORT()
    try:
        k.IsWow64Process2.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.USHORT),) * 2
        ok = k.IsWow64Process2(k.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native))
    except AttributeError:  # before Windows 10 1709
        return False
    return bool(ok) and native.value == 0xAA64  # IMAGE_FILE_MACHINE_ARM64


# --------------------------------------------------------------- tools in their own group (D73)
#
# A tool (west flash -> nrfutil -> JLink) is started in its own group so that stopping it stops
# what it started. POSIX: a new session, killed with killpg. Windows: a new process group (for
# CTRL_BREAK) in a Job Object; it's started suspended and resumed once in the job, so no child
# escapes before. Killing it terminates the job: grandchildren too.

_jobs: dict[int, int] = {}  # pid -> its Job Object's handle (Windows)
_jobs_lock = threading.Lock()


def group_popen_kwargs() -> dict[str, Any]:
    """``subprocess.Popen`` arguments that start a tool in its own group; then call
    ``group_started`` with the process."""
    if sys.platform == "win32":
        return {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED,
        }
    return {"start_new_session": True}


_CREATE_SUSPENDED = 0x00000004


def group_started(proc: subprocess.Popen[Any]) -> None:
    """Right after ``Popen(..., **group_popen_kwargs())``. Windows: put the process in a Job
    Object and let it run. Elsewhere: nothing."""
    if sys.platform == "win32":
        _win_job_start(proc)


def kill_group(target: subprocess.Popen[Any] | int, *, graceful: bool = False) -> None:
    """Stop a tool and what it started: ``target`` is the process (or a pid) that leads its group.
    ``graceful``: ask it (SIGTERM; CTRL_BREAK on Windows), else kill. A group that's gone is fine."""
    pid = target if isinstance(target, int) else target.pid
    if sys.platform == "win32":
        _win_kill_group(pid, graceful)
        return
    try:
        os.killpg(pid, signal.SIGTERM if graceful else signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # gone; or (macOS) exited, awaiting reaping
        if not isinstance(target, int) and not graceful:
            with contextlib.suppress(OSError):
                target.kill()


# ------------------------------------------------------- stopping what the main thread is doing
# On Windows no signal but SIGINT wakes ``time.sleep``, there's no SIGALRM, and CTRL_BREAK needs a
# console the two processes share. So a thread there raises SIGINT in its own process, and the
# handler runs what the thread left here.
_for_main: deque[Callable[[], None]] = deque()


def _win_in_main(fn: Callable[[], None]) -> None:
    """Run ``fn`` in the main thread as soon as it runs Python code, waking a ``time.sleep``."""
    _for_main.append(fn)
    signal.raise_signal(signal.SIGINT)


def _win_take_sigint() -> None:
    """In the main thread: let ``_win_in_main`` work. A Ctrl-C still reaches the handler that
    was there."""
    before = signal.getsignal(signal.SIGINT)
    if getattr(before, "for_main", False):
        return

    def handler(signum: int, frame: Any) -> None:
        if _for_main:
            _for_main.popleft()()
        elif callable(before):
            before(signum, frame)

    handler.for_main = True  # type: ignore[attr-defined]
    signal.signal(signal.SIGINT, handler)


@contextlib.contextmanager
def alarm(seconds: float, fire: Callable[[], None]) -> Iterator[None]:
    """Call ``fire`` (which raises) in the main thread, from which this is used, unless the
    block ends within ``seconds``."""
    if sys.platform != "win32":
        old = signal.signal(signal.SIGALRM, lambda signum, frame: fire())
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
        return
    over = False

    def late() -> None:
        if not over:  # else the block ended between the timer and this
            fire()

    _win_take_sigint()
    timer = threading.Timer(seconds, _win_in_main, (late,))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        over = True
        timer.cancel()


def on_stop_request(request: Path, fn: Callable[[], None]) -> None:
    """In a child's main thread: call ``fn`` there when the parent asks for a stop
    (``request_stop`` with the same path): SIGTERM, or on Windows the file ``request``."""
    if sys.platform != "win32":
        signal.signal(signal.SIGTERM, lambda signum, frame: fn())
        return
    _win_take_sigint()

    def watch() -> None:
        while not request.exists():
            time.sleep(0.1)
        _win_in_main(fn)

    threading.Thread(target=watch, daemon=True, name="stop-request").start()


def request_stop(proc: subprocess.Popen[Any], request: Path) -> None:
    """Ask a child that called ``on_stop_request`` to stop, and on POSIX its group too."""
    if WINDOWS:
        with contextlib.suppress(OSError):
            request.touch()
    else:
        kill_group(proc, graceful=True)


def group_done(proc: subprocess.Popen[Any]) -> None:
    """The tool exited: let go of its job (what it left running keeps running, as on POSIX)."""
    if sys.platform == "win32":
        with _jobs_lock:
            job = _jobs.pop(proc.pid, None)
        if job:
            _kernel32().CloseHandle(job)


def _kernel32() -> Any:
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def _win_job_start(proc: subprocess.Popen[Any]) -> None:
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    k = _kernel32()
    handle = int(proc._handle)  # type: ignore[attr-defined]  # Popen's process handle
    job = k.CreateJobObjectW(None, None)
    if job and k.AssignProcessToJobObject(job, handle):
        with _jobs_lock:
            _jobs[proc.pid] = job
    elif job:
        k.CloseHandle(job)  # not in a job: kill_group falls back to taskkill /T
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    ntdll.NtResumeProcess(handle)


def _win_kill_group(pid: int, graceful: bool) -> None:
    assert sys.platform == "win32"
    if graceful:
        with contextlib.suppress(OSError):  # to its group (CREATE_NEW_PROCESS_GROUP)
            os.kill(pid, signal.CTRL_BREAK_EVENT)
        return
    with _jobs_lock:
        job = _jobs.pop(pid, None)
    if job:
        k = _kernel32()
        k.TerminateJobObject(job, 1)
        k.CloseHandle(job)
        return
    # not a job of ours (a pid from another process's ledger): the tree, as far as Windows knows
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30, check=False
    )


@functools.cache
def clock_id() -> str:
    """Identifies ``time.monotonic()``'s clock: the same in every process of this host (its
    containers included) and different on every other host. It changes when the host reboots on
    Linux and macOS, as the clock does."""
    raw: str | None = None
    if sys.platform == "win32":
        import platform
        import winreg

        with (
            contextlib.suppress(OSError),
            winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key,
        ):
            # cloned images share the GUID, so the name too
            raw = f"{winreg.QueryValueEx(key, 'MachineGuid')[0]} {platform.node()}"
    elif sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            raw = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    else:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            raw = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            ).stdout.strip()
    # unknown: no other process's times are taken to be on this clock
    return hashlib.sha256((raw or uuid.uuid4().hex).encode()).hexdigest()[:16]


def process_start(pid: int) -> str | None:
    """An identifier of when ``pid`` started (None if there's no such process): with the pid,
    it tells one process from a later one that got the same pid."""
    if sys.platform == "win32":
        return _win_process_start(pid)
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return None
        return stat.rsplit(")", 1)[1].split()[19]  # field 22: start time in clock ticks
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out or None


def _win_process_start(pid: int) -> str | None:
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        if not _win_pid_alive(pid):
            return None
        created = times[0]
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        k.CloseHandle(handle)

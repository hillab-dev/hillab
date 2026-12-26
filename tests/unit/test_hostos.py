"""The platform layer (decision 0038, D73), and the guards that keep HIL Lab importable and
UTF-8 on Windows (D71, D78)."""

from __future__ import annotations

import ast
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from hillab.util import hostos

SRC = Path(__file__).resolve().parents[2] / "src" / "hillab"


def test_lock_excludes_another_process(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        assert hostos.lock(fd, blocking=False)
        os.write(fd, b"pid 42")
        other = textwrap.dedent(
            f"""
            import os
            from hillab.util import hostos
            fd = os.open({str(path)!r}, os.O_RDWR)
            print(hostos.lock(fd, blocking=False), os.read(fd, 64).decode())
            """
        )
        out = subprocess.run(
            [sys.executable, "-c", other], capture_output=True, text=True, check=True
        )
        # held, and the holder's note is still readable (Windows locks a byte past the end)
        assert out.stdout.split() == ["False", "pid", "42"]
        hostos.unlock(fd)
        out = subprocess.run(
            [sys.executable, "-c", other], capture_output=True, text=True, check=True
        )
        assert out.stdout.split()[0] == "True"
    finally:
        os.close(fd)


def test_pid_alive() -> None:
    assert hostos.pid_alive(os.getpid())
    assert not hostos.pid_alive(0) and not hostos.pid_alive(-1)
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not hostos.pid_alive(proc.pid)


def test_user_dirs_follow_xdg_off_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostos, "WINDOWS", False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert hostos.user_dir("state") == tmp_path / "state" / "hillab"
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert hostos.user_dir("config") == Path.home() / ".config" / "hillab"


def test_user_dirs_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "/ignored")
    assert hostos.user_dir("data") == tmp_path / "hillab"
    assert hostos.user_dir("config") == tmp_path / "hillab" / "config"
    assert hostos.user_dir("state") == tmp_path / "hillab" / "state"


def test_posix_only_refuses_on_windows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(hostos, "WINDOWS", False)
    hostos.posix_only("hillab daemon")  # off Windows: nothing
    monkeypatch.setattr(hostos, "WINDOWS", True)
    with pytest.raises(SystemExit) as e:
        hostos.posix_only("hillab daemon")
    assert e.value.code == 2
    assert "hillab daemon runs on Linux or macOS" in capsys.readouterr().err


# Modules Windows' Python doesn't have. Blocked, what a Windows agent and the CLI import must
# still import (D71). The rest (the daemon, workers, sandboxes, simulation) may need them.
POSIX_ONLY = ("fcntl", "termios", "tty", "pwd", "grp", "resource")
WINDOWS_IMPORTS = (
    "hillab.cli",
    "hillab.remote.agent",
    "hillab.remote.client",
    "hillab.station.lock",
    "hillab.station.handle",
    "hillab.station.drivers",
    "hillab.sched.client",
    "hillab.service.auth.credentials",
    "hillab.remote.held",
)


def test_what_windows_runs_imports_without_posix_modules() -> None:
    blocker = textwrap.dedent(
        f"""
        import importlib, importlib.abc, pkgutil, sys

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in {POSIX_ONLY!r}:
                    raise ImportError(f"{{name}} (blocked: Windows has no such module)")
                return None

        for m in {POSIX_ONLY!r}:
            sys.modules.pop(m, None)
        sys.meta_path.insert(0, Block())
        for name in {WINDOWS_IMPORTS!r}:
            importlib.import_module(name)
        import hillab.station.drivers as drivers
        for info in pkgutil.iter_modules(drivers.__path__, drivers.__name__ + "."):
            importlib.import_module(info.name)
        print("ok")
        """
    )
    out = subprocess.run([sys.executable, "-c", blocker], capture_output=True, text=True)
    assert out.stdout.strip() == "ok", out.stderr[-2000:]


def _unencoded(src: str) -> list[int]:
    """Lines of text-mode open/read_text/write_text calls that name no encoding."""
    found = []
    for n in ast.walk(ast.parse(src)):
        if not isinstance(n, ast.Call) or any(k.arg in ("encoding", None) for k in n.keywords):
            continue
        f, mode_at = n.func, None
        if isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text"):
            if not (isinstance(f.value, ast.Name) and f.value.id == "dist"):  # importlib.metadata
                found.append(n.lineno)
            continue
        if isinstance(f, ast.Name) and f.id == "open":
            mode_at = 1
        elif isinstance(f, ast.Attribute) and f.attr == "open":
            base = f.value
            if isinstance(base, ast.Name) and base.id in ("os", "gzip", "tarfile", "zipfile"):
                continue
            if (
                not n.args
                and not n.keywords
                and not (isinstance(base, ast.Name) and "path" in base.id)
            ):
                continue  # a console's or a session's open()
            mode_at = 0
        else:
            continue
        mode = n.args[mode_at] if len(n.args) > mode_at else None
        mode = mode or next((k.value for k in n.keywords if k.arg == "mode"), None)
        if mode is not None and not isinstance(mode, ast.Constant):
            continue  # not a file's open
        if mode is None or "b" not in mode.value:
            found.append(n.lineno)
    return found


def test_text_io_names_its_encoding() -> None:
    """Without one, Windows reads and writes cp1252 (D78). Ruff's PLW1514 is preview-only and
    misses ``read_text`` on a path held in a variable, so this test is the guard."""
    bad = [
        f"{p.relative_to(SRC.parent)}:{line}"
        for p in sorted(SRC.rglob("*.py"))
        for line in _unencoded(p.read_text(encoding="utf-8"))
    ]
    assert not bad, 'name encoding="utf-8":\n' + "\n".join(bad)


def test_an_unsupported_windows_is_named():
    judge = hostos.judge_windows
    uv = r"C:\Users\x\AppData\Roaming\uv\python\cpython-3.12.16-windows-x86_64-none"
    assert judge(26200, False, (3, 12), uv) == []
    assert judge(22000, False, (3, 13), uv) == []
    (old,) = judge(19045, False, (3, 12), uv)
    assert "19045" in old and "Windows 11" in old
    (arm,) = judge(26200, True, (3, 12), uv)
    assert "ARM" in arm
    (python,) = judge(26200, False, (3, 11), uv)
    assert "3.11" in python
    store = r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.11_3.11.9_x64"
    (one,) = judge(26200, False, (3, 11), store)  # one remedy, said once
    assert "Microsoft Store" in one


def test_only_windows_has_windows_problems():
    problems = hostos.windows_problems()  # on Windows: its own API calls answer
    assert problems == [] or hostos.WINDOWS


def test_an_alarm_wakes_a_sleep_and_a_late_one_does_nothing():
    def fire():
        raise TimeoutError

    before = signal.getsignal(signal.SIGINT)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError), hostos.alarm(0.2, fire):
            time.sleep(20)
        assert time.monotonic() - started < 10
        with hostos.alarm(0.2, fire):
            pass
        time.sleep(0.4)
    finally:
        signal.signal(signal.SIGINT, before)


def test_a_stop_request_wakes_a_childs_sleep(tmp_path):
    """What stops a test at its timeout or on Ctrl-C, teardown included: no console needed."""
    code = (
        "import sys, time\nfrom pathlib import Path\nfrom hillab.util import hostos\n"
        "class Stop(Exception): pass\n"
        "def stop(): raise Stop\n"
        "hostos.on_stop_request(Path(sys.argv[1]), stop)\n"
        "try:\n    print('ready', flush=True)\n    time.sleep(60)\nexcept Stop:\n    print('teardown', flush=True)\n"
    )
    request = tmp_path / "stop"
    p = subprocess.Popen(
        [sys.executable, "-c", code, str(request)],
        stdout=subprocess.PIPE,
        text=True,
        **hostos.group_popen_kwargs(),
    )
    hostos.group_started(p)
    try:
        assert p.stdout is not None and p.stdout.readline().strip() == "ready"
        hostos.request_stop(p, request)
        out, _ = p.communicate(timeout=20)
    finally:
        hostos.kill_group(p)
    assert out.strip() == "teardown" and p.returncode == 0


def test_pread_and_pwrite(tmp_path):
    f = tmp_path / "f"
    fd = os.open(f, os.O_RDWR | os.O_CREAT | hostos.O_BINARY, 0o600)
    try:
        os.write(fd, b"one\ntwo\n")
        assert hostos.pread(fd, 3, 4) == b"two"
        assert hostos.pwrite(fd, b"TWO", 4) == 3
    finally:
        os.close(fd)
    assert f.read_bytes() == b"one\nTWO\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows opens files itself")
@pytest.mark.parametrize(("code", "opened"), [(0, True), (3, False)])
def test_open_page_runs_the_systems_opener(tmp_path, monkeypatch, code, opened) -> None:
    said = tmp_path / "said"
    opener = tmp_path / ("open" if sys.platform == "darwin" else "xdg-open")
    opener.write_text(f'#!/bin/sh\necho "$1" > "{said}"\nexit {code}\n')
    opener.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":0")
    page = tmp_path / "a report" / "index.html"
    assert hostos.open_page(page) is opened
    assert said.read_text().strip() == str(page)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows opens files itself")
def test_open_page_without_an_opener_or_a_display(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":0")
    assert not hostos.open_page(tmp_path / "index.html")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no display"))
    assert not hostos.open_page(tmp_path / "index.html")

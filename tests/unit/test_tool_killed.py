"""A tool stopped by a signal HIL Lab didn't send says nothing about the board (bench, Dec 21
2026: a restart's SIGTERM reached the recovery driver's `sh` write before the agent's own
handler ran, and the board was quarantined)."""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hillab.remote import agent as agent_mod
from hillab.remote.agent import Agent, AgentError
from hillab.station.canary import CanaryResult
from hillab.station.drivers._flashcommon import ToolFlash
from hillab.station.drivers.base import DriverError, ExecResult, killed_by, tool_killed
from hillab.station.drivers.uhubctl import UhubctlPower
from hillab.station.inventory import Inventory
from hillab.testkit.diagnosers import diagnose_exception
from tests.conftest import FIXTURES

SID = "fake-bench/nrf-a"


def _exec(rc: int, out: str = ""):
    return lambda argv, timeout: ExecResult(rc, out)


def test_killed_by_reads_outside_signals_only():
    assert killed_by(["west"], -15) == 15
    assert killed_by(["west"], -2) == 2
    assert killed_by(["west"], -1) == 1
    assert killed_by(["west"], -9) == 9  # the OOM killer; HIL Lab's own kills leave no code
    assert killed_by(["sh", "-c", "ssh ..."], 143) == 15  # a shell's 128+N
    assert killed_by(["/bin/bash", "-c", "x"], 130) == 2
    assert killed_by(["ssh", "root@board"], 143) is None  # ssh passes on the remote's status
    assert killed_by(["west"], -11) is None  # a crash is the tool's own failure
    assert killed_by(["sh"], 139) is None
    assert killed_by(["west"], 1) is None and killed_by(["west"], 0) is None


def test_a_tool_killed_from_outside_is_tool_killed():
    flash = ToolFlash(None, exec_=_exec(-15, "writing...\n"))
    with pytest.raises(DriverError) as e:
        flash.run("write", ["sh", "-c", "ssh root@x dd"], "image_write_failed")
    assert e.value.code == "tool_killed" and e.value.signal == 15
    assert "SIGTERM" in str(e.value) and "sh" in str(e.value)
    # a shell that reports its command's death as 128+15
    with pytest.raises(DriverError) as e:
        ToolFlash(None, exec_=_exec(143)).run("write", ["sh", "-c", "x"], "image_write_failed")
    assert e.value.code == "tool_killed"
    d = diagnose_exception(e.value, "setup", "setup", True)
    assert (d.code, d.kind, d.scope) == ("tool_killed", "station", "bench")


def test_an_ordinary_failure_is_unchanged():
    with pytest.raises(DriverError) as e:
        ToolFlash(None, exec_=_exec(1, "verify failed")).run("write", ["west"], "flash_failed")
    assert e.value.code == "flash_failed" and e.value.signal is None
    assert "exit 1" in str(e.value)


def test_hillab_s_own_timeout_kill_is_still_tool_timeout():
    """default_exec kills the group with SIGKILL on a timeout: that's a verdict on the tool."""
    flash = ToolFlash(None)
    with pytest.raises(DriverError) as e:
        flash.run(
            "write", [sys.executable, "-c", "import time; time.sleep(30)"], "flash_failed", 0.5
        )
    assert e.value.code == "tool_timeout"


@pytest.mark.posix_only
def test_a_real_sigterm_from_outside_is_tool_killed():
    script = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    with pytest.raises(DriverError) as e:
        ToolFlash(None).run("write", [sys.executable, "-c", script], "flash_failed")
    assert e.value.code == "tool_killed" and e.value.signal == 15


@pytest.mark.posix_only
def test_uhubctl_killed_from_outside_isnt_the_hub():
    with pytest.raises(DriverError) as e:
        UhubctlPower("1-1", 3, exec_=_exec(-15), off_time=0).on()
    assert e.value.code == "tool_killed" and e.value.equipment is None


# --- the agent ------------------------------------------------------------------------------------


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "STOP_SEEN_S", 1.0)
    monkeypatch.setattr(
        "hillab.sched.executor.station_teardown", lambda st, wd: (True, "ok", None, None)
    )
    inv = Inventory.load(FIXTURES / "fake_lab")
    return Agent(inv, tmp_path / "agent", tmp_path / "locks", name="bench1")


def _canary_fails(monkeypatch, res: CanaryResult) -> None:
    monkeypatch.setattr("hillab.station.canary.run_canary", lambda st, wd: res)


def _stop_after(a: Agent, s: float) -> None:
    threading.Timer(s, a.stopping.set).start()


def test_a_killed_canary_waits_for_the_agent_s_stop(agent, monkeypatch):
    """The tool's failure comes back first; the stop flag is set a moment later."""
    _canary_fails(monkeypatch, CanaryResult(False, "killed", 1.0, "tool_killed"))
    _stop_after(agent, 0.2)
    res = agent.canary(SID)
    assert res["code"] == "agent_stopping" and "stopped during the canary" in res["message"]


def test_a_killed_canary_without_a_stop_stays_tool_killed(agent, monkeypatch):
    _canary_fails(monkeypatch, CanaryResult(False, "killed", 1.0, "tool_killed"))
    t0 = time.monotonic()
    assert agent.canary(SID)["code"] == "tool_killed"
    assert time.monotonic() - t0 >= 1.0  # it waited STOP_SEEN_S for a stop


@pytest.mark.parametrize("code", ["tool_timeout", "flash_failed"])
def test_other_canary_failures_dont_wait_and_keep_their_code(agent, monkeypatch, code):
    _canary_fails(monkeypatch, CanaryResult(False, code, 1.0, code))
    t0 = time.monotonic()
    assert agent.canary(SID)["code"] == code
    assert time.monotonic() - t0 < 0.9
    agent.stopping.set()  # once it is stopping, any failure is the stop's (as before)
    assert agent.canary(SID)["code"] == "agent_stopping"


def _lease(tmp_path, err: DriverError) -> SimpleNamespace:
    def flash(image):
        raise err

    node = SimpleNamespace(flash=flash)
    return SimpleNamespace(
        handle=SimpleNamespace(node=lambda role: node),
        operation=lambda op: contextlib.nullcontext(),
        beat=0.0,
        workdir=tmp_path / "lease",
    )


def _flash_call(a: Agent, lease: SimpleNamespace) -> dict:
    with pytest.raises(AgentError) as e:
        a.call(lease, "dut", {"slot": "flash", "op": "flash", "kwargs": {}})  # type: ignore[arg-type]
    assert e.value.status == 424
    return e.value.error


def test_a_job_s_flash_killed_by_the_stop_is_agent_stopping(agent, tmp_path):
    """Jobs had the same gap: the flash call's failure crossed with the board's code."""
    killed = tool_killed("recovery write", ["sh", "-c", "x"], -15, None)
    _stop_after(agent, 0.2)
    err = _flash_call(agent, _lease(tmp_path, killed))
    assert err["code"] == "agent_stopping" and "stopped during flash.flash" in err["message"]
    d = diagnose_exception(DriverError(err["message"], code=err["code"]), "setup", "setup", True)
    assert d.scope == "link"  # not counted against the station


def test_a_job_s_flash_killed_without_a_stop_and_ordinary_failures(agent, tmp_path):
    killed = tool_killed("recovery write", ["sh", "-c", "x"], -15, None)
    assert _flash_call(agent, _lease(tmp_path, killed))["code"] == "tool_killed"
    failed = DriverError("verify failed", code="flash_failed")
    assert _flash_call(agent, _lease(tmp_path, failed))["code"] == "flash_failed"

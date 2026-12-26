"""The time limits an inventory sets reach what they limit (#200, step 3)."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hillab.remote import client, waits
from hillab.station import handle as h
from hillab.station import linux
from hillab.station.drivers import registry
from hillab.station.drivers.base import ActionLog, DriverError, ExecResult, FlashImage
from hillab.station.inventory import AgentRef, Boot, Device, Station

DRIVERS = {
    "esptool": {"port": "/dev/null"},
    "probe-rs": {"chip": "nRF52840_xxAA"},
    "pyocd": {},
    "west": {},
}


def _device(flash: dict | None = None, **kw) -> Device:
    return Device.model_validate({"target": "t", "flash": flash, **kw})


def _station(*devices: Device) -> Station:
    st = Station(id="s", lab="bench", devices=list(devices))
    return st.with_agent(AgentRef(name="a", url="http://x", key="k"))


@pytest.mark.parametrize("name", DRIVERS)
@pytest.mark.parametrize(
    ("given", "want"), [({}, 180), ({"timeout": 600}, 600), ({"timeout": "20m"}, 1200)]
)
def test_a_flash_drivers_timeout_limits_the_write(name, given, want, tmp_path, monkeypatch):
    monkeypatch.setattr("hillab.station.drivers.probers.which", lambda n: n, raising=False)
    limits: list[float] = []

    def run(argv, timeout):
        limits.append(timeout)
        return ExecResult(0, "")

    drv = registry.make("flash", name, {**DRIVERS[name], **given}, actions=ActionLog(), exec_=run)
    for ext in ("hex", "bin"):
        (tmp_path / f"zephyr.{ext}").write_bytes(b"x")
    files = {f"zephyr.{ext}": tmp_path / f"zephyr.{ext}" for ext in ("hex", "bin")}
    drv.flash(FlashImage(None, files=files))
    assert limits[-1] == want
    device = _device({"driver": name, **DRIVERS[name], **given})
    assert waits.flash_wait(device) == waits.OP_S + want


@pytest.mark.parametrize("bad", [0, -1, "soon", True, None, float("nan"), float("inf"), [5]])
@pytest.mark.parametrize("name", DRIVERS)
def test_a_limit_that_isnt_a_time_is_refused(name, bad):
    checked = registry.check_settings("flash", name, {**DRIVERS[name], "timeout": bad})
    assert [e.split(":")[0] for e in checked.errors] == ["timeout"]
    with pytest.raises(DriverError) as e:
        registry.make("flash", name, {**DRIVERS[name], "timeout": bad}, actions=ActionLog())
    assert e.value.code == "bad_config"


def test_the_coordinator_waits_for_all_of_a_recovery_flash():
    own = {"driver": "recovery", "usb": "1-1.2", "recovery_block": 1}
    default = waits.flash_wait(_device(own))
    # the write and the check after it, the recovery Linux's start, and its link
    longer = {"timeout": "40m", "start_timeout": "3m", "link_timeout": 90}
    assert waits.flash_wait(_device({**own, **longer})) - default == (
        2 * (2400 - 900) + (180 - 90) + (90 - 30)
    )


def test_boot_has_its_own_prompt_and_shell_timeouts():
    before, after = (
        linux.boot_limits(),
        linux.boot_limits(Boot(prompt_timeout="50s", shell_timeout="2m")),
    )
    assert after[0] - before[0] == 20
    assert after[1] - before[1] == 3 * 90
    with pytest.raises(ValueError, match="more than 0"):
        Boot(shell_timeout=0)


class _Silent:
    """A console that shows the bootloader and its countdown, then nothing."""

    output = ""

    def __init__(self):
        self.waited: list[float] = []

    def mark(self): ...
    def send(self, data): ...

    def expect(self, pattern, timeout):
        self.waited.append(timeout)
        if len(self.waited) > 2:
            raise linux.ExpectTimeout(str(pattern), timeout, False, "")
        return pattern.search("") or SimpleNamespace(groupdict=dict)


def test_the_boot_sequence_uses_them():
    con = _Silent()
    with pytest.raises(linux.BootFailed, match="no bootloader_prompt within 7s"):
        linux.BootSequence(con, boot=Boot(prompt_timeout=7)).to_bootloader()
    con = _Silent()
    con.waited = [0, 0]
    with pytest.raises(linux.BootFailed, match="has 9s"):
        linux.BootSequence(con, boot=Boot(shell_timeout=9))._log_in()
    assert con.waited[-1] == 9


class _Power:
    name = "fake"

    def on(self): ...
    def off(self): ...


def test_a_device_can_give_its_usb_port_longer(tmp_path, monkeypatch):
    """The port shows up later than the usual limit, within the device's own."""
    monkeypatch.setattr(h, "PORT_TIMEOUT_S", 0.1)
    port = tmp_path / "port"
    console = SimpleNamespace(port=str(port))

    def node(own: float | None) -> h.Node:
        n = h.Node("dut", None, {}, _Power(), None, console, ActionLog(), port_timeout_s=own)  # type: ignore[arg-type]
        return n

    monkeypatch.setattr(h.ports, "is_local", lambda p: True)
    monkeypatch.setattr(h.ports, "present", lambda p: Path(p).exists())
    with pytest.raises(DriverError, match="did not appear"):
        h._power_up_for_console(node(None))
    real, t0 = time.sleep, time.monotonic()

    def sleep(s):
        real(min(s, 0.05))
        if time.monotonic() - t0 > 0.4:
            port.touch()

    monkeypatch.setattr(time, "sleep", sleep)
    h._power_up_for_console(node(20.0))
    assert port.exists()


def test_the_inventorys_port_timeout_reaches_the_board_and_the_requests(monkeypatch):
    st = Station(id="s", lab="bench", devices=[_device(port_timeout="2m")])
    assert h.open_station(st, open_consoles=False).dut.port_timeout_s == 120
    usual = _station(_device())
    slow = _station(_device(port_timeout="2m"))
    for wait in (waits.lease_wait, waits.teardown_wait, waits.canary_wait):
        assert wait(slow) - wait(usual) == 240
    asked: list[float] = []

    def request(self, method, path, body=None, **kw):
        asked.append(kw["timeout"])
        raise DriverError("stop here")

    monkeypatch.setattr(client.AgentClient, "request", request)
    with pytest.raises(DriverError):
        client._Lease(client.AgentClient(slow.agent), slow, "me")  # type: ignore[arg-type]
    client.remote_teardown(slow)
    assert asked == [waits.lease_wait(slow), waits.teardown_wait(slow)]

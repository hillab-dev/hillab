"""The probe-rs flash driver (decision 0028, D66), against a recorded probe-rs."""

from __future__ import annotations

import pytest

from hillab.station.drivers.base import DeviceGone, DriverError, ExecResult, FlashImage
from hillab.station.drivers.probers import ProbeRsFlash
from hillab.testkit.diagnosers import diagnose_exception

LIST = """The following debug probes were found:
[0]: MCU-LINK FRDM-MCXA153 (r0E7) CMSIS-DAP V3.128 -- 1fc9:0143-0:OA4TWXYSPZLUW (CMSIS-DAP)
[1]: J-Link -- 1366:1024:000683612121 (J-Link)
"""


class Tool:
    """probe-rs: `list` answers with LIST, everything else with ``result``."""

    def __init__(self, result: ExecResult | None = None):
        self.calls: list[list[str]] = []
        self.result = result or ExecResult(0, "")

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        return ExecResult(0, LIST) if argv[1] == "list" else self.result


def _image(tmp_path, *names):
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    return FlashImage(artifact=None, files={n: tmp_path / n for n in names})


def test_flashes_the_elf_through_the_probe_with_the_devices_serial_then_resets(tmp_path):
    tool = Tool()
    drv = ProbeRsFlash(chip="nRF52840_xxAA", serial="683612121", exec_=tool)
    drv.flash(_image(tmp_path, "zephyr.hex", "zephyr.elf"))
    # one call: resetting in a second one can't reach a chip that locks itself (nRF5340)
    [download] = [c for c in tool.calls if c[1] != "list"]
    assert download[1] == "download" and download[-1].endswith("zephyr.elf")
    assert "--verify" in download and "--reset" in download
    # the J-Link's serial is listed zero-padded; the selector names it as probe-rs does
    assert download[download.index("--probe") + 1] == "1366:1024:000683612121"
    assert download[download.index("--chip") + 1] == "nRF52840_xxAA"
    assert drv.device_id() == "probe:683612121"


def test_a_cmsis_dap_probe_is_selected_without_its_usb_interface(tmp_path):
    tool = Tool()
    ProbeRsFlash(chip="MCXA153", serial="OA4TWXYSPZLUW", exec_=tool).erase()
    erase = tool.calls[-1]
    assert erase[erase.index("--probe") + 1] == "1fc9:0143:OA4TWXYSPZLUW"


def test_a_hex_is_named_as_hex(tmp_path):
    """Found on the bench: probe-rs takes any file for an ELF ("Unknown file magic")."""
    tool = Tool()
    ProbeRsFlash(chip="nRF52840_xxAA", probe="1366:1024:1", exec_=tool).flash(
        _image(tmp_path, "canary.hex")
    )
    download = tool.calls[0]
    assert download[download.index("--binary-format") + 1] == "hex"


def test_a_bin_needs_its_base_address(tmp_path):
    tool = Tool()
    with pytest.raises(DriverError) as e:
        ProbeRsFlash(chip="STM32F446RETx", probe="0483:374b:X", exec_=tool).flash(
            _image(tmp_path, "app.bin")
        )
    assert e.value.code == "bad_config"
    ProbeRsFlash(
        chip="STM32F446RETx", probe="0483:374b:X", base_address="0x08000000", exec_=tool
    ).flash(_image(tmp_path, "app.bin"))
    download = tool.calls[0]
    assert download[download.index("--base-address") + 1] == "0x08000000"


def test_a_probe_that_isnt_there_is_the_benchs_fault(tmp_path):
    drv = ProbeRsFlash(chip="nRF52840_xxAA", serial="683930094", exec_=Tool())
    with pytest.raises(DeviceGone) as e:
        drv.flash(_image(tmp_path, "zephyr.elf"))
    assert diagnose_exception(e.value, "flash", "setup", console_ever_spoke=False).kind == "station"


def test_an_image_the_chip_cant_hold_is_the_codes_fault(tmp_path):
    out = "Error: Failed to flash\n  No flash memory contains the entire requested memory range 0x20000000..0x20001000\n"
    drv = ProbeRsFlash(chip="nRF52840_xxAA", probe="1366:1024:1", exec_=Tool(ExecResult(1, out)))
    with pytest.raises(DriverError) as e:
        drv.flash(_image(tmp_path, "zephyr.elf"))
    assert e.value.code == "bad_image"
    d = diagnose_exception(e.value, "flash", "setup", console_ever_spoke=False)
    assert (d.code, d.kind) == ("bad_image", "code")


def test_any_other_failure_is_the_benchs(tmp_path):
    out = "Error: Connecting to the chip was unsuccessful.\n"
    drv = ProbeRsFlash(chip="nRF52840_xxAA", probe="1366:1024:1", exec_=Tool(ExecResult(1, out)))
    with pytest.raises(DriverError) as e:
        drv.flash(_image(tmp_path, "zephyr.elf"))
    assert e.value.code == "flash_failed"
    assert diagnose_exception(e.value, "flash", "setup", console_ever_spoke=False).kind == "station"


def test_self_check_names_a_missing_probe_and_an_unknown_chip(monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    good = ProbeRsFlash(chip="MCXA153", serial="OA4TWXYSPZLUW", exec_=Tool())
    assert all(ok for ok, _ in good.self_check())
    bad = ProbeRsFlash(chip="nosuch", serial="nope", exec_=Tool(ExecResult(1, "")))
    failed = [m for ok, m in bad.self_check() if not ok]
    assert any("not visible to probe-rs" in m for m in failed)
    assert any("doesn't know chip nosuch" in m for m in failed)


def test_a_protected_chip_is_unlocked_only_when_the_inventory_allows_it(tmp_path):
    """Found on the bench: the nRF5340 DK locks itself again on every reset."""
    out = "Error: 1: An operation could not be performed because it lacked the permission to do so: erase_all\n"
    drv = ProbeRsFlash(chip="nRF5340_xxAA", probe="1366:1065:1", exec_=Tool(ExecResult(1, out)))
    with pytest.raises(DriverError) as e:
        drv.flash(_image(tmp_path, "zephyr.hex"))
    assert "allow_erase_all: true" in str(e.value) and e.value.code == "flash_failed"
    tool = Tool()
    ProbeRsFlash(chip="nRF5340_xxAA", probe="1366:1065:1", allow_erase_all=True, exec_=tool).flash(
        _image(tmp_path, "zephyr.hex")
    )
    assert "--allow-erase-all" in tool.calls[0]
    drv = ProbeRsFlash(chip="nRF5340_xxAA", probe="1366:1065:1", exec_=Tool(ExecResult(1, out)))
    with pytest.raises(DriverError, match="power-cycle it instead"):
        drv.reset()


def test_probe_rs_is_proven():
    """0.18.0 made it stable by deleting its maturity line, but a driver without one is
    experimental: it has to say proven."""
    from hillab.station.drivers.probers import ProbeRsFlash
    from hillab.station.drivers.registry import maturity

    assert maturity(ProbeRsFlash) == "proven"

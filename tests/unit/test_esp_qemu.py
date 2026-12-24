"""ESP-IDF apps in Espressif's QEMU: the flash and eFuses laid out for it, and which QEMU."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from hillab.station.drivers.base import DriverError, FlashImage
from hillab.station.providers import esp_qemu

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="QEMU nodes run on Linux and macOS")


def fake_qemu(path: Path, *machines: str) -> Path:
    """A QEMU that lists ``machines``, and as a node prints a boot banner and echoes its input."""
    path.parent.mkdir(parents=True, exist_ok=True)
    listed = "\n".join(f"echo '{m}    a machine'" for m in machines)
    path.write_text(
        f'#!/bin/sh\nif [ "$1" = -machine ]; then echo "Supported machines are:"\n{listed}\n'
        "exit 0; fi\necho 'ESP-ROM:esp32c3-api1-20210207'\nread line\n"
        'printf %s "$line" | od -An -tx1\nexec cat\n'
    )
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def tools(tmp_path, monkeypatch) -> Path:
    """An empty ESP-IDF tools directory, and no QEMU on PATH."""
    monkeypatch.setenv("IDF_TOOLS_PATH", str(tmp_path / "idf"))
    monkeypatch.delenv("HILLAB_QEMU_BIN", raising=False)
    monkeypatch.setattr(esp_qemu, "which", lambda name: None)
    return tmp_path / "idf" / "tools"


def image(tmp_path: Path, chip: str = "esp32c3", size: str = "2MB", **files: str) -> FlashImage:
    d = tmp_path / "build"
    (d / "bootloader").mkdir(parents=True, exist_ok=True)
    (d / "bootloader/bootloader.bin").write_bytes(b"BOOT")
    (d / "app.bin").write_bytes(b"APP!")
    args = {
        "flash_settings": {"flash_size": size},
        "flash_files": {"0x0": "bootloader/bootloader.bin", "0x10000": "app.bin"},
        "extra_esptool_args": {"chip": chip},
    }
    (d / "flasher_args.json").write_text(json.dumps(args))
    for name, text in files.items():
        (d / name).write_text(text)
    names = ["flasher_args.json", "bootloader/bootloader.bin", "app.bin", *files]
    return FlashImage(artifact=None, files={n: d / n for n in names})


def test_the_flash_holds_each_image_at_its_offset(tmp_path, tools):
    qemu = fake_qemu(tools / "qemu-riscv32/v1/qemu/bin/qemu-system-riscv32", "esp32c3")
    argv = esp_qemu.lay_out(image(tmp_path), "esp32c3", tmp_path / "boot")
    flash = (tmp_path / "boot/flash.bin").read_bytes()
    assert len(flash) == 2 << 20
    assert flash[:4] == b"BOOT" and flash[0x10000:0x10004] == b"APP!"
    assert set(flash[4:0x10000]) == {0xFF}  # erased flash reads as ones
    assert argv[:3] == [str(qemu), "-M", "esp32c3"]
    assert f"file={tmp_path / 'boot/flash.bin'},if=mtd,format=raw" in argv
    assert "driver=timer.esp32c3.timg,property=wdt_disable,value=true" in argv
    assert not any("is_octal" in a for a in argv)


@pytest.mark.parametrize(
    ("chip", "size", "bytes_"),
    [
        ("esp32", 124, {0x0D: 0x80, 0x16: 0x10}),
        ("esp32c3", 1024, {0x26: 0x0C}),
        ("esp32s3", 1024, {0x26: 0x0C}),
    ],
)
def test_the_efuses_are_esp_idfs_defaults(tmp_path, tools, chip, size, bytes_):
    c = esp_qemu.CHIPS[chip]
    fake_qemu(tools / f"{c.package}/v1/qemu/bin/{c.program}", chip)
    esp_qemu.lay_out(image(tmp_path, chip), chip, tmp_path / "boot")
    efuse = (tmp_path / "boot/efuse.bin").read_bytes()
    assert len(efuse) == size and {i: b for i, b in enumerate(efuse) if b} == bytes_


def test_octal_psram_is_passed_on(tmp_path, tools):
    fake_qemu(tools / "qemu-xtensa/v1/qemu/bin/qemu-system-xtensa", "esp32s3")
    img = image(tmp_path, "esp32s3", sdkconfig="CONFIG_SPIRAM_MODE_OCT=y\n")
    argv = esp_qemu.lay_out(img, "esp32s3", tmp_path / "boot")
    assert "driver=ssi_psram,property=is_octal,value=true" in argv


@pytest.mark.parametrize(
    ("built_for", "size", "code", "says"),
    [
        ("esp32s3", "2MB", "sim_setup_failed", "the image is for esp32s3"),
        ("esp32c3", "32MB", "sim_setup_failed", "2, 4, 8, 16 MB"),
        ("esp32c3", "2MB", "tool_missing", "idf_tools.py install qemu-riscv32"),
    ],
)
def test_what_cant_run_says_why(tmp_path, tools, built_for, size, code, says):
    if code != "tool_missing":
        fake_qemu(tools / "qemu-riscv32/v1/qemu/bin/qemu-system-riscv32", "esp32c3")
    with pytest.raises(DriverError) as e:
        esp_qemu.lay_out(image(tmp_path, built_for, size), "esp32c3", tmp_path / "boot")
    assert e.value.code == code and says in str(e.value)


def test_an_image_past_the_end_of_the_flash_is_refused(tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(bytes(17))
    with pytest.raises(DriverError, match="doesn't fit"):
        esp_qemu._write_flash(tmp_path / "f", 32, [("0x10", big)])


def test_the_qemu_that_has_the_chip_is_used(tmp_path, tools, monkeypatch):
    """Homebrew's and Debian's have the same name, and no ESP32 in them."""
    from hillab import placement

    ordinary = fake_qemu(tmp_path / "bin/qemu-system-riscv32", "virt")
    monkeypatch.setattr(esp_qemu, "which", lambda name: str(ordinary))
    assert esp_qemu.find_qemu("esp32c3") is None
    (need,) = esp_qemu.requirements("esp32c3")
    assert placement._find_tool(need.value) is None and "idf_tools.py" in need.hint
    fake_qemu(tools / "qemu-riscv32/esp_develop_9.2.2/qemu/bin/qemu-system-riscv32", "esp32c3")
    new = fake_qemu(
        tools / "qemu-riscv32/esp_develop_10.0.0/qemu/bin/qemu-system-riscv32", "esp32c3"
    )
    assert esp_qemu.find_qemu("esp32c3") == str(new)
    assert placement._find_tool(need.value) == [str(new)]
    mine = fake_qemu(tmp_path / "mine", "esp32c3")
    monkeypatch.setenv("HILLAB_QEMU_BIN", str(mine))
    assert esp_qemu.find_qemu("esp32c3") == str(mine)


def test_a_qemu_from_espressifs_installer_is_found(tmp_path, tools, monkeypatch):
    from hillab.build import eim

    at = tmp_path / "eim"
    one = eim.Installed(tmp_path, tmp_path / "python", at, tmp_path / "activate.sh")
    monkeypatch.setattr(eim, "installed", lambda: [one])
    monkeypatch.setattr(esp_qemu, "which", lambda name: None)
    qemu = fake_qemu(at / "qemu-riscv32/esp_develop_9.2.2/qemu/bin/qemu-system-riscv32", "esp32c3")
    assert esp_qemu.find_qemu("esp32c3") == str(qemu)


def test_a_node_boots_when_flashed_as_a_board_does(tmp_path, tools):
    """Tests written for a board only flash it: it has power, and esptool resets it."""
    from hillab.station.providers.qemu import open_qemu

    fake_qemu(tools / "qemu-riscv32/v1/qemu/bin/qemu-system-riscv32", "esp32c3")
    handle, qemu = open_qemu("esp32c3", tmp_path / "work", None, None)
    try:
        handle.dut.flash(image(tmp_path))
        handle.dut.console.expect(r"ESP-ROM:esp32c3", timeout=10)
        assert "\r" not in handle.dut.console.output  # it sent bare LFs: nothing added
        # what's sent arrives as it is: the NUL other QEMU consoles start with would be part of
        # the app's first line
        asked = time.monotonic()
        handle.dut.console.send("ab\n")
        # after a pause, which a response time leaves out
        assert handle.dut.console.sent_at - asked >= handle.dut.console.ESP_SETTLE_S
        handle.dut.console.expect(r"(?m)^\s*61 +62\s*$", timeout=10)
        handle.dut.power.cycle()
        handle.dut.console.expect(r"ESP-ROM:esp32c3", timeout=10)
    finally:
        qemu.stop()
        qemu.cleanup()
    assert qemu.verify_stopped() and not (tmp_path / "work/boot").exists()

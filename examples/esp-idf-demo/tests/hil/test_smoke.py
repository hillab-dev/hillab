"""Smoke: the app boots, and a CRC computed on the board matches the host's."""

import pytest

PROMPT = r"demo> "


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


@pytest.fixture(scope="module")
def ready(dut, hillab, measure):
    dut.flash(hillab.artifact)  # every image in flasher_args.json; esptool resets the chip after
    dut.console.expect(r"ESP-ROM:|ets ", timeout="10s")  # the ROM's banner, on any chip
    t0 = hillab.clock()
    dut.console.expect(r"demo \S+ ready", timeout="5s")
    measure("boot_to_ready", hillab.clock() - t0, "ms", max="3s")  # seconds, shown in ms
    return dut


def test_crc_matches(ready):
    ready.console.expect(PROMPT, timeout="3s")
    ready.console.send(b"crc hillab\r")
    m = ready.console.expect(r"crc (0x[0-9A-F]{4})", timeout="3s")
    assert m.group(1) == f"0x{crc16(b'hillab'):04X}"

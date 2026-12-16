"""Smoke: the image boots, the shell answers, and a CRC computed on target matches the host's.

Runs on QEMU (emu) and on hardware (hw) unchanged: the tests only address ``dut``. The same
checks in the test kit, used as a library (phases and declared measurements), are smoke.py.
"""

import pytest

PROMPT = r"demo:~\$"


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


@pytest.fixture(scope="module")
def ready(dut, jigworks, measure):
    """Booted to "app ready", timed from Zephyr's banner."""
    dut.power.cycle()
    dut.flash(jigworks.artifact)
    dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")
    t0 = jigworks.clock()
    dut.console.expect("app ready", timeout="5s")
    measure("boot_to_ready", jigworks.clock() - t0, "ms", max="2s")  # seconds, shown in ms
    yield dut
    dut.power.off()


def test_crc_matches(ready):
    ready.console.expect(PROMPT, timeout="3s")  # the shell drops input sent before its prompt
    ready.console.send(b"crc jigworks\r\n")
    m = ready.console.expect(r"crc (0x[0-9A-F]{4})", timeout="3s")
    assert m.group(1) == f"0x{crc16(b'jigworks'):04X}"


@pytest.mark.parametrize("text", ["a", "hello", "0123456789"])
def test_crc_of(ready, text):
    ready.console.send(f"crc {text}\r\n".encode())
    m = ready.console.expect(r"crc (0x[0-9A-F]{4})", timeout="3s")
    assert m.group(1) == f"0x{crc16(text.encode()):04X}"

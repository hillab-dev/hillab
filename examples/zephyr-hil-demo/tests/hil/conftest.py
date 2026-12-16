"""The demo board, booted: what every hardware test here starts from.

The fixtures are module-scoped: a test file flashes and boots once, and its tests share the
booted board, which is powered off after the last of them. ``dut`` and ``jigworks`` come from
Jigworks (``jigworks run``), which owns the station and the record.
"""

import pytest

PROMPT = r"demo:~\$"


def boot(dut, jigworks, banner: bool):
    dut.power.cycle()
    dut.flash(jigworks.artifact)
    if banner:
        dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")
    dut.console.expect("app ready", timeout="10s")
    dut.console.expect(PROMPT, timeout="3s")  # the shell drops input sent before its prompt


@pytest.fixture(scope="module")
def booted(dut, jigworks):
    """Flashed, booted and at the shell's prompt."""
    boot(dut, jigworks, banner=False)
    yield dut
    dut.power.off()


@pytest.fixture(scope="module")
def booted_from_banner(dut, jigworks):
    """The same, checking Zephyr's boot banner on the way (the drills count these expects)."""
    boot(dut, jigworks, banner=True)
    yield dut
    dut.power.off()

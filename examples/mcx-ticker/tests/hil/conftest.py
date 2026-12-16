"""The ticker, flashed and booted: what both tests here start from."""

import pytest


@pytest.fixture(scope="module")
def booted(dut, jigworks):
    dut.flash(jigworks.artifact)
    dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")
    dut.console.expect(r"ticker on frdm_mcxa153", timeout="5s")
    return dut

"""The components' Unity tests, on the board: every test tagged [checksum] in test/.

``unity.run`` drives the test app's menu and records each Unity test as a case under this one;
it raises (failing the test) when any of them fails.
"""

from jigworks.testkit import unity


def test_checksum(dut, jigworks):
    dut.flash(jigworks.artifact)
    unity.run(jigworks, "[checksum]", timeout="30s")

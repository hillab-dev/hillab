"""The components' Unity tests, on the board: every test tagged [checksum] in test/.

``unity.run`` drives the test app's menu and records each Unity test as a case under this one;
it raises (failing the test) when any of them fails.
"""

from hillab.testkit import unity


def test_checksum(dut, hillab):
    dut.flash(hillab.artifact)
    unity.run(hillab, "[checksum]", timeout="30s")

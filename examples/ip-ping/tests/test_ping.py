"""Two Zephyr native_sim nodes on Jigworks' simulated network: the host reaches both, then the
client pings the server with Zephyr's own net shell. On `lossy`, each direction of the link
adds 50 ms and drops 20%, so the round trip is ~100 ms longer and some pings are lost."""

import re

import pytest

COUNT = 20


@pytest.fixture(scope="module")
def nodes(node):
    for role in ("server", "client"):
        n = node(role)
        n.flash(n.image)
        n.power.on()
        n.console.expect("ipnode ready", timeout="10s")
    yield node
    for role in ("client", "server"):
        node(role).power.off()


def test_host_reaches_both(nodes, jigworks):
    net = jigworks.network
    for role in ("server", "client"):
        res = net.run(["ping", "-c", "2", "-W", "2", net.address(role)])
        assert res.returncode == 0, res.stdout


def resolve(console, server, tries=10):
    """Ping once until the server answers, so the client has the server's MAC before the
    measured pings: on a lossy link the ARP exchange itself is lost a third of the time, and a
    measurement whose 20 pings all wait on a failed ARP says nothing about the link."""
    for _ in range(tries):
        console.send(f"net ping -c 1 {server}\n")
        m = console.expect(rf"bytes from {re.escape(server)}|Ping timeout", timeout="5s")
        if m.group(0) != "Ping timeout":
            return
    raise AssertionError(f"the client never reached {server} ({tries} single pings)")


def test_node_to_node(nodes, jigworks, measure):
    console = nodes("client").console
    server = jigworks.network.address("server")
    resolve(console, server)
    console.send(f"net ping -c {COUNT} -i 200 {server}\n")
    rtts = []
    for _ in range(COUNT):
        try:
            m = console.expect(rf"bytes from {re.escape(server)}.*time=([\d.]+) ms", timeout="3s")
        except Exception:
            continue  # lost
        rtts.append(float(m.group(1)) / 1000)  # seconds: bare numbers are SI
    measure("replies", len(rtts))
    if rtts:
        measure("rtt_avg", sum(rtts) / len(rtts), "ms")
    assert rtts, "no ping replies between the nodes"

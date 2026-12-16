"""Both nodes of the topology, started: peripheral first, so the central (which connects to the
first device it hears) finds ours. On BabbleSim the order doesn't matter: the simulation starts
once both joined."""

import pytest


@pytest.fixture(scope="module")
def started(node):
    for role in ("peripheral", "central"):
        n = node(role)
        n.power.on()
        n.flash(n.image)  # each node's own build, from the topology
    return node

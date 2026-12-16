# Simulation and multi-node tests

A test can run on simulated boards as well as real ones: Zephyr's `native_sim` (the app as a
Linux program) and BabbleSim (`*_bsim` boards on a simulated 2.4 GHz radio). With a
**topology**, one test drives several nodes by role (a client and a server, a central and a
peripheral) on a simulated network or radio, and the same test runs on boards in the lab. This
page is the guide; the [plan format](plan-format.md#topologies) has every key.

Two examples cover it, both nightly on the reference bench:

* [examples/ip-ping](https://github.com/jigworks-dev/jigworks/tree/main/examples/ip-ping):
  two `native_sim` nodes on an IP network, clean and with impairments.
* [examples/ble-link](https://github.com/jigworks-dev/jigworks/tree/main/examples/ble-link):
  a BLE central and peripheral (Zephyr's heart-rate and GATT write samples) on BabbleSim and on
  two nRF52840 DKs.

## Where it runs

Simulators are Linux programs. Run them on a Linux host, or anywhere Docker or Podman runs, in
a container [runtime](plan-format.md#top-level) pinned by digest (an
[embeddedcontainers](https://github.com/embeddedcontainers/zephyr) Zephyr image, for one). Each
attempt gets a container of its own, removed at teardown.

* **`native_sim` with a network** needs Jigworks's network helper once per Linux host
  (`sudo $(which jigworks) netns install`; see
  [operating.md](operating.md#simulated-networks)). In a container, the container is the
  network and needs nothing installed.
* **BabbleSim** needs BabbleSim built on the host (in the west workspace's `tools/bsim`; see
  [operating.md](operating.md#babblesim)), or Jigworks builds it in the container image. It
  builds only on x86-64: on Apple silicon give `bsim` tests an amd64 image (Docker Desktop
  emulates it; `examples/ble-link` then takes ~7 minutes, BabbleSim's build included).

`jigworks check` says when a test can't run where it would be placed (`linux_only`,
`runtime_mismatch`).

## A topology

```yaml
topologies:
  pair:
    nodes:
      - { role: server, build: node }
      - { role: client, build: node }
    medium: { kind: ip }

tests:
  - id: ping
    topology: pair
    runner: pytest
    entry: tests/test_ping.py
    variants:
      clean: { provider: native_sim }
      lossy:
        provider: native_sim
        impairments: [{ link: server-client, delay: 50ms, loss: "20%" }]
```

Nodes are roles with a build each. The medium connects them: `ip` or `ethernet` on
`native_sim`, `ble` on `bsim` and on the lab. Impairments (`delay`, `jitter`, `loss`, ...) are
per link, or `*` for every link, and a variant can add its own, so one test covers a clean and
a lossy network.

A test without `topology` has one node, `dut`, as before: every existing plan keeps working.

## Writing the test

Tests address nodes by role (the `node` fixture; `t.node(role)` in the test kit). A node joins
when the test powers it on after flashing its image:

```python
import pytest


@pytest.fixture(scope="module")
def nodes(node):
    for role in ("server", "client"):
        n = node(role)
        n.flash(n.image)
        n.power.on()
        n.console.expect("ipnode ready", timeout="10s")
    return node


def test_host_reaches_both(nodes, jigworks):
    net = jigworks.network
    for role in ("server", "client"):
        res = net.run(["ping", "-c", "2", "-W", "2", net.address(role)])
        assert res.returncode == 0, res.stdout
```

(Abridged from `examples/ip-ping`, whose test then pings the server from the client's own net
shell and measures replies and round trips.)

* On an `ip` network each node gets a TAP, a MAC and an address (`192.0.2.1`, `.2`, ... in role
  order) from Jigworks, so builds need `CONFIG_ETH_NATIVE_TAP` but no addresses of their own.
  `jigworks.network.run()` runs a command on the network (`ping`, `nc`, a test server).
* On BabbleSim, simulated time runs far faster than real time (ten seconds of a BLE connection
  take ~0.1 s), so a variant's `sim_length` bounds the simulation and the consoles hold the
  whole run when it ends. Time behaviour from the simulated timestamps in each line
  (`d_00: @00:00:01.000000 ...`), not from when `expect()` returned.

## The same test on boards

A `lab` variant runs the topology on one station per role, leased together or not at all:

```yaml
    variants:
      sim: { provider: bsim, sim_length: 10s }
      hw:
        provider: lab
        requires:
          - { role: central, board: nrf52840dk }
          - { role: peripheral, board: nrf52840dk }
```

On `lab` a `ble` medium is the air between the boards. Builds list both targets
(`targets: [nrf52_bsim, nrf52840dk/nrf52840]`); each variant runs on the targets its provider
can run. `examples/ble-link` measures the same things both ways: a notification a second, and
GATT write throughput (~312 kbit/s each way on BabbleSim, ~285 on the DKs).

## Seeds and replay

Every simulated attempt has a seed, recorded on the record: each node gets the seed plus its
index, and BabbleSim's radio the seed itself. The same build and seed replay the same run:

```sh
jigworks repro <job-id> --exact   # rerun with the original seed; the record must match
```

On BabbleSim a replay matches console for console, radio dumps included. On `native_sim` with
an IP network, measurements taken in real time (round trips) don't replay, as nothing on a host
network does; outcomes and consoles do.

## Cleanup

Nothing a simulated attempt starts outlives it, whatever the ending: a passed or failed test's
teardown stops its nodes, BabbleSim's radio and FIFOs, and its network; a test that ignores its
timeout is killed, and every simulator it started is in a ledger that the executor sweeps when
the attempt ends (and the next engine after a crash). What had to be killed is noted on the
record (`orphans_killed`); anything left is `sim_cleanup_failed`, and the attempt `broken`.

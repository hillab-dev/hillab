# Simulation and multi-node tests

A Zephyr test can run on simulated boards as well as real ones: on `native_sim`, which runs the
app as a Linux program, and on BabbleSim, where `*_bsim` boards share a simulated 2.4 GHz radio.
(Emulating a whole board image in QEMU works for Zephyr and Yocto alike, and is covered on their
[platform pages](platforms.md).) With a topology, one test drives several nodes by role, such as
a client and a server or a central and a peripheral, on a simulated network or radio. The same test can then
run on real boards in the lab.

This guide walks through setting that up. The [plan format](plan-format.md) lists every key.

## Providers

A variant's `provider` says what opens the test's nodes:

| Provider | Opens |
| --- | --- |
| `lab` | Boards on leased stations, one station per role |
| `qemu` | One node in QEMU, booted with the command its build recorded |
| `native_sim` | Each node as a Zephyr `native_sim` program, optionally on a simulated IP network |
| `bsim` | Each node as a BabbleSim device on one simulated 2.4 GHz radio |

A provider can take settings of its own in `with:`, beside `provider:`. Of the four, only
`bsim` has any: `sim_length`, the simulated time. Other packages can add providers, for
simulators such as Renode or an Arm FVP. They are named in a plan the same way, and
`hillab extensions` lists the ones installed. [Writing providers](writing-providers.md) shows
how to write one.

Two examples cover it, and both run nightly on the reference bench:

* [examples/ip-ping](https://github.com/hillab-dev/hillab/tree/main/examples/ip-ping) runs two
  `native_sim` nodes on an IP network, once clean and once with impairments.
* [examples/ble-link](https://github.com/hillab-dev/hillab/tree/main/examples/ble-link) runs a
  BLE central and peripheral (Zephyr's heart-rate and GATT write samples) on BabbleSim and on two
  nRF52840 DKs.

## Where simulations run

Simulators are Linux programs. You can run them on a Linux host, or anywhere Docker or Podman
runs, inside a container runtime pinned by digest. An
[embeddedcontainers](https://github.com/embeddedcontainers/zephyr) Zephyr image is one option.
Each attempt gets its own container, which is removed at teardown.

`native_sim` with a network needs HIL Lab's network helper, installed once per Linux host with
`sudo $(which hillab) netns install`. [Running a lab](operating.md#simulated-networks) covers it. Inside a
container, the container is the network, so nothing needs installing.

BabbleSim on a host needs to be built there, in the west workspace's `tools/bsim` (see
[running a lab](operating.md#babblesim)). In a container, or when the plan pins a Zephyr version, HIL Lab builds it for you.
BabbleSim only builds on x86-64. On Apple silicon, give `bsim` tests an amd64 image and Docker
Desktop will emulate it. `examples/ble-link` then takes about 7 minutes, including BabbleSim's
build.

`hillab check` tells you when a test can't run where it would be placed, with `linux_only` or
`runtime_mismatch`.

## Define a topology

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

Each node is a role with a build. The medium connects the nodes. On `native_sim` it can be `ip`
or `ethernet`. On `bsim` and in the lab it is `ble`.

Impairments such as `delay`, `jitter` and `loss` apply per link, or to every link with `*`. A
variant can add its own impairments, so one test can cover both a clean and a lossy network.

A test without `topology` has a single node called `dut`, so existing plans keep working
unchanged.

## Write the test

Tests address nodes by role, through the `node` fixture in pytest or `t.node(role)` in the test
kit. A node joins the network when the test powers it on after flashing its image:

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


def test_host_reaches_both(nodes, hillab):
    net = hillab.network
    for role in ("server", "client"):
        res = net.run(["ping", "-c", "2", "-W", "2", net.address(role)])
        assert res.returncode == 0, res.stdout
```

This is abridged from `examples/ip-ping`. The full test goes on to ping the server from the
client's own net shell and measures the replies and round trips.

### On an IP network

HIL Lab gives each node a TAP interface, a MAC and an address (`192.0.2.1`, `.2`, and so on, in
role order). Builds need `CONFIG_ETH_NATIVE_TAP` but no addresses of their own.
`hillab.network.run()` runs a command on the network, for example `ping`, `nc` or a test server.

### On BabbleSim

Simulated time runs far faster than real time: ten seconds of a BLE connection take about
0.1 s. The variant's `sim_length` setting bounds the simulation, and when it ends the consoles
hold the whole run. Older plans set `sim_length` on the variant itself, which still works.
Measure timing from the simulated timestamps in each line (`d_00: @00:00:01.000000 ...`), not
from when `expect()` returned.

## Run the same test on boards

A `lab` variant runs the topology on one station per role. HIL Lab leases the stations together
or not at all:

```yaml
    variants:
      sim: { provider: bsim, with: { sim_length: 10s } }
      hw:
        provider: lab
        requires:
          - { role: central, board: nrf52840dk }
          - { role: peripheral, board: nrf52840dk }
```

In the lab, a `ble` medium is the air between the boards. The build lists both targets
(`targets: [nrf52_bsim, nrf52840dk/nrf52840]`), and each variant runs on the targets its
provider can run.

`examples/ble-link` measures the same things both ways: one notification a second, and GATT
write throughput. Throughput is about 312 kbit/s each way on BabbleSim and about 285 kbit/s on
the DKs.

## Replay a run from its seed

Every simulated attempt has a seed, stored on its record. Each node gets the seed plus its
index, and BabbleSim's radio gets the seed itself. The same build with the same seed replays
the same run:

```sh
hillab repro <job-id> --exact   # rerun with the original seed; the record must match
```

On BabbleSim, a replay matches console for console, radio dumps included. On `native_sim` with
an IP network, outcomes and consoles replay, but measurements taken in real time (such as round
trips) don't, as with anything on a host network.

## Cleanup

Nothing a simulated attempt starts outlives it, however the attempt ends.

* When a test passes or fails, its teardown stops its nodes, BabbleSim's radio and FIFOs, and
  its network.
* A test that ignores its timeout is killed. Every simulator it started is recorded in a ledger,
  and the executor sweeps the ledger when the attempt ends. After a crash, the next engine to
  start sweeps it instead.
* Anything that had to be killed is noted on the record as `orphans_killed`. If something is
  still left over, the record gets `sim_cleanup_failed` and the attempt is `broken`.

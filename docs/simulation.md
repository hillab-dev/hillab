# Simulation and multi-node tests

A Zephyr test can run on simulated boards as well as real ones: on `native_sim`, which runs the
app as a Linux program, and on BabbleSim, where `*_bsim` boards share a simulated 2.4 GHz radio.
With a topology, one test drives several nodes by role, such as a client and a server or a
central and a peripheral, on a simulated network or radio. The same test can then run on real
boards in the lab. (QEMU, which emulates a whole board image for Zephyr and Yocto alike, is
covered on the [platform pages](platforms.md).)

This guide walks through setting that up. The [plan format](plan-format.md) lists every key.

## Providers

A variant's `provider` says what opens the test's nodes:

| Provider | Opens |
| --- | --- |
| `lab` | Boards on leased stations, one station per role |
| `qemu` | One node in QEMU, booted with the command its build recorded. An [ESP-IDF build](esp-idf.md#run-without-a-board) boots in Espressif's QEMU |
| `native_sim` | Each node as a Zephyr `native_sim` program, optionally on a simulated IP network |
| `bsim` | Each node as a BabbleSim device on one simulated 2.4 GHz radio |

A provider can take settings of its own in `with:`, beside `provider:`. Of the four, only
`bsim` has any: `sim_length`, the simulated time. Other packages can add providers, for
simulators such as Renode or an Arm FVP. They are named in a plan the same way, and
`hil extensions` (`hil` is an alias for `hillab`) lists the ones installed.
[Writing providers](writing-providers.md) shows how to write one.

Two examples cover it. Both have run on the reference bench, and no CI job runs them:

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

* `native_sim` needs Linux. On the host it also needs x86, unless the target is
  `native_sim/native/64`, a 64-bit build that runs on x86-64 and aarch64 hosts. Zephyr's default
  `native_sim` is a 32-bit x86 build. The demo uses `native_sim/native/64`.
* `bsim` needs Linux and x86-64, because BabbleSim only builds there. On Apple silicon, give
  `bsim` tests an amd64 image and Docker Desktop will emulate it. `examples/ble-link` then takes
  about 7 minutes, including BabbleSim's build.
* `qemu` runs the QEMU the build recorded, found on the host. It needs no container.
* `lab` needs a station with the boards, wherever that is.

Where each provider runs, by host operating system:

| Provider | Linux | macOS | Windows |
| --- | --- | --- | --- |
| `native_sim` | On the host (x86, or `native_sim/native/64`), or in a container | In a container only. The host refuses it | Not supported |
| `bsim` | On the host (x86-64), or in a container | In an amd64 container only, emulated on Apple silicon | Not supported |
| `qemu` | Yes. Zephyr's SDK ships QEMU, and `HILLAB_QEMU_BIN` overrides the one it finds | Install QEMU with `brew install qemu`. No QEMU test run on a Mac is recorded | Yes, with QEMU from winget and `QEMU_BIN_PATH`: [the SDK's own doesn't start](quickstart.md#2-install-the-toolchain-and-an-emulator) |
| `lab` | On a bench host with the boards | On a Mac bench host. Boards plugged into a Mac haven't had a flash-and-run drill | On a Windows bench host with the boards |

`native_sim`, BabbleSim and simulated networks need Linux, so on Windows `hil run` refuses a plan
with those tests before it starts, and names them. Leave them out with `--variant`. A coordinator and its workers don't run there.

!!! warning "Windows: not yet verified"
    Running HIL Lab inside WSL2 should give you the Linux column, but nobody has tried it.

`hil check` tells you when a test can't run where it would be placed, with `linux_only` or
`runtime_mismatch`.

On a Linux host without a container, two things need setting up once: the network helper, for
`native_sim` on a simulated network, and BabbleSim itself.

### Simulated networks on a host {#simulated-networks}

A `native_sim` test whose topology has an `ip` or `ethernet` medium runs in a network of its
own: a bridge, a TAP per node, and the impairments applied with `tc netem`. All of it lives in a
user and network namespace that disappears with the attempt. No host interface is touched and
nothing runs as root. On the host, you need Linux with `nsenter` (util-linux), `ip` and `tc`
(iproute2), and the `tun`, `bridge` and `sch_netem` kernel modules. Inside a container, the
container is the network, so nothing needs installing ([runtimes](plan-format.md#runtimes)).

Ubuntu 24.04 and later don't let unprivileged programs create user namespaces
(`kernel.apparmor_restrict_unprivileged_userns=1`). Instead of lifting that for every program,
install HIL Lab's small `hillab-netns` helper with an AppArmor profile that allows it for that
one file. Do this once per host:

```sh
sudo $(which hillab) netns install    # /usr/local/libexec/hillab/hillab-netns + profile
hil netns check                       # as yourself: builds and tears down a test network
```

The helper only creates the namespace and waits; HIL Lab builds the network inside it. It runs
with `/usr/bin/python3` (3.12 or later), and only the installing user's group may run it.
`sudo hil netns uninstall` removes the helper and the profile. Other Linux distributions
allow unprivileged user namespaces and need no install; `hil netns check` tells you so.
Without either, these tests are `broken` with `network_setup_failed` and a hint to install the
helper.

### BabbleSim on a host {#babblesim}

When the plan names a Zephyr version, or the tests run in a container, HIL Lab builds BabbleSim
itself ([runtimes](plan-format.md#runtimes), [environments](plan-format.md#environments)). The
rest of this section is for the Zephyr HIL Lab finds on the host. There, BabbleSim has to be
built on the host that runs the tests, and the daemon (or `hil run`) started with
`BSIM_OUT_PATH` pointing at it. Zephyr's `*_bsim` builds also need `BSIM_COMPONENTS_PATH`.

In a west workspace, add `nrf_hw_models` and the `babblesim_*` projects to the manifest's
`name-allowlist` (Zephyr's `west.yml` lists them in the `babblesim` group), enable the group with
`group-filter: [+babblesim]`, and run `west update`. Then build it:

```sh
cd tools/bsim
ln -s components/common/Makefile Makefile
BSIM_OUT_PATH=$PWD BSIM_COMPONENTS_PATH=$PWD/components make everything -j8
```

Set `BSIM_OUT_PATH=<workspace>/tools/bsim` and
`BSIM_COMPONENTS_PATH=<workspace>/tools/bsim/components` in the daemon's environment. For
systemd, that means `Environment=` lines in the unit. A `bsim` attempt without BabbleSim is
`broken` with `sim_setup_failed`.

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

A test without `topology` has a single node called `dut`.

`hil check` refuses what HIL Lab doesn't run yet:

* **Several nodes on QEMU.** `qemu` runs one node. A topology with more nodes needs `native_sim`,
  `bsim`, `lab` or a provider from a package.
* **A medium the provider doesn't carry.** `native_sim` takes `ip` and `ethernet`. `bsim` and
  `lab` take only `ble`. An `ip` medium on a `lab` variant is refused.
* **Impairments on any medium but `ip` and `ethernet`.** A `ble` topology can't be impaired,
  and neither can one with no medium.
* **A mix of providers in one topology.** A per-node `provider` is rejected.
* **`medium.services`.** Run a helper with `network.run()`, or as a node.
* **Other runners.** With more than one node, only the `hillab` and `pytest` runners address
  the nodes by role. Twister tests can't use a topology at all.
* **Builds with no target in common.** The builds of a topology's nodes must share a target,
  unless a variant names its own `target`.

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
hold the whole run. `sim_length` set on the variant itself, as older plans do, still works.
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

The stations can be on different bench hosts, whose clocks aren't synchronized. If the test times
one board against another, add `same_host: true` to the topology
([times from two boards](writing-tests.md#times-from-two-boards)).

`examples/ble-link` measures the same things both ways: one notification a second, and GATT
write throughput. Throughput is about 312 kbit/s each way on BabbleSim and about 285 kbit/s on
the DKs.

## Replay a run from its seed

Every simulated attempt has a seed, stored on its record. On `native_sim`, node `i` (in role
order) gets the seed plus `i`. On BabbleSim, the radio gets the seed itself and node `i` the seed
plus `i + 1`. The same build with the same seed replays
the same run.

`hil repro <job-id>` reruns a simulated job with its original seed and compares the two
records: artifact, seed, outcome, measurements and consoles, ignoring host timestamps. With
`--exact`, the job counts as reproduced only if all of those match:

```sh
hil repro <job-id> --exact      # rerun with the original seed; the record must match
```

On BabbleSim and on `native_sim` without a network, a replay matches console for console, radio
dumps included. A `native_sim` node on an IP network talks through the host's network stack, so
its outcomes and consoles replay, but measurements taken in real time (such as round trips)
don't.

## Cleanup

Nothing a simulated attempt starts outlives it, however the attempt ends.

* When a test passes or fails, its teardown stops its nodes, BabbleSim's radio and FIFOs, and
  its network.
* A test that ignores its timeout is killed. Every simulator it started is recorded in a ledger,
  and HIL Lab sweeps the ledger when the attempt ends. If the process running the attempt
  crashed, the next run on that machine sweeps it instead.
* Anything that had to be killed is noted on the record as `orphans_killed`. If something is
  still left over, the record gets `sim_cleanup_failed` and the attempt is `broken`.

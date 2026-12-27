---
description: Write a provider that lets HIL Lab run tests on another simulator or another kind of node.
---

# Writing providers

A provider is what a variant's `provider:` names. It opens an attempt's nodes, the boards or
simulated devices a test drives, and stops them afterwards. HIL Lab's own providers (`lab`,
`qemu`, `native_sim` and `bsim`) are found the same way as other packages' providers, so you
can add a simulator such as Renode, Wokwi or an Arm FVP without changing HIL Lab.

A complete, packaged example is
[`examples/provider-stdio`](https://github.com/hillab-dev/hillab/tree/main/examples/provider-stdio),
which runs a simulator that has the board's UART on standard input and output.

## Before you write one

HIL Lab runs QEMU (`qemu`), Zephyr's `native_sim` and BabbleSim (`bsim`) itself, and `lab` runs a
test on a bench station. See [simulation](simulation.md). A test with `runner: command` doesn't
open its variant's nodes, so its own script can start a simulator, without a provider.

Write a provider when tests should drive the simulated board the way they drive a real one:
through `dut.power`, `dut.flash` and `dut.console`, with the same test code on a `lab` variant
and a simulated one, and with the simulator stopped and cleaned up after every attempt.

## An example: a simulator with a console on stdout

This provider runs one node in a simulator that loads the build's ELF and prints the board's
UART on stdout. The power, flash and console objects are ordinary drivers from the same
package, written as [Writing drivers](writing-drivers.md) describes. The provider's job is to
make them for each node, hand them to HIL Lab, and stop the simulator at the end.

```python
from pydantic import BaseModel, ConfigDict

from hillab.station.drivers.base import ActionLog
from hillab.station.handle import Node, StationHandle
from hillab.station.providers.base import Opened

from my_sim.drivers import SimConsole, SimFlash, SimPower, Simulator


class MySimSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machine: str = "stm32f4_discovery"  # the simulator's machine description
    speed: float = 1.0  # simulated time per real second


class MySim:
    name = "mysim"
    kind = "emulated"
    Settings = MySimSettings

    def requires(self, target):
        return []  # it runs anywhere its binary is on PATH

    def realizes(self, target):
        return target.startswith("stm32f4_disco")

    def open(self, ctx):
        settings = ctx.settings
        actions = ActionLog(path=ctx.attachments / "driver-actions.log")
        sim = Simulator(settings.machine, settings.speed, workdir=ctx.workdir("mysim"))
        console = SimConsole(sim, log_path=ctx.attachments / "console-dut.log", actions=actions)
        console.open()
        node = Node(
            "dut",
            ctx.spec.target,
            {"target": ctx.spec.target or "", "provider": self.name},
            SimPower(sim, actions=actions),
            SimFlash(sim, actions=actions),
            console,
            actions,
        )
        handle = StationHandle(id=f"mysim/{ctx.spec.target}", nodes={"dut": node}, actions=actions)

        def stop():
            sim.kill()
            return [] if sim.stopped() else ["mysim"]

        return Opened(handle, stop)
```

Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."hillab.providers"]
mysim = "my_sim.provider:MySim"
```

Then name it in a variant, with its settings under `with:`:

```yaml
tests:
  - id: smoke
    build: app
    entry: tests/smoke.py:test
    variants:
      sim: { provider: mysim, with: { speed: 0.5 } }
      hw: { provider: lab, requires: { board: stm32f4_disco } }
```

The rest of this page explains each part.

## The provider class

HIL Lab makes one instance of the class and reads these attributes from it:

| Attribute | What it says |
| --- | --- |
| `name` | The name a plan uses in `provider:`. The same as its entry point's name: lower case letters, digits, `-` and `_`, starting with a letter |
| `kind` | `host` (runs as a program on the host), `emulated` or `hardware`. It is the variant's kind, which `hil run --only` filters on (`hil` is an alias for `hillab`) |
| `requires(target)` | What the machine that runs the attempt needs, as a list of `hillab.placement.Requirement` (an OS or an architecture). Return `[]` when it runs anywhere |
| `open(ctx)` | Opens the attempt's nodes and returns them (see [`open()`](#open)) |
| `Settings` | Optional. A pydantic model of the settings a variant may give in `with:` (see [Settings](#settings)) |
| `realizes(target)` | Optional. Whether it can run a build for `target` |
| `claims(target)` | Optional. Whether `target` is only the simulator's, never a board's. Without it, everything `realizes` accepts is |
| `multi_node` | Optional, `False` by default. Whether it opens a topology of several nodes |
| `media` | Optional, empty by default. The topology media it simulates: `ip`, `ethernet` or `ble` |
| `seeded` | Optional, `False` by default. Whether an attempt without a seed gets a fresh one, stored on the record so `hil repro --exact` can replay it |
| `runs_in_runtime` | Optional, `False` by default. Whether it runs the binary its build made, in the container runtime the build ran in |
| `api` | Optional. The provider API version the class was written for, 1 if it doesn't say (see [the API version](extending.md#the-api-version)) |

A class that registers under a name it doesn't have, that has no `requires()` or `open()`, or
that asks for an API version this HIL Lab doesn't support isn't loaded. `hil extensions`
lists it with the reason.

`realizes` decides which build targets a variant runs on when it doesn't name a `target`. A
`mysim` variant on a build with `targets: [stm32f4_disco, nrf52840dk/nrf52840]` runs on
`stm32f4_disco` only. A provider without `realizes` runs on every target of the build. A `lab`
variant skips the targets that a simulator's `realizes` accepts, so the same build can list
both kinds of target. If a board can run those builds too, as with an ESP32 in QEMU, add
`claims(target)` and return true only for targets no board has.

`hil check` uses `multi_node` and `media` to refuse a topology the provider can't open,
before anything runs. With `runs_in_runtime`, it also requires the test's runtime to match its
builds' runtime, since a binary runs where it was built.

## `open()`

`open(ctx)` gets an `Opening`:

- `ctx.spec` is the attempt spec (`hillab.runners.spec.AttemptSpec`): the target, the seed,
  the topology's nodes and their images (`spec.nodes`, by role), its medium, and the
  directories the attempt uses.
- `ctx.roles` lists the topology's roles in plan order. A test without a topology has one
  node, `dut`.
- `ctx.settings` is an instance of your `Settings` model, checked, with your defaults filled
  in. It is `None` for a provider without `Settings`.
- `ctx.attachments` is the attempt's attachments directory. Write console logs and anything
  else worth keeping there.
- `ctx.workdir(name)` is a directory for your own files under the attempt's work directory.
  HIL Lab doesn't create it.
- `ctx.container(extra_mounts)` starts the attempt's container when the job has a container
  runtime, and returns `(engine, name)`. Without a runtime it returns `None`, and the nodes run
  on the host. Run your simulator's processes in it with `engine.exec_argv(name, argv)`.

Return `Opened(handle, stop)`. `handle` is a `StationHandle` with one `Node` per role, which is
what the test sees as `t.station` or through the `node` fixture. Each node needs power, flash
and console drivers. The runner flashes the node's image and powers it on, so a simulated node
usually starts its simulator in `power.on()`, not in `open()`.

`stop()` is called once, after the handle is closed, however the test ended. Stop everything
you started, including a container, and return what is still running as a list of short names.
An empty list means the cleanup worked.

Put every process you start in the attempt's ledger, so that a test killed at its timeout
doesn't leave it running: call `hillab.station.children.register(pid, "mysim", paths)` after you
start it. HIL Lab sweeps the ledger when the attempt ends.

## Settings

A provider that needs options of its own gives its class a `Settings` pydantic model. A variant
sets them in `with:`, beside `provider:`, and `open()` reads them as `ctx.settings`.
`hil check` reports a variant's bad `with:` as `provider_settings`, naming the test, the
variant, the provider and the setting. A provider without `Settings` takes no settings, so any
`with:` is an error for it. [Settings in a plan](extending.md#settings-in-a-plan-with) has the
rules every kind shares, including the second check, with `bad_settings`, on the machine that
runs the attempt.

## Errors and blame

When `open()` can't start the simulator, raise `hillab.station.drivers.base.DriverError` with a
code, such as
`DriverError("mysim not found on PATH", code="sim_setup_failed")`. The attempt is then `broken`
with that diagnosis, which blames the lab, and HIL Lab removes a container that
`ctx.container()` started.

Whatever `stop()` returns goes on the record as `sim_cleanup_failed`, of kind `station`, and the
attempt is `broken`.

The drivers on your nodes raise their own errors, which count as
[a driver's errors](writing-drivers.md#errors-and-blame) do.

## Packaging

Register each provider in the `hillab.providers` entry-point group, under its name:

```toml
[project.entry-points."hillab.providers"]
mysim = "my_sim.provider:MySim"
```

Install the package into HIL Lab's own environment wherever plans are checked and tests run:
your own machine for `hil check` and `hil run`, the coordinator, and every worker that
takes test jobs. [Install](install.md#packages-your-tests-and-extensions-use) shows how. The
coordinator needs it even when only workers run its tests, since it plans the run from the
provider's kind and targets.

`hil check` reports a provider that isn't installed with `unknown_provider`, and lists the
ones that are. An attempt on a worker without it is `broken` with `unsupported_driver_call`.

## Testing a provider

Open the provider against an `AttemptSpec` you build by hand, and check what `open()` returns
and that `stop()` leaves nothing behind. For a run through the whole scheduler, add a variant
with your provider to a plan and run `hil run`. HIL Lab's own tests do this with a provider
whose nodes are its fake drivers (`hillab.station.drivers.fake`), which keep a pretend board's
state in a file.

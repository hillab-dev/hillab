---
description: Add drivers, runners, providers, build systems and plug-ins to HIL Lab from your own Python package.
---

# Extending HIL Lab

You can add to HIL Lab from your own Python package, without changing HIL Lab. HIL Lab's own
drivers, runners, providers, build systems and plug-ins are registered the same way as yours, so
yours sit beside them and work the same.

## What you can add

A package can add five main kinds of extension. Each has a guide, and a complete package to
start from:

| Kind | What it adds | Named in | Guide | Example |
| --- | --- | --- | --- | --- |
| Driver | One capability of a bench device: power, a console, flashing, GPIO, a meter or another instrument | the inventory, under a device's slot: `power: { driver: uhubctl }` | [Writing drivers](writing-drivers.md) | [A Shelly smart plug](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly) |
| Runner | A way to run a test and turn its output into a record | a test's `runner:` | [Writing runners](writing-runners.md) | [TAP output](https://github.com/hillab-dev/hillab/tree/main/examples/runner-tap) |
| Provider | What opens a test's nodes, such as a simulator | a variant's `provider:` | [Writing providers](writing-providers.md) | [A simulator on stdin and stdout](https://github.com/hillab-dev/hillab/tree/main/examples/provider-stdio) |
| Build system | A way to build firmware or an image, with its environments if it has any | a build's `system:` | [Writing build systems](writing-build-systems.md) | [CMake](https://github.com/hillab-dev/hillab/tree/main/examples/build-system-cmake) |
| Plug-in | A part of the coordinator: who can log in, where results are published, how the queue is ordered, extra commands and API routes | `config.yaml`, under `plugins:` | [Writing plug-ins](writing-plugins.md) | [A log of runs](https://github.com/hillab-dev/hillab/tree/main/examples/plugin-run-log) |

A package can also add a backend: another implementation of a part HIL Lab already has, picked
by name in `config.yaml` or on the command line:

| Group | What it adds | Picked by |
| --- | --- | --- |
| `hillab.forges` | A code host for commit statuses and PR comments | a repo's `forge.kind` |
| `hillab.notifiers` | A chat or push service for messages about runs | a `notify` entry's `kind` |
| `hillab.sandboxes` | Where a worker runs an untrusted test | `sandbox.backend` |
| `hillab.secret_stores` | Where secrets are kept | `secret_store.backend` |
| `hillab.audit_sinks` | Where the audit log is written | `audit.backend` |
| `hillab.mirrors` | Where the results store is copied offsite | `store.mirror.backend` |
| `hillab.reporters` | A file format for one run's results, such as JUnit XML | `hil report --format` (`hil` is an alias for `hillab`) |

[Writing plug-ins](writing-plugins.md#backends) describes what each of the first six needs. A
reporter has a `name` and a `write(run, tree, out_dir)` method that returns the files it wrote.

### Shared equipment

[Shared equipment](concepts.md#shared-equipment) isn't a kind of its own: drivers and plug-ins
take part in it through optional hooks, so a relay board, a power strip or a network switch can
be blamed instead of the boards behind it.

| Hook | On | What it does | Guide |
| --- | --- | --- | --- |
| `equipment(settings)` | a driver | Names the pieces a station sits behind | [Writing drivers](writing-drivers.md#shared-equipment) |
| `equipment_check(piece_id, settings)` | a driver | Checks a piece without switching anything, when it's requalified | [Writing drivers](writing-drivers.md#shared-equipment) |
| `equipment_seen(piece_id, settings)` | a driver | Says when a piece has gone or come back, so it can return by itself | [Writing drivers](writing-drivers.md#shared-equipment) |
| `DriverError(..., equipment=...)` | a driver | Charges a fault to a piece instead of the board | [Writing drivers](writing-drivers.md#errors-and-blame) |
| `powered(settings)` | a power driver | Says whether the board's power is on, so the idle board check can run | [Writing drivers](writing-drivers.md#is-the-board-switched-on) |
| `equipment(piece, state, detail, stations)` | a plug-in's publisher | Hears when a piece changes state, for chat, a pager or a team dashboard | [Writing plug-ins](writing-plugins.md#hooks-every-plug-in-answers) |

Pieces no driver can see, such as a passive hub, are named in the
[inventory](inventory-format.md#equipment).

### What isn't an extension

HIL Lab doesn't load or call the tools that set up your machines and connect them, such as
Ansible or Tailscale. [Hosts and the host network](hosts.md) says where they fit.

## How HIL Lab finds an extension

An extension is a Python object named in your package's `pyproject.toml`, under its group's
[entry points](https://packaging.python.org/en/latest/specifications/entry-points/):

```toml
[project.entry-points."hillab.drivers"]
"power.relay" = "my_bench_drivers:RelayPower"

[project.entry-points."hillab.runners"]
robot = "my_runners.robot:RobotRunner"

[project.entry-points."hillab.providers"]
mysim = "my_sim.provider:MySim"

[project.entry-points."hillab.build_systems"]
cmake = "my_build_systems:CMake"

[project.entry-points."hillab.plugins"]
pager = "my_plugins.pager:plugin"
```

The entry point's name is the name a plan, an inventory or `config.yaml` uses, and the object's
own `name` must match it. A driver's entry point is `<slot>.<name>`. A name is lower case letters,
digits, `-` and `_`, starting with a letter.

Each process reads a group the first time it needs it, and keeps what it found. An extension
doesn't load if it fails to import, if it lacks what its group needs, if its name doesn't match,
or if it asks for an [API version](#the-api-version) this HIL Lab doesn't support. HIL Lab logs
why and carries on with the rest, and `hil extensions` lists it with the reason. When two
packages register the same name, one of them loads and the other is logged and ignored.

## Where to install it

An extension goes into HIL Lab's own environment, the same way as
[the packages your tests use](install.md#packages-your-tests-and-extensions-use). Which
machines need it depends on its kind:

- A driver goes wherever the station is served: the agent's host for a remote station, or the
  coordinator for a station it serves itself.
- A runner goes wherever plans are checked and its tests run: your own machine for
  `hil check`, the coordinator, and every worker that takes test jobs.
- A provider goes in the same places as a runner. The coordinator always needs it, since it
  plans runs from it.
- A build system goes wherever plans are checked and built: your own machine, the coordinator,
  and every worker that offers its builds (`hil worker --builds <system>`).
- A plug-in goes on the coordinator, and on any machine that runs one of its commands:
  `hil login` on a laptop, or `hil worker` on a worker.

Restart a daemon, agent or worker after you install an extension, so it loads it.

## The API version

Each group has an API version. An extension can say which version it was written for with an
`api` attribute:

```python
class RelayPower:
    slot = "power"
    name = "relay"
    api = 1
```

Without `api`, the extension is taken to be written for version 1. The current version of every
group is 1.

When a change to HIL Lab would break extensions, the group's version goes up. If HIL Lab doesn't
support an extension's version, the extension doesn't load. `hil extensions` shows it with the
version it asked for and the versions HIL Lab supports.

## Settings in a plan (`with:`)

Runners, providers and build systems take settings from the plan, in a `with:` beside the key
that names them:

| Kind | `with:` goes beside | `hil check` reports errors as | Your code reads them from |
| --- | --- | --- | --- |
| Runner | a test's `runner:` | `runner_settings` | `spec.settings_as(self.Settings)` in `run()` |
| Provider | a variant's `provider:` | `provider_settings` | `ctx.settings` in `open()` |
| Build system | a build's `system:` | `build_settings` | the `settings` argument of `command()` |

Drivers take their settings from the inventory, and plug-ins from `config.yaml`; their guides
explain how.

To take settings, give the class a pydantic model named `Settings`:

```python
from typing import Literal

from pydantic import BaseModel, ConfigDict


class TapSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    todo: Literal["skip", "fail"] = "skip"


class TapRunner:
    name = "tap"
    Settings = TapSettings
```

`hil check` checks each `with:` against the model, and each error names the test, variant or
build, the extension and the setting (`with.todo: Input should be 'skip' or 'fail'`). These are
errors:

- a value of the wrong type, or one the model refuses;
- a required setting that `with:` leaves out;
- a key the model doesn't have, unless the model sets `extra="allow"`;
- any `with:` at all, for an extension without `Settings`.

A setting left out gets the model's default, and your code gets an instance of the model with
the defaults filled in. When the extension isn't installed where `hil check` runs, the check
reports the unknown name and leaves `with:` alone. A build with its own `command:` doesn't run
its system, so a `with:` on it is a warning, `build_settings_unused`.

The machine that runs an attempt or a build checks the settings again, with its own copy of the
extension, before it starts. If that copy refuses them, because a worker has another version of
the package, the attempt or build is `broken` with `bad_settings`.

A runner's and a provider's settings travel to that machine as JSON. Keep their types to what
pydantic can read back from JSON: strings, numbers, booleans, lists, dicts, and types such as
paths and dates that it parses from strings.

The plan's side of `with:` is in [plan format](plan-format.md#settings).

## Seeing what is installed

`hil extensions` lists every driver, runner, provider, build system, plug-in and backend
installed here. For each it shows its API version and where it comes from: a package and its
version, or a module path. Drivers also show their maturity, and plug-ins show whether the
home's `config.yaml` makes them active or off.

```sh
hil extensions
```

```text
driver        power.relay  api 1  experimental  my-bench-drivers 0.3.0
runner        robot        api 1                my-runners 1.2.0
plugin        pager        api 1  active        my-plugins 0.1.0
forge kind    github       api 1                hillab 0.17.0
provider      mysim        api 1                my-sim 0.2.0
build system  cmake        api 1                my-build-systems 0.1.0
```

After the list come the extensions that didn't load, with the reason, and any plug-ins that
[`HILLAB_PLUGINS`](writing-plugins.md#turning-plug-ins-off) left out. A plug-in's public methods
that aren't hooks are named too. `--json` gives the same in a versioned envelope, which also says
whether each plug-in has `Settings` and whether `config.yaml` has an entry for it. `--home`
checks another home's `config.yaml`.

`hil lab drivers` lists only the drivers, by slot, without their API version.

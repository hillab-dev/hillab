# Extending HIL Lab

You can add to HIL Lab from your own Python package, without changing HIL Lab. A package
can add five main kinds of extension:

| Kind | Entry-point group | What it adds |
| --- | --- | --- |
| Driver | `hillab.drivers` | One capability of a bench device: power, a console, flashing, GPIO, a meter, or another instrument |
| Runner | `hillab.runners` | A way to run a test and turn its output into a record, named by a test's `runner:` in the plan |
| Provider | `hillab.providers` | What opens a test's nodes, such as a simulator, named by a variant's `provider:` in the plan |
| Build system | `hillab.build_systems` | A way to build firmware or an image, named by a build's `system:` in the plan, with its environments if it has any |
| Plug-in | `hillab.plugins` | A part of the coordinator: who can log in, where results are published, how the queue is ordered, extra commands and API routes |

HIL Lab's own drivers, runners, providers, build systems and plug-ins register the same way, so
yours sit beside them and work the same. See [writing drivers](writing-drivers.md),
[writing runners](writing-runners.md), [writing providers](writing-providers.md),
[writing build systems](writing-build-systems.md) and
[writing plug-ins](writing-plugins.md).

A package can also add one of these, each picked by name in `config.yaml` or on the command
line:

| Group | What it adds | Picked by |
| --- | --- | --- |
| `hillab.forges` | A code host for commit statuses and PR comments | a repo's `forge.kind` |
| `hillab.notifiers` | A chat or push service for messages about runs | a `notify` entry's `kind` |
| `hillab.sandboxes` | Where a worker runs an untrusted test | `sandbox.backend` |
| `hillab.secret_stores` | Where secrets are kept | `secret_store.backend` |
| `hillab.audit_sinks` | Where the audit log is written | `audit.backend` |
| `hillab.mirrors` | Where the results store is copied offsite | `store.mirror.backend` |
| `hillab.reporters` | A file format for one run's results, such as JUnit XML | `hillab report --format` |

[Writing plug-ins](writing-plugins.md) describes what each of the first six needs. A
reporter has a `name` and a `write(run, tree, out_dir)` method that returns the files it
wrote.

## How HIL Lab finds an extension

An extension is a Python object named in your package's `pyproject.toml`, under its group:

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

Install the package into HIL Lab's own environment, the same way as
[the packages your tests use](install.md#packages-your-tests-and-drivers-use). HIL Lab reads
each group the first time it needs it. An extension that fails to import, or that doesn't
have what its group needs, doesn't load. HIL Lab logs why and carries on with the rest.

Where each kind has to be installed:

- A driver goes wherever the station is served: the agent's host for a remote station, or the
  coordinator for a station it serves itself.
- A runner goes wherever plans are checked and its tests run: your own machine for
  `hillab check`, the coordinator, and every worker that takes test jobs.
- A provider goes in the same places. The coordinator always needs it, since it plans runs from
  it.
- A build system goes wherever plans are checked and built: your own machine, the coordinator,
  and every worker that offers its builds (`hillab worker --builds <system>`).
- A plug-in goes on the coordinator, and on any machine that runs one of its commands:
  `hillab login` on a laptop, or `hillab worker` on a worker.

## The API version

Each group has an API version. An extension can say which version it was written for with
an `api` attribute:

```python
class RelayPower:
    slot = "power"
    name = "relay"
    api = 1
```

Without `api`, the extension is taken to be written for version 1. The current version of
every group is 1.

When a change to HIL Lab would break extensions, the group's version goes up. If HIL Lab
doesn't support an extension's version, the extension doesn't load. `hillab extensions` shows
it with the version it asked for and the versions HIL Lab supports.

## Plug-ins

A plug-in is an object with a `name` and a `configured(config)` method. It also has one or
more hooks: methods with names HIL Lab knows, which it calls at set points. Examples are
`after_run`, called once a run is recorded, and `routers`, which adds API routes.

A plug-in is active when `configured(config)` returns true for the coordinator's
`config.yaml`. A plug-in from another package usually looks for its own entry under `plugins:`
there, where it also takes its settings ([writing plug-ins](writing-plugins.md#settings)). Most hooks are called only on
active plug-ins. A few, such as `commands` (which adds CLI commands) and `metadata` (which
adds database tables), are called on every installed plug-in, so that the commands and the
database don't change with the configuration.

The signature of each hook is a Protocol in `hillab.extensions`. Name the ones you implement
as base classes, and pyright checks your methods against them:

```python
from hillab.extensions import AfterRunHook


class Pager(AfterRunHook):
    name = "pager"

    def configured(self, config) -> bool:
        return True

    def after_run(self, config, root, run) -> None:
        if run.outcome == "failed":
            ...  # page whoever is on call


plugin = Pager()
```

A public method whose name isn't a hook is logged as a warning when the plug-in loads. That
catches a misspelled hook, which would otherwise never be called. Give helper methods a
leading underscore.

Most hooks are called on every active plug-in that has them. When several plug-ins have a
`publisher`, each one publishes every run it wants: a forge's statuses and a team dashboard
can both get a run. A failing publisher doesn't stop the others, and its error is reported
like any other publishing error.

A publisher is told about stations as well as runs. Its `station(station, state, detail)` is
called when a station becomes `quarantined`, `suspect` or `drained`. A publisher without
`station` has `quarantined(station, detail)` called for quarantines only.

A few hooks take one answer, from the first plug-in in name order that gives one. These are
the ones where two answers can't be combined:

| Hook | Why one answer |
| --- | --- |
| `audit_sink` | The audit log is one chain, and an action that must be audited is refused if its event can't be written |
| `secrets_broker` | A job's secrets come from one place |
| `queue_rank` | The queue has one order |
| `identify` | A request has one sender |
| `decide_pr` | A pull request is trusted or not |
| `stored_credential` | A request to a coordinator carries one credential |
| `mirror_status` | `config.yaml` has one `store.mirror` |
| `worker_sandbox`, `worker_jobs` | A worker runs each job once, in one sandbox |

### Turning plug-ins off

`HILLAB_PLUGINS` limits which plug-ins load. Set it to a comma-separated list of names, or to
`none` for no plug-ins at all:

```sh
HILLAB_PLUGINS=none hillab daemon            # the core only
HILLAB_PLUGINS=audit,auth hillab daemon      # these two, and no others
```

`HILLAB_PLUGINS` applies only to plug-ins. Drivers, runners, providers, build systems and the
other groups always load.

## Seeing what is installed

`hillab extensions` lists every driver, runner, provider, build system, plug-in, kind and
backend installed here. For each it shows its API version and where it comes from: a package
and its version, or a module path. Drivers also show their maturity, and plug-ins show whether
the home's `config.yaml` makes them active or off.

```sh
hillab extensions
```

```text
driver        power.relay  api 1  experimental  my-bench-drivers 0.3.0
runner        robot        api 1                my-runners 1.2.0
plugin        pager        api 1  active        my-plugins 0.1.0
forge kind    github       api 1                hillab 0.17.0
provider      mysim        api 1                my-sim 0.2.0
build system  cmake        api 1                my-build-systems 0.1.0
```

Anything that didn't load is listed after, with the reason, as is any plug-in that
`HILLAB_PLUGINS` left out. A plug-in's public methods that aren't hooks are listed too. Add
`--json` for the same in a versioned envelope, which also says whether each plug-in has
`Settings` and whether `config.yaml` has an entry for it. Add `--home` to check another home's
`config.yaml`.

`hillab lab drivers` lists only the drivers.

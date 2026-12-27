---
description: Write a plug-in that adds to the coordinator, such as a login method, an audit log backend or a place to publish results.
---

# Writing plug-ins

A plug-in adds to what the coordinator does: login, secrets, the audit log, the mirror,
publishing to forges and chat rooms, workers. HIL Lab's own optional parts are plug-ins too
(`hil extensions`, where `hil` is an alias for `hillab`, lists them: `audit`, `auth`, `publish`,
`workers` and the others), and they are found the same way as other packages' plug-ins.

For the other kinds of extension, see [extending HIL Lab](extending.md).

A complete, packaged example is
[`examples/plugin-run-log`](https://github.com/hillab-dev/hillab/tree/main/examples/plugin-run-log),
which adds a line to a file after every run.

## Before you write one

Several of HIL Lab's own plug-ins take a [backend](#backends) by name in `config.yaml`. To send
results to another forge or chat service, or to keep secrets, the audit log or the mirror
somewhere else, or to run untrusted tests in another sandbox, write a backend: one class, with
no plug-in around it. Write a plug-in when you want to act at a point in the coordinator's work
that has no backend: after a run, when the daemon starts, on a new API route or CLI command, or
in the order of the queue.

## An example: a log of runs

A plug-in is an object with a `name` and a `configured(config)` method. Its hooks are optional:
HIL Lab calls a hook only on the plug-ins that have a method of that name. This one appends a
line to a file after every run:

```python
from pathlib import Path


class RunLog:
    name = "runlog"

    def configured(self, config) -> bool:
        return "runlog" in config.plugins

    def after_run(self, config, root, run) -> None:
        with Path("/var/log/hillab-runs.log").open("a") as f:
            f.write(f"{run.run_id} {run.project} {run.outcome}\n")


plugin = RunLog()
```

Register the object in your package's `pyproject.toml`:

```toml
[project.entry-points."hillab.plugins"]
runlog = "my_lab_plugins:plugin"
```

Then turn it on in the coordinator's `config.yaml`, with an empty entry since it has no
settings:

```yaml
plugins:
  runlog: {}
```

The rest of this page explains each part.

## The plug-in object

The entry point names an object, usually an instance of your class. HIL Lab reads these from
it:

| Attribute | What it says |
| --- | --- |
| `name` | The plug-in's name: its entry point's name, and its key under `plugins:` in `config.yaml` |
| `configured(config)` | Whether the plug-in is active for this `config.yaml` (see [`configured()`](#configured)) |
| `Settings` | Optional. A pydantic model of its entry under `plugins:` (see [Settings](#settings)) |
| `api` | Optional. The plug-in API version it was written for, 1 if it doesn't say (see [the API version](extending.md#the-api-version)) |
| hooks | Optional methods with names HIL Lab knows, which it calls at set points (see [Hooks](#hooks)) |

An object without `name` and `configured()`, or one that asks for an API version this HIL Lab
doesn't support, isn't loaded. The log and `hil extensions` say why.

### `configured()`

A plug-in is active when it is installed and `configured(config)` returns true. `config` is the
parsed `config.yaml`. HIL Lab's own plug-ins return true when their section is present, so
`publish` is active when a repo has a `forge:` or there are `notify:` rooms.

A plug-in from another package gets an entry under `plugins:` in `config.yaml`, named after the
plug-in ([settings](#settings)). Return true when that entry is there. If `configured()` raises,
the plug-in is treated as off and the error is logged.

## Hooks

Most hooks are called only on active plug-ins. A few, such as `commands` (which adds CLI
commands) and `metadata` (which adds database tables), are called on every installed plug-in,
so the commands and the database don't change with the configuration.

These are the hooks a plug-in is most likely to want. The function that calls each hook is in
`hillab.plugins`, and its docstring says when.

| Hook | Called |
| --- | --- |
| `config_errors(config) -> list[str]` | When `config.yaml` loads, on every installed plug-in. Each string is one error |
| `after_run(config, root, run)` | When a run is finished and recorded |
| `commands(app)` | At CLI start, to add Typer commands. Commands exist whether or not the plug-in is configured |
| `routers(daemon, need, tcp=...) -> list` | At daemon start, for FastAPI routers. `need(scope)` is the API's permission check |
| `start(daemon)`, `ready(daemon)`, `stop(daemon)` | As the daemon starts, once its start has cleaned up after a stopped daemon, and as it stops |
| `status(daemon) -> dict` | For `/status`. The dict is merged into the answer |
| `publisher(home, config, http)` | When runs are published. Returns where they go: an object with `wants(run)`, `started()` and `finished()` (the `Publisher` Protocol), or `None` |

### Checking a hook's signature

Each hook's signature is a Protocol in `hillab.extensions`. Name the ones you implement as base
classes, and pyright checks your methods against them:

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

A public method whose name isn't a hook is logged as a warning when the plug-in loads, and
`hil extensions` names it. That catches a misspelled hook, which would otherwise never be
called. Give helper methods a leading underscore.

### Hooks every plug-in answers

Most hooks are called on every active plug-in that has them. When several plug-ins have a
`publisher`, each one publishes every run it wants: a forge's statuses and a team dashboard can
both get a run.

A publisher is told about stations as well as runs. Its `station(station, state, detail)` is
called when a station becomes `quarantined`, `suspect` or `drained`. A publisher without
`station` has `quarantined(station, detail)` called for quarantines only.

It's told about [shared equipment](concepts.md#shared-equipment) too:
`equipment(piece, state, detail, stations)` is called when a hub, hub port or power plug changes
state, with the piece's lab-wide id (such as `bench-pi/hub:1-1.2`), its new state (`ready`,
`suspect`, `quarantined` or `drained`), why, and the stations behind it. A publisher without
`equipment` isn't told.

`comment_refusal(daemon, repo, login, author_id)` can refuse a `/hillab approve` comment by
returning the reason as text. One plug-in's refusal is enough, and a plug-in that raises an error
refuses too.

### Hooks with one answer

A few hooks take one answer, from the first plug-in in name order that gives one. These are the
ones where two answers can't be combined:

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

## Settings

A plug-in that takes settings declares them as a pydantic model named `Settings`. You write
them under `plugins:`, keyed by the plug-in's name:

```yaml
plugins:
  pager:
    url: https://pager.example.com/api
    token: env:PAGER_TOKEN
```

```python
import httpx
from pydantic import BaseModel, ConfigDict

from hillab.home import resolve_secret


class Pager:
    name = "pager"

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        url: str
        token: str | None = None
        outcomes: list[str] = ["failed", "incomplete"]

    def configured(self, config) -> bool:
        return "pager" in config.plugins

    def after_run(self, config, root, run) -> None:
        settings = config.plugin_settings("pager")
        if run.outcome not in settings.outcomes:
            return
        headers = {"Authorization": f"Bearer {resolve_secret(settings.token)}"}
        httpx.post(settings.url, json={"run": run.run_id}, headers=headers)


plugin = Pager()
```

`config.plugin_settings(name)` returns the entry as your `Settings`, with the defaults filled in.
It returns `None` when `config.yaml` has no entry for the plug-in.

When `config.yaml` loads, HIL Lab checks each entry against its plug-in's `Settings`. A wrong
type, a missing setting or a key the model doesn't have stops it loading, and the error names
the setting: `plugins.pager.url: Field required`. Extra keys are allowed only if the model sets
`extra="allow"`. Two other kinds of entry are errors:

- an entry for a plug-in that isn't installed. The error lists the plug-ins that are.
- settings for a plug-in that has no `Settings`. An empty entry such as `runlog: {}` is fine,
  and is how a plug-in without settings can be turned on.

An entry for a plug-in that `HILLAB_PLUGINS` leaves out, or that failed to load, isn't checked,
so the same `config.yaml` works with and without the plug-in.

HIL Lab doesn't read `env:NAME` for you, since it can't tell which settings are secrets. Pass a
secret setting through `hillab.home.resolve_secret()`, which reads `env:NAME` from the
environment and returns anything else as written.

HIL Lab's own plug-ins keep their own sections (`audit:`, `auth:`, `secrets:` and the others)
and have no entry under `plugins:`.

## Errors

HIL Lab catches an exception from these hooks, so one plug-in can't stop a run or the CLI:

- An exception from `after_run` is logged and doesn't change the run.
- A failing publisher doesn't stop the others. Its error is reported like any other publishing
  error.
- An exception from `commands` is logged, and the CLI starts without those commands.
- If `configured()` raises, the plug-in is off.

Other hooks are part of the coordinator's own work, so HIL Lab doesn't catch their errors for
you. An exception from `start` stops the daemon from starting, and a one-answer hook such as
`audit_sink` decides whether an action can happen at all. Catch what you can explain, and log it.

## Turning plug-ins off

`HILLAB_PLUGINS` limits which plug-ins load. Set it to a comma-separated list of names, or to
`none` for no plug-ins at all:

```sh
HILLAB_PLUGINS=none hil daemon               # the core only
HILLAB_PLUGINS=audit,auth hil daemon         # these two, and no others
```

`HILLAB_PLUGINS` applies only to plug-ins. Drivers, runners, providers, build systems and
backends always load.

## Packaging

Register each plug-in in the `hillab.plugins` entry-point group, under its name:

```toml
[project.entry-points."hillab.plugins"]
runlog = "my_lab_plugins:plugin"
```

Install the package into HIL Lab's own environment on the coordinator, and on any machine that
runs one of its commands, as [install](install.md#packages-your-tests-and-extensions-use)
describes. Then restart the daemon.

`hil extensions` lists it, says whether the home's `config.yaml` makes it active, and names
any public method that isn't a hook.

## Testing a plug-in

Most hooks are plain methods, so call them from your tests. Build a config with
`hillab.home.Config.model_validate({"plugins": {"pager": {...}}})`, which checks your entry
against your `Settings` as `config.yaml` would, then call `configured(config)` and
`config.plugin_settings("pager")`. For `after_run`, read a finished run's record with
`hillab.records.models.RunRecord.model_validate_json()` from its `run.json` under
`<home>/results/runs/<run-id>/`.

For a run through HIL Lab, add the plug-in's entry to a home's `config.yaml` and run a plan with
`hil run`. A run on your own machine calls `after_run` too. `hil extensions --home <home>`
shows whether that `config.yaml` makes the plug-in active.

## Backends

Six of the built-in parts choose a backend by name. Each is a group of entry points: the name in
the group is the name in `config.yaml`, and the class's own `kind`, `backend` or `name` attribute
must match it. HIL Lab's built-in backends are registered the same way.

If two packages register the same name, the first one loaded keeps it and the other is logged
and ignored. A backend that fails to import is logged and left out, and the others still load.
A `config.yaml` that names a backend that isn't installed doesn't load, and the error lists the
names that are.

A backend that needs settings of its own reads them from `options:` in its section, where
there is one.

Install a backend's package where its part runs: a sandbox on each worker that uses it, and the
others on the coordinator. `hil extensions` lists it as a kind or backend of its group, such
as `forge kind` or `mirror backend`.

Each Protocol below is in the module named, with a docstring per method.

### Forges

Group `hillab.forges`, chosen by `repos[].forge.kind`. Built in: `github`, `gitlab`, `gitea`,
`forgejo`. Protocol: `ForgeClient` in `hillab.integrations.forge`.

```python
class Bitbucket:
    kind = "bitbucket"

    def __init__(self, api, project, token, http=None): ...

    @classmethod
    def default_api(cls, host):
        return f"https://api.{host}/2.0"

    @classmethod
    def claims_host(cls, host):
        return host == "bitbucket.org"

    def set_status(self, sha, context, state, description, url): ...
    def pull_request_for(self, sha): ...
    def upsert_comment(self, pr, marker, body): ...
    def comments(self, pr): ...
    def pull(self, number): ...
    def can_write(self, user, user_id=None): ...
```

`claims_host` lets a repo leave out `forge.kind`: the first forge that claims the repo URL's
host is used. `state` is one of `pending`, `success`, `failure` and `error`; map it to the forge's
own words. Subclassing `hillab.integrations.forge.Forge` gives you comment paging and
`upsert_comment`.

```toml
[project.entry-points."hillab.forges"]
bitbucket = "my_lab_plugins.bitbucket:Bitbucket"
```

### Chat notifiers

Group `hillab.notifiers`, chosen by `notify[].kind`. Built in: `slack`, `matrix`, `zulip`,
`ntfy`. Protocol: `Notifier` in `hillab.integrations.chat`.

```python
class Teams:
    kind = "teams"

    def send(self, target, url, text, http, event): ...
```

`target` is the room's `notify:` entry, with its `options`. `url` is its URL with `env:NAME`
already read. `text` is Markdown with `**bold**`, `` `code` `` and `[text](url)` links.
`event` is the event the message is for, one of those in
[chat rooms](operating.md#chat-rooms). An exception is logged as that room's error, and the
message still goes to the other rooms.

### Sandboxes

Group `hillab.sandboxes`, chosen by `sandbox.backend` in the worker's `config.yaml`. Built in:
`oci`, a rootless container through Podman or Docker. Protocol: `Backend` in
`hillab.service.workers.sandbox`.

The class is made as `cls(engine, cfg, home)`, where `engine` is the value of
`hil worker --sandbox` and `cfg` is the `sandbox:` section. It has `check()`, `prepare()`,
`command()`, `adopt()`, `register()` and `describe()`. `command()` returns the host command that
runs a job's command inside the sandbox. That command must keep what the `oci` sandbox
promises: no network except the egress proxy, no capabilities, a read-only root, and the limits
in `cfg`.

### Secret stores

Group `hillab.secret_stores`, chosen by `secret_store.backend`. Built in: `files`, under
`<home>/secrets/`. Protocol: `SecretStore` in `hillab.service.secrets.store`.

```yaml
secret_store:
  backend: vault
  options: { address: https://vault.lan:8200 }
```

It is made by `cls.from_config(home, cfg)`, and keeps what `hil secret set` stores:
`projects()`, `names()`, `binding()`, `all()`, `exists()`, `value()`, `set()` and `remove()`.
Secrets written in `config.yaml` don't go through it. Binding checks, delivery, redaction and
the audit events stay the same whatever the store.

### Audit sinks

Group `hillab.audit_sinks`, chosen by `audit.backend`. Built in: `files`. Protocol:
`AuditBackend` in `hillab.service.audit.sink`.

It is made by `cls.from_config(home, cfg)` and has `write(event, required)`. When `required` is
true and the event can't be kept, raise `hillab.audit.AuditUnavailable`: the action it records is
refused. `hil audit`, `hil audit verify` and the mirror read the month files that the
`files` sink writes, so they don't see events sent elsewhere.

### Mirrors

Group `hillab.mirrors`, chosen by `store.mirror.backend`. Built in: `s3`. Protocol: `Bucket` in
`hillab.service.store.bucket`.

It is made by `cls.from_config(cfg, url)` and has `key()`, `put()`, `get()`, `get_to()`,
`head()`, `list()` and `describe()`, plus `max_put`, the largest object one `put()` takes. Raise
`BucketError` with `status=404` for a key that isn't there, and with `status=0` or a 5xx when the
service can't be reached, so the mirror tries again at its next interval. `hil store pull`
uses the same class.

## Identity providers

Identity providers aren't a group. `github` and `oidc` are the only kinds, because each decides
whose word to trust for a login name, an email or a group. Most identity services speak OpenID
Connect, so use `kind: oidc` for them.

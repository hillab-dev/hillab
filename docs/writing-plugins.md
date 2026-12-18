# Writing plug-ins

A plug-in adds to what the coordinator does: login, secrets, the audit log, the mirror,
publishing to forges and chat rooms, workers. HIL Lab's own optional parts are plug-ins too, and
they register the same way as yours. Each of them can also take a backend of yours: another
forge, chat service, sandbox, secret store, audit sink or mirror target, chosen by name in
`config.yaml`.

For drivers, see [writing drivers](writing-drivers.md).

## A plug-in

A plug-in is an object with a `name` and a `configured(config)` method. Everything else is
optional: HIL Lab calls a hook only on the plug-ins that have a method of that name.

```python
from pathlib import Path


class RunLog:
    name = "runlog"

    def configured(self, config) -> bool:
        return True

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

Install the package into HIL Lab's environment on the coordinator, then restart the daemon.

### `configured()`

A plug-in is active when it is installed and `configured(config)` returns true. `config` is the
parsed `config.yaml`. HIL Lab's own plug-ins return true when their section is present, so
`publish` is active when a repo has a `forge:` or there are `notify:` rooms.

`config.yaml` refuses keys it doesn't know, so a plug-in from another package can't add a section
to it. Read your settings from the environment or a file of your own, and return false from
`configured()` when they're missing. If `configured()` raises, the plug-in is treated as off and
the error is logged.

The `HILLAB_PLUGINS` environment variable limits which plug-ins load: `none`, or a
comma-separated list of names.

### Hooks

These are the hooks a plug-in is most likely to want. The rest are in `hillab.plugins`, each with
the function that calls it.

| Hook | Called |
| --- | --- |
| `config_errors(config) -> list[str]` | When `config.yaml` loads, on every installed plug-in. Each string is one error |
| `after_run(config, root, run)` | When a run is finished and recorded. An exception is logged and doesn't change the run |
| `commands(app)` | At CLI start, to add Typer commands. Commands exist whether or not the plug-in is configured |
| `routers(daemon, need, tcp=...) -> list` | At daemon start, for FastAPI routers. `need(scope)` is the API's permission check |
| `start(daemon)`, `ready(daemon)`, `stop(daemon)` | As the daemon starts, once its start has cleaned up after a stopped daemon, and as it stops |
| `status(daemon) -> dict` | For `/status`. The dict is merged into the answer |

A hook that returns a single object, such as `audit_sink` or `queue_rank`, takes the answer of the
first active plug-in in name order.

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
`hillab worker --sandbox` and `cfg` is the `sandbox:` section. It has `check()`, `prepare()`,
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

It is made by `cls.from_config(home, cfg)`, and keeps what `hillab secret set` stores:
`projects()`, `names()`, `binding()`, `all()`, `exists()`, `value()`, `set()` and `remove()`.
Secrets written in `config.yaml` don't go through it. Binding checks, delivery, redaction and
the audit events stay the same whatever the store.

### Audit sinks

Group `hillab.audit_sinks`, chosen by `audit.backend`. Built in: `files`. Protocol:
`AuditBackend` in `hillab.service.audit.sink`.

It is made by `cls.from_config(home, cfg)` and has `write(event, required)`. When `required` is
true and the event can't be kept, raise `hillab.audit.AuditUnavailable`: the action it records is
refused. `hillab audit`, `hillab audit verify` and the mirror read the month files that the
`files` sink writes, so they don't see events sent elsewhere.

### Mirrors

Group `hillab.mirrors`, chosen by `store.mirror.backend`. Built in: `s3`. Protocol: `Bucket` in
`hillab.service.store.bucket`.

It is made by `cls.from_config(cfg, url)` and has `key()`, `put()`, `get()`, `get_to()`,
`head()`, `list()` and `describe()`, plus `max_put`, the largest object one `put()` takes. Raise
`BucketError` with `status=404` for a key that isn't there, and with `status=0` or a 5xx when the
service can't be reached, so the mirror tries again at its next interval. `hillab store pull`
uses the same class.

## Login providers

Login providers aren't a group. `github` and `oidc` are the only kinds, because each decides
whose word to trust for a login name, an email or a group. Most identity services speak OpenID
Connect, so use `kind: oidc` for them.

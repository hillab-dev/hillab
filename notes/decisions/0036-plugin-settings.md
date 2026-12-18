# 0036 · Plug-in settings in `config.yaml` (`plugins:`)

Status: proposed (Dec 18 2026), for the maintainer's review. Closes the config-section gap
found while working on the [extensibility audit](../audits/2026-12-18-extensibility.md): a
plug-in from another package (decision 0020) had nowhere to take settings.

## 1. The problem

`Config` is strict pydantic (`extra="forbid"`) and declares every section in core, including the
built-in plug-ins' (`audit:`, `auth:`, `secrets:`, `store:`, `scheduling:`). A plug-in from
another package had no section: a lab that wrote one got a config that didn't load. Its
`configured(config)` had nothing to look at, so it read the environment or a file of its own.

## 2. The shape

One section, `plugins:`, keyed by plug-in name, each entry a mapping:

```yaml
plugins:
  pager: { url: https://pager.example.com/api, token: env:PAGER_TOKEN }
```

Rejected: letting unknown top-level keys through for plug-ins to claim. It gives up the check
that catches a misspelled core section, and a plug-in name could later collide with a new core
section. The built-in plug-ins keep their top-level sections: moving them would change every
existing `config.yaml` for no gain.

`pager:` with nothing after it is read as `{}`, so a plug-in without settings can be turned on
with a bare entry.

## 3. Validation

Each entry goes through `hillab.plan.extension_settings.check` (decision 0030), against the
plug-in's optional `Settings` model, the same rules as a plan's `with:`: no `Settings` and a
non-empty entry is an error, an unknown key is an error unless the model sets `extra="allow"`,
otherwise pydantic's errors. `plugins.check_settings` runs in `Config`'s after-validator, beside
`config_errors`, so the errors surface where other config errors do, each as
`plugins.<name>.<key>: why`.

An entry whose plug-in isn't installed is an error that lists the installed ones
(`plugins.pagr: no plug-in of that name is installed (installed: ...)`), with two exceptions,
both kept unchecked:

* `HILLAB_PLUGINS` leaves the name out. The same file must load in both modes (CI runs the core
  suite with `none`).
* The plug-in is registered but failed to load. A broken plug-in must not stop core; the
  failure is already logged and shown by `hillab extensions`.

## 4. Reading them

`Config.plugin_settings(name)` returns the checked model, defaults filled in, or None when there
is no entry (or the plug-in has no `Settings`). The models live in a private attribute set by
the validator, so `model_dump` and the JSON schema see only the raw `plugins:` mapping, an
object of objects. Rejected: passing the model to each hook. It would change every hook's
signature, and most hooks already take `config`.

`configured()` checks `"pager" in config.plugins`.

`Settings` joins `NOT_HOOKS`, so a plug-in's nested model isn't reported as an unknown hook.

## 5. Secrets

`env:NAME` isn't resolved for the plug-in: core can't tell which settings are secrets without a
marker type, and one isn't worth adding for one helper call. The docs tell a plug-in to pass a
secret setting through `hillab.home.resolve_secret()`.

## 6. `hillab extensions`

The JSON gains `settings` (has a `Settings` model) and `entry` (the config has an entry; None
when the config didn't load) per plug-in. The text table is unchanged: a fifth column for two
booleans would be clutter.

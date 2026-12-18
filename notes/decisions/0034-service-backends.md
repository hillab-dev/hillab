# 0034 · Backends inside the service plug-ins

Status: proposed (Dec 18 2026), for the maintainer's review. Items 5, 6 and 7 of the
[extensibility audit](../audits/2026-12-18-extensibility.md)'s refactoring candidates, on the
plug-in mechanism of [decision 0020](0020-core-and-plugins.md) and the loading pattern of
decision 0025, section 6 (runners).

## 1. What the code looked like

Each plug-in had exactly one way to do its job, chosen by `Literal` kinds and `if kind ==`
branches:

* `forge.py`'s `forge_for` picked GitHub, GitLab or Gitea by `if kind ==`, and inferred the kind
  from the host in the same function. `chat.py` dispatched on `target.kind` in `send` and
  `payload`. `ForgeConfig.kind` and `NotifyConfig.kind` were `Literal`s.
* The sandbox had a `Backend` Protocol but a fixed `BACKENDS` dict (podman and docker, both OCI).
* Secrets were stored only as files (`SecretFiles`, built in three places), audit events only
  as files (`FileSink`), and the mirror only on S3 (`S3`, built in the mirror, `store pull` and
  its CLI). None had a Protocol.
* `oidc.py` branched on `github` against `oidc` in `validate_config` (ten checks), in
  `allowed()` (logins and groups) and in `roles.py`.

## 2. Registries from entry-point groups

`hillab.util.registry.Registry` loads one entry-point group, once, as `runners/registry.py`
does: a broken entry is logged and skipped, a name that doesn't match the object's own
attribute is skipped, and the first package to register a name keeps it, with a warning.
`declared(group)` lists the names without importing anything.

| Group | Selected by | Built in | Protocol |
| --- | --- | --- | --- |
| `hillab.forges` | `repos[].forge.kind` | github, gitlab, gitea, forgejo | `integrations.forge.ForgeClient` |
| `hillab.notifiers` | `notify[].kind` | slack, matrix, zulip, ntfy | `integrations.chat.Notifier` |
| `hillab.sandboxes` | `sandbox.backend` | oci | `service.workers.sandbox.Backend` |
| `hillab.secret_stores` | `secret_store.backend` | files | `service.secrets.store.SecretStore` |
| `hillab.audit_sinks` | `audit.backend` | files | `service.audit.sink.AuditBackend` |
| `hillab.mirrors` | `store.mirror.backend` | s3 | `service.store.bucket.Bucket` |

The built-ins register in HIL Lab's own `pyproject.toml`, so they go through the same path as a
third party's.

**`kind` or `backend`.** `kind` names a service HIL Lab talks to on a person's behalf (a forge,
a chat room, a login provider), and a config can list several. `backend` names where a plug-in
keeps or does its one thing, and there is one per section. Existing keys kept their names.

**Validation stays in the config.** The `kind` and `backend` fields are strings with a validator
that checks `registry.declared(group)`, so `config.yaml`'s own validation still catches a typo,
with `HILLAB_PLUGINS=none` too, and the error lists the known names. Core reads only entry-point
names, never a plug-in's module, so the import contract holds.

**Settings.** Each backend section has `options: {}` for a plug-in backend's own settings (the
config's `extra="forbid"` stays). Forges take none: `api`, `project` and `token` cover them.
`store.mirror`'s `access_key` and `secret_key` became optional and are required for `s3` only;
its URL pattern accepts any scheme, and `s3` checks for `s3://`.

**Classes, not instances.** A registry holds classes; each seam makes its instance the way it
did before (`cls(api, project, token, http)` for a forge, `cls(engine, cfg, home)` for a
sandbox, `cls.from_config(...)` for the store, sink and bucket). Forge host inference moved
onto the classes (`claims_host`, `default_api`), so a plug-in forge can claim `bitbucket.org`.

## 3. Identity providers stay closed

`GitHubProvider` and `OIDCProvider` each own their config checks (`config_errors`) and what
they can vouch for (`stable_logins`, `wanted_groups`, `pins_groups`), in a `KINDS` table.
`validate_config`, `allowed()` and `roles.py` look them up instead of branching.

No entry point. A provider kind decides whose word is trusted for a login name, an email and a
group, which is exactly what the allow-list's safety rests on; a new kind needs that reviewed
here. GitLab, Google and Keycloak already work as `oidc`. `ProviderConfig.kind` stays a
`Literal`.

## 4. What it doesn't change

* No new backend: no Vault, no OTLP, no GCS. Only the seams, with today's implementation behind
  each.
* Every existing `config.yaml` means the same. `/status`, `/store` and the record are unchanged.
* `hillab audit`, `hillab audit verify`, the audit tables and the mirror read the audit log's
  month files, so they see only what the `files` sink wrote. A different sink owns its own
  storage and its own checks.
* The mirror still caps a file at 5 GiB (`mirror.MAX_PUT`), or the backend's `max_put` if lower.
* `S3Mirror` is now `Mirror`, with the old name kept as an alias; `S3Error` subclasses
  `BucketError`.
* `publish.py` and `trust.py` still type the forge as `Forge`; `forge_for` returns whatever the
  registry made. Left alone to avoid clashing with the publisher work on another branch.

---
description: Give tests signing keys, cloud tokens and other secrets, only in the trusted runs you bind them to.
---

# Secrets for trusted runs

Some tests need a secret, such as a signing key, a cloud token or a device's provisioning
credential. HIL Lab can hand a named secret to the jobs that ask for it, but only in runs the
secret is bound to.

Secrets only ever go to trusted runs. HIL Lab never gives one to:

- an untrusted run, such as a pull request from a fork;
- an approved run (approval lets fork code run, but it doesn't make that code yours);
- a run from a local directory;
- anything running in a sandbox.

## Ask for a secret in the plan

A build or test lists the secrets it needs by name. A job that doesn't name a secret never gets
it, and because the request is in the plan, it shows up in review diffs.

```yaml
builds:
  - id: app
    command: ./build-and-sign.sh
    secrets: [SIGNING_KEY]
tests:
  - id: cloud
    runner: command
    args: [python, cloud_test.py]
    secrets: [CLOUD_TOKEN]
    variants:
      host: { provider: native_sim, target: native_sim }
```

## Define the secret on the coordinator

Each secret has a binding that says which projects, refs, events, kinds of job and workers it
is for. You can define secrets in `config.yaml` or in the secret store.

### In config.yaml

The value comes from the daemon's environment or from a file with mode 0600. A literal value in
the config is an error.

```yaml
secrets:
  - name: SIGNING_KEY
    value: env:HL_SIGNING_KEY           # or file: /etc/hillab/signing.pem (mode 0600)
    projects: [firmware]                # required
    refs: [refs/heads/main, refs/tags/v*]  # required: full refs, globs after the prefix
    events: [push, tag, schedule]       # the default; pr, manual and submit only if listed
    jobs: builds                        # tests (default), builds or both
    workers: []                         # empty: any worker that takes secrets
    as: env                             # env (a variable) or file
```

### In the secret store

The store lets you manage secrets without editing the config. The value comes from stdin or a
file, never from the command line. The commands are `hil secret`, where `hil` is an alias for
`hillab`:

```sh
hil secret set firmware CLOUD_TOKEN --ref refs/heads/main < token.txt
hil secret set firmware CERT --ref 'refs/tags/v*' --event tag --as file --from-file cert.pem
hil secret list
hil secret rm firmware CLOUD_TOKEN
```

The store lives in `<home>/secrets/<project>/`. The value is in `NAME.value` (mode 0600) and the
binding in `NAME.yaml`, in directories with mode 0700. The daemon reads the store for each
attempt, so a new value applies from the next attempt, retries included.

Over the API, `GET /secrets` lists names and bindings, and `PUT` and `DELETE
/secrets/{project}/{name}` change the store. No route ever returns a value. Secrets defined in
`config.yaml` are read-only over the API and return 409.

These files are the store's default backend, `files`. Another package can add one, such as a
vault service, and `secret_store` in `config.yaml` picks it:

```yaml
secret_store:
  backend: files      # the default, or another installed backend's name
  options: {}         # the backend's own settings
```

Bindings are checked, values delivered and redacted, and deliveries audited the same way
whatever the backend. [Writing plug-ins](writing-plugins.md#secret-stores) describes what a
backend must do.

## How the binding is checked

A job gets a secret only if every one of these holds:

- The run is `trusted`, is of a configured repo, and its plan comes from the coordinator's own
  checkout. A run that a local client starts with `plan_root` counts as a local directory's
  run, whatever `repo` it names.
- The run's project is in `projects`.
- The run's event is in `events`.
- The job is a test or a build, as `jobs` says.
- The run's ref matches `refs`.
- The attempt's worker is in `workers`, if `workers` isn't empty.

HIL Lab checks the binding when the run is prepared and again for each attempt.

### Matching refs

Each entry in `refs` is a full ref, `refs/heads/...` or `refs/tags/...`, and may use globs after
the prefix. A short ref such as `main` is a config error, and `hil secret set` refuses it,
because it would match a tag named `main` as well as the branch.

A run's short ref is a branch, or a tag for `tag` runs. For `pr` runs it's the PR's base branch,
and only a PR whose head is on a branch of the repo qualifies. A fork's PR never does.

For every other event (`push`, `tag`, `schedule`, `manual`, `submit`), the ref counts only if
the coordinator's own mirror has the commit on that ref. A client of `POST /runs` can name any
event and ref, so the mirror is what vouches for them.

## When a secret is refused

A job that can't get a secret it asked for doesn't run without it. It's `broken`, with one of
these diagnoses:

| Code | Means |
| --- | --- |
| `secret_unknown` | No secret of that name for the run's project |
| `secret_not_bound` | The binding doesn't allow this run; the message names the condition that failed |
| `secret_missing` | The secret's variable is unset or its file is gone |
| `secrets_refused` | The worker refused the values (it sandboxes the job, or runs `--no-secrets`) |
| `audit_unavailable` | The delivery couldn't be written to the audit log, so nothing was handed over |
| `secrets_not_configured` | The `secrets` plug-in isn't loaded, for example because `HILLAB_PLUGINS` leaves it out |

## How secrets are delivered

For each attempt, the coordinator checks the binding again, reads the value, writes a
`secret.delivered` event to the audit log, and only then hands the value over. How it arrives
depends on where the job runs.

<figure class="diagram">
--8<-- "docs/diagrams/secret-delivery.html"
<figcaption>The coordinator writes the audit event first. If it can't, the job doesn't get the secret.</figcaption>
</figure>

### On the coordinator

With `execution.local`, `as: env` values go into the attempt's environment. `as: file` values
are written as files with mode 0400 in a fresh directory with mode 0700, outside the attempt's
directories. `HILLAB_SECRETS_DIR` names that directory. It is wiped when the attempt ends.

### On a worker

Only a worker that registered as taking secrets, and that the secret's `workers` list allows,
gets them. A worker doesn't take secrets if it runs `--untrusted-only`, sandboxes trusted runs,
or was started with `--no-secrets`.

A `ptest` or `oeqa` test runs where its build ran. If that worker doesn't take the test's
secrets, the test waits for it (with `execution.local: false`) or fails with
`secret_not_bound`.

The values travel in the job's own `secrets` field over the authenticated connection, never in
its environment or spec. The worker checks again. It refuses (409) a job that is untrusted or
that it would sandbox. Otherwise it takes the values out of the job before storing it, so they
never reach `attempt-spec.json`, the worker's job list or a traceback.

### In a container

When a build runs in its runtime container, secret variables are passed by name (`-e NAME`),
never as a value on a command line. Secret files are mounted read-only at
`/run/hillab/secrets`.

### For every attempt

Processes of an attempt that has secrets get a core-dump limit of 0. The attempt's record lists
the names of the secrets it got (`environment.secrets`), never the values.

## Redaction

HIL Lab replaces secret values with `***NAME***` in an attempt's attachments and record. It
looks for:

- the value itself;
- its base64 and URL-safe base64 forms, at any alignment;
- its percent-encoded and JSON-escaped forms;
- each line of 8 bytes or more of a multi-line value.

Redaction happens on the worker before files are sent, and on the coordinator before they're
written. HIL Lab's own tokens and sessions (`hlt_...`, `hlsess_...`) are replaced too. So are
the run's live events, and a Yocto build's `last-build.log`, which is kept in its work dir for
the next build there.

An attempt's files are served (`GET /jobs/{id}/attachments`) only once its `record.json`
exists, and that file is written after the redaction pass. Until then, the test process writes
its own record outside the attempt's directory.

While an attempt with secrets runs, a marker beside it (`.secrets-<n>` in the job's directory)
records the project and the secret names. If the daemon dies mid-attempt, on its next start it
redacts that attempt's files with the secrets' current values before it serves anything or
reruns the run. If a value can't be read, it removes the files instead. It also removes the
secret file directories (`hl-secrets-<pid>-*`) of processes that are gone.

Artifacts are scanned but never changed, because rewriting a binary breaks it. A match adds a
`secret_in_artifact` note to the record and a `secret.redacted` audit event.

Redaction catches accidents. Test code that has a secret can still transform it or send it over
the network, so decide carefully which jobs get which secrets, and review the plans that ask for
them.

## The audit log

`secret.set`, `secret.removed` and `secret.delivered` are required events. If one can't be
written, the change isn't made or the value isn't handed over.

A `PUT` or `DELETE` refused for the project (403) is recorded as `secret.set` or
`secret.removed` with `outcome: refused`, on a best-effort basis. `secret.refused` and
`secret.redacted` are best effort too. A worker reports what its redaction pass found in the
job's result, and the coordinator records it with `where: worker`.

No audit event holds a secret's value or a hash of one.

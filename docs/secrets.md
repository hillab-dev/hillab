# Secrets for trusted runs

Some tests need a secret: a signing key, a cloud token, a device's provisioning credential.
Jigworks hands a named secret to the attempts that ask for it, when the run is one the secret
is bound to. The design is decision [0016](decisions/0016-identity-secrets-audit.md), section 5.

## The rules

- **Only trusted runs.** Never an untrusted run (a fork's PR), never an approved one (approval
  lets fork code run; it doesn't make it ours), never a run from a local directory, and nothing
  secret ever reaches a sandbox.
- **The plan asks, by name.** A build or test lists the secrets it needs. A job that doesn't
  name a secret never gets it, and the request shows in review diffs.
- **The binding decides.** Each secret says which projects, refs, events, kinds of job and
  workers it's for.
- **A refused secret fails the job.** It's `broken`, never run without it, with one of these
  diagnoses:

| Code | Means |
| --- | --- |
| `secret_unknown` | No secret of that name for the run's project |
| `secret_not_bound` | The binding doesn't allow this run; the message names the condition that failed |
| `secret_missing` | The secret's variable is unset or its file is gone |
| `secrets_refused` | The worker refused the values (it sandboxes the job, or runs `--no-secrets`) |
| `audit_unavailable` | The delivery couldn't be written to the audit log, so nothing was handed over |

## Asking for a secret in a plan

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

## Defining a secret

In `config.yaml`, with the value read from the daemon's environment or from a file of mode 0600.
A literal value is a config error.

```yaml
secrets:
  - name: SIGNING_KEY
    value: env:JW_SIGNING_KEY           # or file: /etc/jigworks/signing.pem (mode 0600)
    projects: [firmware]                # required
    refs: [refs/heads/main, refs/tags/v*]  # required: full refs, globs after the prefix
    events: [push, tag, schedule]       # the default; pr, manual and submit only if listed
    jobs: builds                        # tests (default), builds or both
    workers: []                         # empty: any worker that takes secrets
    as: env                             # env (a variable) or file
```

Or in the store, without touching the config. The value comes from stdin or a file, never the
command line:

```sh
jigworks secret set firmware CLOUD_TOKEN --ref refs/heads/main < token.txt
jigworks secret set firmware CERT --ref 'refs/tags/v*' --event tag --as file --from-file cert.pem
jigworks secret list
jigworks secret rm firmware CLOUD_TOKEN
```

The store is `<home>/secrets/<project>/`: the value in `NAME.value` (0600) and the binding in
`NAME.yaml`, in 0700 directories. The daemon reads it for each attempt, so a new value applies
to the next attempt, a retry included.

Over the API: `GET /secrets` lists names and bindings, `PUT` and `DELETE
/secrets/{project}/{name}` change the store. No route returns a value, and secrets from
`config.yaml` are read-only there (409).

## How the binding is checked

Every condition must hold:

- the run is `trusted` and of a configured repo, with its plan from the coordinator's own
  checkout (a run a local client starts with `plan_root` is a local directory's, whatever `repo`
  it names);
- its project is in `projects`;
- its event is in `events`;
- the job is a test or a build, as `jobs` says;
- its ref matches `refs`. Each of `refs` is a full ref, `refs/heads/...` or `refs/tags/...`
  (globs after the prefix): a short one (`main`) is a config error and `secret set` refuses it,
  since it would match a tag named `main` as well as the branch. A run's short ref is a branch
  (a tag for `tag` runs). For `pr` runs that's the PR's base branch, and only a PR whose head is
  on a branch of the repo qualifies (a fork's never does). For every other event (`push`, `tag`,
  `schedule`, `manual`, `submit`) the ref counts only if the coordinator's own mirror has the
  commit on it: a client of `POST /runs` can name the event and the ref, the mirror vouches for
  them;
- the attempt's worker is in `workers`, when that's not empty.

It's checked when the run is prepared and again for each attempt.

## Delivery

For each attempt the coordinator checks the binding again, reads the value, writes a
`secret.delivered` event to the audit log, then hands the value over:

- **Here** (`execution.local`): `as: env` values go into the attempt's environment; `as: file`
  values are 0400 files in a fresh 0700 directory outside the attempt's directories, named by
  `JIGWORKS_SECRETS_DIR`. The directory is wiped when the attempt ends.
- **On a worker**: only one that registered as taking secrets, and that the secret's `workers`
  allow. A `ptest` or `oeqa` test runs where its build ran: if that worker doesn't take its
  secrets, the test waits for it (with `execution.local: false`) or is `secret_not_bound`. A worker doesn't take secrets if it runs `--untrusted-only`, sandboxes trusted runs, or
  was started with `--no-secrets`. The values travel in the job's own `secrets` field over the
  authenticated connection, never in its environment or spec. The worker checks again: it
  refuses (409) a job that is untrusted or would be sandboxed, and otherwise takes the values
  out of the job before storing it, so they never reach `attempt-spec.json`, its job list or a
  traceback.
- **In a container** (a build's runtime): the variables by name (`-e NAME`), never a value on a
  command line, and the files read-only at `/run/jigworks/secrets`.

Processes of an attempt with secrets get a core-dump limit of 0. The attempt's record lists the
names it got (`environment.secrets`), never the values.

## Redaction

Each value, its base64 and URL-safe base64 (at any alignment), its percent-encoded and
JSON-escaped forms, and each line of 8 bytes or more of a multi-line value, are replaced with
`***NAME***` in the attempt's attachments and record: on the worker before they're sent, and on
the coordinator before they're written. Jigworks' own tokens and sessions (`jwt_...`,
`jwsess_...`) are replaced too. The run's live events are redacted as well. A Yocto build's
`last-build.log`, kept in its work dir for the next build there, is redacted too.

An attempt's files are served (`GET /jobs/{id}/attachments`) only once its `record.json` exists,
and that is written after the redaction pass; the test process writes its own record outside
the attempt's directory until then. While an attempt with secrets runs, a marker beside it
(`.secrets-<n>` in the job's directory: the project and the names) says so. If the daemon dies
mid-attempt, its next start redacts that attempt's files with the secrets' current values (or
removes them, if a value can't be read) before it serves anything or reruns the run, and removes
the secrets' file directories (`jw-secrets-<pid>-*`) of processes that are gone.

Artifacts are scanned but never changed (rewriting a binary breaks it): a match adds a
`secret_in_artifact` note to the record and a `secret.redacted` audit event.

Redaction catches accidents. Test code that has a secret can transform it or send it over the
network. What limits that is which jobs get which secrets, and review of the plans that ask.

## The audit log

`secret.set`, `secret.removed` and `secret.delivered` are required events: if one can't be
written, the change isn't made or the value isn't handed over. A `PUT` or `DELETE` refused for
the project (403) is recorded as `secret.set` or `secret.removed` with `outcome: refused`, best
effort. `secret.refused` and `secret.redacted` are best effort; a worker names what its
redaction pass found in the job's result, and the coordinator records it (`where: worker`). No
event holds a value or a hash of one.

---
description: Every key of config.yaml, which configures a coordinator, worker or agent, with its default and limits.
---

# Config format (`config.yaml`)

`config.yaml` configures one machine's HIL Lab: the coordinator's daemon, or a worker or agent
that builds and runs jobs. It lives in the home directory, `<home>/config.yaml` (the home is
`$HILLAB_HOME`, else `~/.local/share/hillab`; see
[the home directory](operating.md#the-home-directory)).

The daemon reads the file when it starts, so restart it after you change it. Every key is
optional. A key HIL Lab doesn't know, or a value out of range, is an error, so a typo can't go
unnoticed.
[`schemas/config.schema.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/config.schema.json)
is the JSON Schema of the file.

Durations are written like `30s`, `10m`, `1h30m` or a number of seconds. Keys that hold a
secret take `env:NAME`, which reads the value from the daemon's environment, so the file itself
holds no credentials. Some of them, noted below, refuse a literal value.

## An example

```yaml
schema_version: "1"
inventory: /srv/lab            # the lab inventory (file or directory; relative: to the home)
repos:
  - url: https://github.com/acme/fw.git
    poll_interval: 60s
    plan: hillab.yaml
    webhook_secret: env:FW_WEBHOOK_SECRET   # a verified push webhook polls now
    pull_requests: true                     # PR heads too; forks wait for approval
    forge: { token: env:GITHUB_TOKEN }      # statuses per gate and a PR comment
workers: { host: 2, emulated: 2, build: 1 } # concurrent jobs of each kind
health:
  canary_idle: 30m             # canary before a lease on a station idle this long (null: never)
  quarantine_threshold: 0.5    # station-fault rate above which a station is quarantined
  retry_budget: 2              # station-failure retries per job, on other stations
leases: { idle: 30m }          # a lease from another machine ends after this long unused
report: { auto: true, url: https://ci.example.com/report, history: 20 }
api: { listen: 127.0.0.1:8470 }
dashboard: { enabled: true }   # the live dashboard at /ui on the API listener
notify:
  - { kind: slack, url: env:SLACK_WEBHOOK }  # also matrix, zulip, ntfy
trust: { untrusted: wait }     # or build: fork PRs build and run host and QEMU tests first
build_cache_size: 20
artifacts: { keep_days: 30, max_gb: 20 }   # older or more than this is removed; 0: no limit
environments: { build: auto, keep_days: 90, min_free_gb: 20 }
builds: { cpus: 10, memory: 24g }   # limits for container builds on this machine
plugins:                       # plug-ins from other packages, each under its name
  pager: { url: https://pager.example.com/api, token: env:PAGER_TOKEN }
```

## Sections

| Key | What it sets | Explained in |
| --- | --- | --- |
| [`schema_version`](#schema_version) | The file's format version | this page |
| [`inventory`](#inventory) | Where the lab inventory is | [inventory format](inventory-format.md#where-hil-lab-finds-it) |
| [`max_runs`](#max_runs) | How many runs go at once | [labs and fair share](labs.md#fair-share) |
| [`repos`](#repos) | The repos the daemon polls, their forge, policy and fair-share weight | [running a lab](operating.md#make-a-repo-run-continuously) |
| [`workers`](#workers) | How many jobs of each kind run at once | this page |
| [`health`](#health) | Canaries, quarantine and retries | [inventory format](inventory-format.md#station-states) |
| [`leases`](#leases) | When an unused lease ends | [working from your laptop](remote-access.md#when-the-lease-ends) |
| [`adapters`](#adapters) | A git note per run | this page |
| [`report`](#report) | The static report | [running a lab](operating.md#the-report) |
| [`dashboard`](#dashboard) | The live dashboard | [the live dashboard](dashboard.md) |
| [`api`](#api) | The TCP listener | [running a lab](operating.md#the-api-tokens-and-tls) |
| [`notify`](#notify) | Chat rooms | [running a lab](operating.md#chat-rooms) |
| [`trust`](#trust) | What fork code may do before approval | [security](security.md) |
| [`execution`](#execution) | Whether the daemon runs jobs itself | [remote stations and workers](remote-agent.md#when-the-coordinator-runs-work-itself) |
| [`sandbox`](#sandbox) | A worker's sandbox for untrusted code | [remote stations and workers](remote-agent.md#the-sandbox) |
| [`build_cache_size`](#build_cache_size) | Build directories kept | [running a lab](operating.md#the-home-directory) |
| [`artifacts`](#artifacts) | How long build artifacts are kept | [storage and backups](storage.md#old-build-artifacts) |
| [`builds`](#builds) | This machine's limits and licenses for builds | [Yocto and embedded Linux](linux-boards.md), [running a lab](operating.md#accepting-build-licenses) |
| [`environments`](#environments) | Environments HIL Lab builds itself | [plan format](plan-format.md#environments) |
| [`limits`](#limits) | How much is sent to workers and stations | this page |
| [`agent`](#agent) | The options of `hil agent` and `hil worker` (`hil` is an alias for `hillab`) | [remote stations and workers](remote-agent.md) |
| [`labs`](#labs) | Who may use each lab, and its labels | [labs and fair share](labs.md) |
| [`auth`](#auth) | People's logins | [logging in and roles](identity.md) |
| [`secrets`](#secrets) | Secrets for trusted runs | [secrets for trusted runs](secrets.md) |
| [`secret_store`](#secret_store) | Where `hil secret set` keeps values | [secrets for trusted runs](secrets.md#in-the-secret-store) |
| [`audit`](#audit) | The audit log | [the audit log](audit-log.md) |
| [`scheduling`](#scheduling) | Fair share between projects | [labs and fair share](labs.md#fair-share) |
| [`store`](#store) | The PostgreSQL pool and the records' mirror | [storage and backups](storage.md) |
| [`imports`](#imports) | When an imported run closes by itself | [bring results from your CI](import-results.md#one-run-for-the-whole-matrix) |
| [`plugins`](#plugins) | Settings of plug-ins from other packages | [writing plug-ins](writing-plugins.md#settings) |

### `schema_version`

Always `"1"`, the default.

### `inventory`

The lab inventory: a file, or a directory of them. A relative path is relative to the home.
Without it (and without `--inventory`), HIL Lab looks for a `lab/` directory next to the plan.
A coordinator also serves the stations its agents register.

### `max_runs`

How many runs the daemon executes at once: at least 1, default `4`. `hil daemon --max-runs`
overrides it.

### `repos`

A list. Each entry is one repo, which is one project.

| Key | Default | |
| --- | --- | --- |
| `url` | required | The repo's git URL |
| `name` | the URL's last part, without `.git` | The project name that labs, tokens, roles and secrets use |
| `poll_interval` | `60s` | How often the daemon fetches it |
| `fetch_timeout` | `5m` | How long a clone or fetch may take. A first clone that's cut short starts again from nothing, so raise this for a big repo |
| `plan` | `hillab.yaml` | The plan's path in the repo |
| `webhook_secret` | none | The forge webhook's shared secret (`env:NAME`). A verified push makes the daemon poll now |
| `forge` | none | Where to post commit statuses and the PR comment; the keys are below |
| `pull_requests` | `false` | Also run pull and merge request heads. The plan needs an `events.pr` |
| `roles` | none | No longer gives anyone a role. The coordinator refuses to start while it names anyone; `hil access import` copies it to the access file ([roles in an older config.yaml](identity.md#moving-roles-out-of-config)) |
| `policy` | see below | Who may approve and override ([who may approve and override](identity.md#who-may-approve-and-override)) |
| `share` | `1` | The project's weight in fair share; more than 0 ([fair share](labs.md#fair-share)) |

`forge`:

| Key | Default | |
| --- | --- | --- |
| `kind` | from the host: `github.com`, `gitlab.*`, `codeberg.org` | `github`, `gitlab`, `gitea`, `forgejo`, or an installed plug-in's ([backends](writing-plugins.md#backends)) |
| `api` | `https://api.github.com`, `https://<host>/api/v4` or `/api/v1` | The forge's API |
| `project` | from the URL | `owner/repo` (GitLab: `group/project`) |
| `token` | none | The token, as `env:NAME` ([forge tokens](security.md#forge-tokens-and-chat-webhooks)) |
| `statuses` | `true` | Post a commit status per gate |
| `pr_comment` | `true` | Post or update a comment on the PR |
| `timeout` | `15s` | How long each request to the forge may take |

`policy`:

| Key | Default | |
| --- | --- | --- |
| `approve` | `[maintainer]` | Roles that may approve an untrusted commit: `maintainer`, `lab-admin` |
| `override` | `[maintainer]` | Roles that may override a run: `maintainer`, `lab-admin` |
| `self_approve` | `false` | Whether a PR's author may approve its commit |

Two repos with the same project name are an error; give one a `name:`.

### `workers`

How many jobs of each kind the daemon runs at once, per run: at least 1 each.

| Key | Default | |
| --- | --- | --- |
| `host` | `2` | Host jobs, such as `native_sim` and `command` tests |
| `emulated` | `2` | QEMU tests |
| `build` | `1` | Builds |

### `health`

| Key | Default | |
| --- | --- | --- |
| `canary_idle` | `30m` | A station idle longer than this runs its canary before its next lease. `null`: never |
| `ewma_alpha` | `0.3` | How much the latest job weighs in a station's fault rate: more than 0, at most 1 |
| `quarantine_threshold` | `0.5` | The fault rate above which a station is quarantined, from 0 to 1 |
| `quarantine_min_jobs` | `4` | Jobs a station must have run before its rate can quarantine it |
| `retry_budget` | `2` | Retries of a job after station failures, on other stations |
| `requalify_cycles` | `3` | Canary cycles `hil lab requalify` runs: at least 1 |
| `equipment_min_stations` | `2` | Stations behind one piece of [shared equipment](concepts.md#shared-equipment) that must have the same fault for the piece to be charged with it. `0`: never infer |
| `equipment_window` | `10m` | How close together those faults must be |
| `board_check` | `15s` | How long an idle board that should be on USB (no power driver, or its power switched on) may be missing before its station is `suspect`. `null`: no such check, and a missing board is found by the next job |
| `reflash_after_job` | `true` | Reflash the canary after every job and lease |
| `notify_command` | none | A shell command run when a station is quarantined, with `HILLAB_STATION`, `HILLAB_EVENT` and `HILLAB_DETAIL` set |
| `notify_timeout` | `30s` | How long `notify_command` may run before it's stopped |

### `leases`

| Key | Default | |
| --- | --- | --- |
| `idle` | `30m` | A lease driven from another machine ends after this long with no command and no open console or forward. `null`: only its time and heartbeats end it |

### `adapters`

| Key | Default | |
| --- | --- | --- |
| `git_notes` | `false` | After each run, add a summary as a git note (`refs/notes/hillab`) to the run's commit, in the checkout its plan came from |

### `report`

| Key | Default | |
| --- | --- | --- |
| `auto` | `true` | Regenerate the report after every run |
| `out` | `<home>/report` | Where the report is written |
| `history` | `20` | Runs shown on each test's page |
| `url` | none | Where the report is served. Statuses, PR comments, chat messages and the dashboard link to it. Unset: the coordinator's own `/report` under `auth.public_url`, when `api.listen` is on and `auth.public_url` is set |

### `dashboard`

| Key | Default | |
| --- | --- | --- |
| `enabled` | `true` | Serve the dashboard at `/ui` on the TCP listener |

### `api`

| Key | Default | |
| --- | --- | --- |
| `listen` | none: off | The TCP listener, `host:port`, such as `127.0.0.1:8470`. `hil daemon --listen` overrides it |

### `notify`

A list. Each entry is one chat room.

| Key | Default | |
| --- | --- | --- |
| `kind` | `slack` | `slack`, `matrix`, `zulip`, `ntfy`, or an installed plug-in's |
| `url` | required | The incoming webhook URL (ntfy: the topic's URL); `env:NAME` reads it from the environment |
| `token` | none | An ntfy access token, for servers that require one |
| `events` | `[main_failed, main_fixed, quarantined]` | What the room is told about ([events](operating.md#chat-rooms)) |
| `branches` | `[main, master]` | Whose runs count |
| `timeout` | `15s` | How long sending a message may take |
| `options` | `{}` | A plug-in notifier's own settings |

### `trust`

| Key | Default | |
| --- | --- | --- |
| `untrusted` | `wait` | Before approval, fork code runs nothing (`wait`), or its builds, host and emulated tests (`build`). Hardware jobs always wait |
| `env_allow` | `[]` | More environment variables untrusted runs keep ([environment variables](security.md#environment-variables)) |

### `execution`

| Key | Default | |
| --- | --- | --- |
| `local` | `true` | When no connected worker may take a job, run it in the daemon. `false`: wait for a worker |
| `wait` | `10m` | With `local: false`, how long a job waits for a worker before it's `broken` (`no_worker`) |
| `stop_grace` | `20s` | How long a test that timed out or was cancelled gets to run its own teardown before it's killed |
| `exit_grace` | `30s` | How long a test process may take to exit after it wrote its result |

The coordinator sends `stop_grace` and `exit_grace` with each test, so they hold on its workers too. A
station stays reserved for the test until its `stop_grace` is over.

### `sandbox`

Read on a worker or agent started with `--sandbox`.

| Key | Default | |
| --- | --- | --- |
| `backend` | `oci` | What runs the sandbox: `oci` (Podman or Docker), or an installed plug-in's |
| `options` | `{}` | A plug-in backend's own settings |
| `images` | `{}` | The image for a job without a runtime, by its build system (`zephyr`, `esp-idf`, ...) |
| `default_image` | none | The image when `images` has none. With neither, such a job is `broken` (`sandbox_needs_image`) |
| `runtime` | the engine's default | The OCI runtime: `crun`, `runc`, `runsc` (gVisor), `kata`, ... |
| `yocto_mirrors` | this home's own | Trusted Yocto caches (`downloads/` and `sstate/`) untrusted builds read as mirrors |
| `registries` | `[]`: any | Prefixes every image a sandbox runs must start with: a plan's runtime image, and this worker's own `images` and `default_image`. A job whose image matches none is `broken` (`sandbox_image_refused`). List an image you built locally too, such as `localhost/my-zephyr:` |
| `trusted` | `false` | Sandbox trusted runs' attempts too |
| `cpus` | `2` | CPUs per container. `0` or `null`: no limit |
| `memory` | `4g` | Memory per container. `null`: no limit |
| `pids` | `1024` | Processes per container: at least 1 |
| `tmpfs` | `1g` | The size of each writable tmpfs (`HOME`, `/tmp`) |
| `allow_rootful` | `false` | Allow a rootful engine. For tests only: an escape there is root on the worker |

### `build_cache_size`

How many build directories in `<home>/work` the daemon keeps. Default `20`.

### `artifacts`

When old build artifacts are removed. Coordinators, workers and agents each read their own
`config.yaml`. [What stays whatever the limits](storage.md#old-build-artifacts).

| Key | Default | |
| --- | --- | --- |
| `keep_days` | `30` | Remove a build's artifacts when unused for this many days. `0`: never by age |
| `max_gb` | `20` | Above this total, remove the least recently used. `0`: no limit |

### `builds`

| Key | Default | |
| --- | --- | --- |
| `at_once` | `1` | Builds a worker or agent runs at the same time, each with the `cpus` and `memory` below. The daemon's own builds follow [`workers`](#workers) |
| `cpus` | none | CPUs for a build in a container runtime: the container's `--cpus`, bitbake's threads and make jobs |
| `memory` | none | The container's `--memory`, such as `24g` |
| `accept_licenses` | `[]` | Licenses this machine's owner accepts for builds. `fsl-eula` is the only one ([accepting build licenses](operating.md#accepting-build-licenses)) |

### `environments`

| Key | Default | |
| --- | --- | --- |
| `build` | `auto` | Build environments HIL Lab needs. `off`: use only the ambient and adopted ones |
| `keep_days` | `90` | Delete a built environment or SDK unused for this many days |
| `min_free_gb` | `20` | Below this much free disk, delete the least recently used, and build none |
| `timeout` | `4h` for the big downloads, `1h` for other steps | How long each step of preparing an environment may take. Set it, and it applies to every step |

### `limits`

How much the coordinator sends on for a run.

| Key | Default | |
| --- | --- | --- |
| `source_mb` | `200` | The largest plan directory sent to a worker, in MB |
| `upload_gb` | `8` | What one attempt, or one lease, may upload to its stations in all, in GB |

### `agent`

What `hil agent` and `hil worker` take as options. An option on the command line wins, and so does
`HILLAB_COORDINATOR` for `coordinator`. The token is read from `HILLAB_AGENT_TOKEN` only.

| Key | Default | Option |
| --- | --- | --- |
| `coordinator` | none | `--coordinator`: the coordinator's URL |
| `name` | the host name | `--name` |
| `listen` | `127.0.0.1:8790`, or `0.0.0.0:8790` without a tunnel | `--listen` |
| `advertise` | none: dial out | `--advertise`; an agent's only |
| `builds` | `[]` | `--builds`: the build systems it offers |
| `runs` | `[]`; for a worker `[sims, tests]` | `--runs` |
| `sandbox` | none | `--sandbox`: `podman` or `docker` |
| `untrusted_only` | `false` | `--untrusted-only` |
| `no_secrets` | `false` | `--no-secrets` |

`untrusted_only` and `no_secrets` can't be turned off from the command line once they're `true` here.

### `labs`

A list. A lab with no entry is public and has no labels.

| Key | Default | |
| --- | --- | --- |
| `id` | required | The lab's name, as in the inventory and the agent |
| `projects` | `public` | The projects allowed on its stations, or `public` for all |
| `labels` | `{}` | Labels every station in the lab gets |
| `admins` | `[]` | No longer gives anyone `lab-admin`. The coordinator refuses to start while it names anyone; `hil access import` copies it to the access file |
| `own_projects` | `[]` | Projects that go first on its stations, within a priority class. Each must be a configured repo's project that the lab allows |

Two entries with the same `id` are an error.

### `auth`

Leave it out to use only tokens and the Unix socket.

| Key | Default | |
| --- | --- | --- |
| `public_url` | required | Where browsers reach the coordinator: `https://` and no path ([set up login](identity.md#set-up-login)) |
| `admins` | `[]` | Subjects with every right: the first admin, and the way back in. They give everyone else [their roles](identity.md#giving-people-roles) |
| `providers` | `[]` | Login providers; the keys are below |
| `session` | see below | How long sessions last |
| `fresh` | `1h` | How recent a login sensitive actions need |

`providers`, one entry each:

| Key | Default | |
| --- | --- | --- |
| `name` | required | Lowercase letters, digits and `-`; the prefix of its subjects (`github:alice`) |
| `kind` | required | `github`, `google`, `entra` or `oidc` |
| `client_id` | required | |
| `client_secret` | none | As `env:NAME` |
| `issuer` | none | `oidc`: the issuer URL |
| `tenant` | none | `entra`: your Directory (tenant) ID ([Microsoft Entra ID](identity.md#microsoft-entra-id)) |
| `scopes` | the kind's default | Scopes to request |
| `groups_claim` | `groups` | `oidc`: the claim that lists a person's groups |
| `api`, `web` | GitHub's | `github`: a GitHub Enterprise server's addresses |
| `allow` | required | Who may log in: `users`, `orgs`, `teams`, `groups`, `domains` ([the allow-list](identity.md#the-allow-list)) |

`session`:

| Key | Default | |
| --- | --- | --- |
| `lifetime` | `12h` | A browser session's longest life |
| `idle` | `2h` | A browser session ends after this long unused |
| `cli_lifetime` | `12h` | A command-line session's longest life |

`personal_token_login_days` (default `30`): a [personal token](identity.md#personal-tokens) stops
working when its owner hasn't logged in for this many days, and works again after they do.

`personal_token_days` (default `90`): how long a personal token lasts unless its maker says.
`personal_token_max_days` (default `365`, at most 3650): the longest they may choose. Tokens
already made keep their end date.

`invite_days` (default `7`, at most 365): how long an [invitation](identity.md#invitations) works.

`people_keep_days` (default `400`): how many days after their last login a person is forgotten;
`0` keeps everyone ([who has logged in](identity.md#who-has-logged-in)).

### `secrets`

A list. Each entry is one secret and its binding.

| Key | Default | |
| --- | --- | --- |
| `name` | required | Capital letters, digits and `_` |
| `value` | | `env:NAME` only; a literal value is refused |
| `file` | | A file with mode 0600, instead of `value` |
| `projects` | required | The projects it's for, or `"*"` |
| `refs` | required | Full refs, with globs after the prefix (`refs/tags/v*`) |
| `events` | `[push, tag, schedule]` | Also `pr`, `manual` and `submit` if listed |
| `jobs` | `tests` | `tests`, `builds` or `both` |
| `workers` | `[]`: any that takes secrets | The workers it may go to |
| `as` | `env` | `env` (a variable) or `file` |

### `secret_store`

| Key | Default | |
| --- | --- | --- |
| `backend` | `files` | `files` (under `<home>/secrets/`), or an installed plug-in's |
| `options` | `{}` | The backend's own settings |

### `audit`

| Key | Default | |
| --- | --- | --- |
| `enabled` | `true` | `false`: nothing is written |
| `keep_days` | `400` | Delete months older than this. `0` keeps everything |
| `rate_limit` | `20` | Best-effort events per kind and actor, per minute |
| `backend` | `files` | `files`, or an installed plug-in's |
| `options` | `{}` | A plug-in backend's own settings |

### `scheduling`

| Key | Default | |
| --- | --- | --- |
| `fair_share` | `true` | `false`: priority, then oldest first, whatever the project |
| `half_life` | `1h` | How fast past station time stops counting |

### `store`

| Key | Default | |
| --- | --- | --- |
| `pool_size` | `10` | PostgreSQL connections kept open |
| `max_overflow` | `20` | More connections while busy |
| `connect_wait` | `60s` | How long the daemon waits for the database at start |
| `mirror` | none | Copy records to object storage; the keys are below |

`mirror` ([mirroring records](storage.md#mirroring-records-to-object-storage)):

| Key | Default | |
| --- | --- | --- |
| `backend` | `s3` | `s3`, or an installed plug-in's |
| `url` | required | `s3://bucket/prefix` |
| `endpoint` | AWS | The S3 server, such as `https://s3.lan:9000` |
| `region` | `us-east-1` | |
| `path_style` | `true` | `false`: `bucket.endpoint` addressing |
| `access_key`, `secret_key` | required for `s3` | `env:NAME` or `file:/path`; a literal value is refused |
| `ca_file` | none | A private CA's certificate |
| `interval` | `1m` | How often finished runs are uploaded |
| `history_interval` | `5m` | How often station histories and the audit log are uploaded |
| `timeout` | `60s` | `s3`: how long to wait for the server's answer |
| `retries` | `4` | `s3`: how often a request that failed is tried again |
| `options` | `{}` | A plug-in backend's own settings |

### `imports`

| Key | Default | |
| --- | --- | --- |
| `close_after` | `2h` | An imported run that no file has come to for this long is closed and its gate judged. `null`: only `--close` closes it |

### `plugins`

Settings of plug-ins installed from other packages, one entry per plug-in, under its name. Each
plug-in checks its own entry when `config.yaml` loads. An entry for a plug-in that isn't
installed is an error that lists the installed ones, unless `HILLAB_PLUGINS` leaves it out.
HIL Lab's own plug-ins use the sections above instead. A plug-in's documentation says what its
entry takes ([writing plug-ins](writing-plugins.md#settings)).

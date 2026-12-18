# Operating HIL Lab

This page is for whoever runs the daemon. It takes you from a repo that runs once on your
desk to one that runs on every push, then covers the day-to-day work, the configuration, the
API, labs, backups and upgrades. To wire up a bench, start with the [bench guide](bench-guide.md).

## What runs where {#what-runs-where}

The daemon, `hillab daemon`, runs on one machine, the coordinator. It polls your repos, queues
runs, builds, runs host and QEMU tests, schedules hardware jobs on stations, writes the results
and the report, and posts commit statuses and chat messages. There is one daemon per home
directory.

Stations are either local to the daemon (listed in its inventory) or served by an agent,
`hillab agent`, on a bench host elsewhere on the network. Workers, `hillab worker`, can take
test code, simulations and builds off the coordinator. Both are covered in
[remote agents](remote-agent.md).

The CLI and `hillab mcp` on the coordinator talk to the daemon over its Unix socket. CI, other
machines, agents and workers use the TCP API with a token.

## Make a repo run continuously

You need:

* A Linux bench host with your boards on USB. A Raspberry Pi 4 is enough. A hub with per-port
  power switching (`uhubctl`) lets HIL Lab power-cycle boards; without one, it resets them.
* Zephyr (west and the SDK) on the bench host, and a Zephyr app repo the host can `git clone`.
* Boards HIL Lab can flash: the nRF52840 DK, nRF5340 DK and other J-Link or nrfutil boards via
  `west flash`, the ESP32 family via `esptool`, CMSIS-DAP boards such as the FRDM-MCXA153 via
  `pyocd`, and the FRDM-IMX93 (Yocto) via `recovery`. For another flash tool, power switch or
  instrument, a driver can come from any installed package
  ([writing drivers](writing-drivers.md)).

Two boards of the same kind are worth having, so a lab failure on one is retried on the other.
A canary image per station and `qemu-system-arm` for emulated tests are optional.

1. Install HIL Lab on the bench host with `uv tool install "hillab[hardware]"`, or
   `pipx install "hillab[hardware]"`. For Zephyr, HIL Lab has to find `west`; see
   [install HIL Lab](install.md).
2. In your app repo, run `hillab init --board <board>`, then `hillab check`,
   `hillab lab check` and `hillab run`. Commit `hillab.yaml` and `tests/hil/`. The
   [quickstart](quickstart.md) walks through this step.
3. List your repo under `repos:` in `~/.local/share/hillab/config.yaml` and start
   `hillab daemon`. The daemon polls the repo, so it needs no inbound access.

A few more lines of `config.yaml` connect it to the rest of your tools
([configuration](#configyaml) has the full example):

* `forge:` posts a commit status per gate and a PR comment on GitHub, GitLab or Forgejo/Gitea.
  Give it a fine-grained token with write access to commit statuses and pull requests on that one
  repo ([security](security.md)).
* `notify:` sends failures on main, fixes and quarantines to a Slack, Matrix, Zulip or ntfy room.
  A room can ask for more ([chat rooms](#chat-rooms)).
* `report.url`, if you serve `~/.local/share/hillab/report` with any static file server, makes
  statuses and messages link to the run.
* `api.listen` and a token from `hillab token create` let your CI start runs
  ([CI and `hillab submit`](ci-submit.md)).

A plug-in can add other forges and chat services
([writing plug-ins](writing-plugins.md#backends)). `forge.kind` and `notify[].kind` must name one
that is installed. Otherwise `config.yaml` doesn't load, and the error lists the installed kinds.

### Run the daemon as a service

On Linux, run it as a systemd user unit; the [bench guide](bench-guide.md#run-the-daemon-as-a-service)
has one. Keep secrets in an `EnvironmentFile` with mode 0600 instead of in `config.yaml`. On
macOS, see [macOS](macos.md). `SIGTERM` stops the daemon the same way Ctrl-C does: running jobs
finish their station teardown first.

If your jobs run on workers and your stations on agents, the coordinator can run from the
container image or as a hardened system unit instead. [Deploying a coordinator](deploying.md)
covers both, along with the health checks `/healthz`, `/readyz` and `hillab health`.

## Day to day

`hillab status`, `hillab lab list` and the report show what the daemon is doing.

A run ends `failed` when the code or the test is wrong, and `incomplete` when the lab is: a
broken board, a flaky cable. An incomplete run stays pending on the forge. It never shows green.

When the lab blocks a run you need merged, `hillab override <run-id> --reason "..."` publishes
it as a success under your name. HIL Lab allows it only when every failed or broken job has
station diagnoses alone. It refuses if a job has a code or test diagnosis or none at all, if a
job was cancelled, or if a ROM or RAM gate failed.

To mark a known problem, run `hillab triage link <diagnosis-code-or-test> <issue-url>`. Reports
and PR comments then show the link next to matching failures.

`hillab repro <job-id>` rebuilds a failed job's commit and reruns it on the same station. It
tells you whether the outcome repeated and whether the toolchain has changed since. A simulated
job reruns with its original seed, and HIL Lab compares the two records: artifact, seed,
outcome, measurements and consoles, ignoring host timestamps. With `--exact`, the job counts as
reproduced only if all of those match. BabbleSim and `native_sim` without a network do match. A
`native_sim` node on a network talks to the host's network stack, so its timings differ from
run to run.

Before you unplug anything on the bench, run `hillab lab drain <station>`. The station finishes
its current job first. `hillab lab lease <station>` gives you a Python shell with the board's
handle, and the scheduler stays off the station until you're done.

`hillab mcp` gives an MCP client, such as Claude Code or an IDE assistant, tools to start runs,
wait for them, and read records and logs. See [MCP server](mcp.md).

With `pull_requests: true` on the repo and an `events.pr` in the plan, pull requests run too. A
PR from a fork, opened by someone without write access, waits until you comment
`/hillab approve <sha>`. Read [security](security.md) before you turn this on.

### Quarantine and requalify

A station that keeps failing is quarantined, and the daemon announces it if `notify` is set. Fix
the station, then run `hillab lab requalify <station>`. Requalifying runs the canary
`requalify_cycles` times. When every cycle passes, the station is `ready` again and its fault
rate starts over from zero.

### Chat rooms {#chat-rooms}

Each `notify:` entry is one room. Its `events` list says what the room is told about, and its
`branches` list says which branches' runs count (default `main` and `master`). By default a
room gets `main_failed`, `main_fixed` and `quarantined`, so it hears about problems and fixes
but not about every passing run.

| Event | When |
| --- | --- |
| `main_failed` | A run on one of the room's branches failed |
| `main_fixed` | A run there passed after a failed one |
| `run_passed` | A run there passed |
| `run_failed` | A run there failed: a gate failed, so the code is at fault |
| `run_incomplete` | A run there is incomplete: no gate failed, but jobs were `broken` by the lab |
| `run_error` | A run there could not start, for example because the plan didn't load |
| `quarantined` | A station was quarantined |
| `suspect` | A station became suspect; a canary checks it before its next job |
| `drained` | A station was drained |

A run sends a room one message at most. If a room lists both `main_failed` and `run_failed`, a
failed run on `main` is sent once, as `main_failed`. Overridden runs and runs of some jobs only
(`--only`) send nothing.

```yaml
notify:
  - { kind: slack, url: env:SLACK_WEBHOOK }       # the defaults
  - kind: ntfy
    url: https://ntfy.sh/acme-bench
    events: [run_failed, run_incomplete, quarantined, suspect, drained]
    branches: [main, release]
```

### The report {#the-report}

With `report.auto`, the daemon regenerates the static report in `<home>/report` after every
run. You can also run `hillab report` yourself. It has these pages:

* Runs: each run's jobs, gates, failure categories, size deltas and traces.
* Tests: one page per test, variant, target and project, over the last `report.history` runs.
  Each shows the pass rate, first-try passes, retries and lab (`broken`) results, each
  station's share and median duration, charts of the duration and of each measurement, and a
  table with one row per run (when, commit, event, the station of every attempt, diagnoses,
  measurement values, result). The project comes from the repo (`repos:`), so two repos whose
  plans share a name get separate pages.
* Stations: state, health and events per station.
* Timeline: which station ran what and when, over the week up to the newest attempt. Each
  attempt is a bar coloured by its result, with extra lanes for builds and for host or emulated
  jobs. Behind a station's bars you see its states: held for the run's next job (lease reuse),
  restoring its known-good image, suspect, quarantined, drained. Activity splits into sessions
  wherever there's a gap of 30 minutes, such as a soak or a nightly, and each lane shows how
  busy it was and how long it was held. If the stations sit idle while the builds lane is full,
  the builds are the bottleneck.
* Size trends: ROM and RAM per build target.

The report is the operator's view, and it shows everything, unfiltered. For a soak's tally, a
time window or one project's view, use `hillab history` and `hillab timeline`, or the API's
`/tests` and `/timeline`. Those show each caller only what it may see ([history](history.md)).
The live [dashboard](dashboard.md) is served from the API listener.

### JUnit XML for CI {#junit}

Some CI systems only show test results they read from JUnit XML. `hillab report --format junit`
writes one run as `junit-<run-id>.xml`, in `<home>/report/junit` or in the directory you give
with `--out`. It exports the newest run unless you name one with `--run`.

```sh
hillab report --format junit --run r_01JF... --out results/
```

From another machine, `--url` fetches the file from the coordinator. It needs `--run` and a
token with the `read` scope in `HILLAB_TOKEN`, or a session from `hillab login`. A CI job that
starts the run with `hillab submit` can use `--junit PATH` instead
([test results in your CI](ci-submit.md#test-results-in-your-ci)).

```sh
hillab report --format junit --url https://ci.example.com --run r_01JF... --out results/
```

Each test job becomes a `<testsuite>`, and each of its cases a `<testcase>`. The cases come from
the job's last attempt. HIL Lab's results map onto JUnit like this:

| Result | JUnit |
| --- | --- |
| `passed` | A plain `<testcase>` |
| `failed` | `<failure>` with the case's message. A failure that a plan's `known_issues:` entry mutes is still a `<failure>`, and its message names the issue |
| `broken` | `<error>`. Its `type` is the diagnosis code, such as `flash_failed`, and its text lists the attempt's diagnoses |
| `skipped` | `<skipped>` with the reason |
| Still queued or running | `<skipped>`, saying the job didn't finish |

`suspect`, `quarantined` and `drained` are station states, not results, so they don't appear.
A job that a failing board spoiled is `broken`, which is an `<error>`. A job that failed outside
its cases, in a fixture or while booting, gets one more `<testcase>` named after the test, so
the counts match the job's result. Builds are left out. When a build fails, its tests are
`skipped` and say why. Each suite's `<properties>` carry the run and job ids, the station, the
commit, the number of attempts, and whether the job was flaky or muted.

In a GitLab job that runs on the bench host, collect the file even when the run fails:

```yaml
hil:
  tags: [bench]
  script:
    - hillab run --event push
  after_script:
    - hillab report --format junit --out results/
  artifacts:
    when: always
    reports:
      junit: results/junit-*.xml
```

In Jenkins, the `junit` step reads the same file: `junit 'results/junit-*.xml'`.

The gates still decide whether a run passed. The JUnit file is for showing results where your
CI shows them.

## The home directory

The home is `$HILLAB_HOME`, else `$XDG_DATA_HOME/hillab`, else `~/.local/share/hillab`. Every
command takes `--home`.

| Path | What |
| --- | --- |
| `config.yaml` | The daemon's configuration ([below](#configyaml)) |
| `results/runs/<run>/` | Run and test records and their attachments. This is the source of truth. |
| `results/stations/<station>/history.jsonl` | Each station's event history |
| `index.db` | SQLite index of `results/` and `audit/`, or PostgreSQL ([below](#postgresql)). It can always be rebuilt. |
| `results/.store-id` | The results tree's id. The index records it and refuses another tree's. |
| `artifacts/` | Build artifacts, by content hash |
| `work/` | Build directories (the last `build_cache_size` are kept), plus lease and attempt scratch space |
| `envs/` | Environments HIL Lab built (`zephyr/`, `esp-idf/`), adopted ones (`adopted.json`), locks, and `git/`. `git/` holds bare repositories by project name; built Zephyr workspaces clone from them with hardlinked objects, and they're pruned along with the workspaces. |
| `toolchains/` | Zephyr SDKs by version and ESP-IDF tools (`espressif/`) |
| `report/` | The static report. Set `report.out` to put it elsewhere. |
| `tokens.json` | API tokens, hashed (mode 0600) |
| `agents/` | Registered agents' stations and keys (mode 0600) |
| `triage.json`, `approvals.json` | Known-issue links, and approved untrusted commits |
| `audit/` | The audit log, one JSONL file per month ([below](#the-audit-log)) |
| `daemon.sock` | The API's Unix socket (mode 0600). For long home paths it's a short path under `/tmp`. |

Station locks live in `$HILLAB_LOCK_DIR`, else `/tmp/hillab-locks-<uid>`. That way every HIL Lab
process run by one user on a host (the daemon, `lab lease`, an agent) shares them.

## Configuration {#configyaml}

The daemon reads `<home>/config.yaml` when it starts, so restart it after you change the file.
Every key is optional, and
[`schemas/config.schema.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/config.schema.json)
is the full schema. Any secret can be written as `env:NAME` to read it from the environment.

```yaml
schema_version: "1"
inventory: /srv/lab            # the lab inventory (file or directory; relative: to the home); default: none
repos:
  - url: https://github.com/acme/fw.git
    poll_interval: 60s
    plan: hillab.yaml
    webhook_secret: env:FW_WEBHOOK_SECRET   # push webhooks poll now
    pull_requests: true                     # PR heads too; forks wait for approval
    forge: { token: env:GITHUB_TOKEN }      # statuses per gate and a PR comment
    # forge: { kind: gitlab, token: ... }   # kind: github, gitlab, gitea or forgejo; default:
    #                                       # from the host (github.com, gitlab.*, codeberg.org)
workers: { host: 2, emulated: 2, build: 1 } # concurrent jobs of each kind
health:
  canary_idle: 30m             # canary before a lease on a station idle this long (null: never)
  quarantine_threshold: 0.5    # station-fault rate (EWMA of jobs) above which a station is quarantined
  quarantine_min_jobs: 4
  retry_budget: 2              # station-failure retries per job, on other stations
  requalify_cycles: 3
  reflash_after_job: true      # the canary goes back on after every job and lease
leases: { idle: 30m }          # a lease from another machine ends after this long unused (null: never)
report: { auto: true, url: https://bench.example.com/hillab, history: 20 }
api: { listen: 127.0.0.1:8780 }
dashboard: { enabled: true }  # the live dashboard at /ui on the API listener
notify:
  - { kind: slack, url: env:SLACK_WEBHOOK }  # also matrix, zulip, ntfy
trust: { untrusted: wait }     # or build: fork PRs build and run host/QEMU tests before approval
build_cache_size: 20
environments: { build: auto, keep_days: 90, min_free_gb: 20 }  # build: off to only use adopted ones
builds: { cpus: 10, memory: 24g }  # limits for Yocto builds on this machine (default: none)
# builds: { accept_licenses: [fsl-eula] }  # licenses you, this machine's owner, accept for builds
plugins:                       # plug-ins from other packages, each under its name
  pager: { url: https://pager.example.com/api, token: env:PAGER_TOKEN }
```

`plugins:` holds the settings of plug-ins installed from other packages, one entry per plug-in.
Each plug-in checks its own entry when `config.yaml` loads. An entry for a plug-in that isn't
installed is an error that lists the installed ones, unless `HILLAB_PLUGINS` leaves it out.
HIL Lab's own plug-ins use the sections above instead. A plug-in's documentation says what its
entry takes ([writing plug-ins](writing-plugins.md#settings)).

### Accepting build licenses

Some builds can't proceed without accepting a license, and a plan must not accept one on behalf
of whoever runs it. `builds.accept_licenses` is where the machine's owner accepts it instead.
The one such license today is `fsl-eula`, NXP's binary EULA for i.MX firmware (Yocto's
`ACCEPT_FSL_EULA`). Read it (`EULA.txt` in meta-freescale) before you add it. A build that needs
a license this machine hasn't accepted is `broken` with `license_not_accepted`. A build that
used one records it in `environment.accepted_licenses`.

## The API, tokens and TLS

The Unix socket needs no token: anyone who can open it is already the daemon's user. The TCP
listener (`api.listen`) is off until you set it. Every request to it needs a token or a person's
login session; [deploying](deploying.md#exposing-the-whole-api) lists the few routes that
answer without one.

```sh
hillab token create ci -s submit -s read     # the secret is printed once
hillab token list
hillab token revoke <id-or-name>
```

| Scope | For |
| --- | --- |
| `read` | Dashboards, and `hillab mcp` reading results |
| `submit` | CI starting runs (only of repos in `config.yaml`) and cancelling them |
| `lab` | Leases, drain, requalify, repro, overrides, approvals |
| `agent` | A bench host's `hillab agent`, or a `hillab worker` |
| `admin` | Everything, including the audit log, secrets, the store and shutting the daemon down |

The [API reference](api.md) lists every call and the scope it needs. It points elsewhere for the
dashboard's pages, the agents' tunnel and the station proxy. People can also log in with
GitHub or OpenID Connect instead of using tokens; see [logging in](identity.md).

### Put TLS in front

The listener speaks plain HTTP. When anything reaches it from another host, keep it on
`127.0.0.1` behind a TLS reverse proxy. With Caddy:

```
bench.example.com {
    handle_path /api/* {
        reverse_proxy 127.0.0.1:8780 {
            flush_interval -1          # run events are long polls
        }
    }
    handle_path /hillab/* {
        root * /home/ci/.local/share/hillab/report
        file_server
    }
}
```

With nginx, do the same with `proxy_pass http://127.0.0.1:8780/;`, `proxy_buffering off;` and
`proxy_read_timeout 60s;`, since event polls wait up to 30 s. Agents and workers keep a
WebSocket open through the proxy, so nginx also needs `proxy_http_version 1.1;` and the
`Upgrade` and `Connection` headers passed on.

Clients then use `https://bench.example.com/api` as the daemon's URL: `hillab mcp --url`,
agents' `--coordinator`, and CI's `POST /runs`.

Forge webhooks go to `/hooks` (`/api/hooks` behind the proxy above). They need no token, because
the repo's `webhook_secret` verifies them. [Deploying](deploying.md#https-and-webhooks) shows how
to expose only `/hooks` to the internet.

### Remote agents and workers

Each bench host runs `hillab agent` with an `agent`-scope token. The agent dials out: it keeps
one WebSocket open to the coordinator's API (`/agents/<name>/tunnel`), and the coordinator
reaches it through that for flashing, consoles and meters. A bench host therefore needs no
inbound port and can sit behind NAT. An agent started with `--advertise` is reached at that URL
instead, which means the coordinator has to be able to open connections to it.

Run the same HIL Lab version on the coordinator, its agents and its workers, and upgrade them
together. Setup, timing and failure handling are in [remote agents](remote-agent.md).

## Labs and fair share

### Who may use a lab

A lab is an ownership boundary. In `config.yaml`, list the projects each lab allows on its
stations, and give the lab labels if you want tests to select by them:

```yaml
labs:
  - id: my-bench                 # the inventory's (and agent's) lab name
    projects: [firmware, demo]   # repos: an entry's name, else its URL's last part
    labels: { region: us-west }
  - id: guest-bench
    projects: public             # the default, as for a lab with no entry
```

A job then goes only to stations in labs that allow its project. A test can ask for a lab
(`requires: { lab: guest-bench }`) or a lab label (`region: us-west`). All the stations of a
multi-node job come from one lab.

You can restrict tokens to labs and projects:

```sh
hillab token create guest-admin -s lab -s read --lab guest-bench   # a lab's admin
hillab token create guest-agent -s agent --lab guest-bench         # its agent
hillab token create demo-ci -s submit -s read --project demo       # one project's CI
```

A token with `--lab` drains, requalifies, leases and repros only that lab's stations. As an
agent token, it registers stations only in that lab. It sees only that lab's stations, leases
and agents, and of other projects' runs it sees just the jobs that ran on its stations,
consoles included.

A token with `--project` starts, overrides, approves and sees only that project's runs.

A token restricted to labs acts for no project unless you also give `--project`. An `admin`
token can't be restricted. The HTML report belongs to the operator and isn't filtered.

### Fair share

When several projects share the stations, each gets its turn. Jobs fall into priority classes:
`release`, `interactive`, `pr`, `nightly` and `background`. A higher class always goes first.
Within a class, the project that has used a lab least lately goes first.

When a station is free, the daemon picks among the jobs waiting for it in this order:

1. The higher class.
2. A project the lab lists in `own_projects`.
3. The project with the least station time on that lab, for its `share`.
4. The oldest job.

A job that needs several stations (a multi-node topology) takes them all at once, and only if
it would get each of them. A job waits only on the stations it would take. It doesn't wait on a
station it failed on while another matching station can still free up.

When a run slot is free (`daemon --max-runs`), the order is:

1. The higher class.
2. The project with the fewest running runs, for its `share`.
3. The least station time across all labs, for its `share`.
4. The oldest run.

"For its `share`" means divided by the project's `share:` weight (1 unless its repo sets one), so
a project with `share: 2` can use twice the station time before it goes behind another.

Nothing is preempted: a job keeps its station until it ends. Station time counts from when a
job takes a station until the station is free again, including time it's held for lease reuse.
Canaries (including the one an idle station gets before a job), requalification and people's
leases count for no one. Runs of a local directory count as the project `(local)`. Past time
counts less and less: after one half-life, it counts half as much. Lease reuse gives way to
other projects. If a station is being held for a run's next job and another project's waiting
job would get it, that job gets it instead.

```yaml
scheduling:
  fair_share: true      # false: priority, then oldest first, whatever the project
  half_life: 1h         # how fast past station time stops counting
repos:
  - url: https://github.com/acme/firmware.git
    share: 2            # twice the station time of a project with the default 1
labs:
  - id: acme-bench
    projects: [firmware, demo]
    own_projects: [firmware]   # first on this lab's stations, within a class
```

`hillab status` shows each queued run's project and a table of shares: weight, station seconds
used (across all labs and per lab, after decay), and running and queued runs. `GET /status` has
the same under `share`. A token restricted to projects sees only its projects there, and a token
restricted to labs sees only those labs' usage. When fair share holds a job back, the run's
`waiting` event says why: `"why": "my-bench/nrf-a goes to project esp first (fair share)"`.

The daemon keeps usage in memory. When it starts, it rebuilds usage from the index's attempts
over the last 8 half-lives, so a restart doesn't reset it. Holds and a multi-station job's
other stations aren't in the index, so the restored figure is close but not exact.

Worker slots (`workers:`) are per run and aren't shared out. Fair admission of runs already gives
each project builds and simulations in proportion.

## Simulated networks {#simulated-networks}

A `native_sim` test whose topology has an `ip` or `ethernet` medium runs in a network of its
own: a bridge, a TAP per node, and the impairments applied with `tc netem`. All of it lives in a
user and network namespace that disappears with the attempt. No host interface is touched and
nothing runs as root. On the host, you need Linux with `nsenter` (util-linux), `ip` and `tc`
(iproute2), and the `tun`, `bridge` and `sch_netem` kernel modules. A test that runs in a
container runtime gets its network from the container instead
([runtimes](plan-format.md#runtimes)).

Ubuntu 24.04 and later don't let unprivileged programs create user namespaces
(`kernel.apparmor_restrict_unprivileged_userns=1`). Rather than lift that for every program,
install HIL Lab's small `hillab-netns` helper with an AppArmor profile that allows it for that
one file. Do this once per host:

```sh
sudo $(which hillab) netns install    # /usr/local/libexec/hillab/hillab-netns + profile
hillab netns check                    # as yourself: builds and tears down a test network
```

The helper only creates the namespace and waits; HIL Lab builds the network inside it. It runs
with `/usr/bin/python3` (3.12 or later), and only the installing user's group may run it.
`sudo hillab netns uninstall` removes the helper and the profile. Other Linux distributions
allow unprivileged user namespaces and need no install; `hillab netns check` tells you so.
Without either, these tests are `broken` with `network_setup_failed` and a hint to install the helper.

## BabbleSim {#babblesim}

`bsim` variants, like `native_sim` ones, need Linux on x86-64: a Linux host, or a container
runtime ([where jobs run](plan-format.md#where-jobs-run)). Elsewhere, a run refuses them.

When the plan names a Zephyr version, or the tests run in a container, HIL Lab builds BabbleSim
itself ([runtimes](plan-format.md#runtimes), [environments](plan-format.md#environments)). The
rest of this section is for the Zephyr HIL Lab finds on the host. There, BabbleSim has to be
built on the host that runs the tests, and the daemon (or `hillab run`) started with
`BSIM_OUT_PATH` pointing at it. Zephyr's `*_bsim` builds also need `BSIM_COMPONENTS_PATH`.

In a west workspace, add `nrf_hw_models` and the `babblesim_*` projects to the manifest's
`name-allowlist` (Zephyr's `west.yml` lists them in the `babblesim` group), enable the group with
`group-filter: [+babblesim]`, and run `west update`. Then build it:

```sh
cd tools/bsim
ln -s components/common/Makefile Makefile
BSIM_OUT_PATH=$PWD BSIM_COMPONENTS_PATH=$PWD/components make everything -j8
```

Set `BSIM_OUT_PATH=<workspace>/tools/bsim` and
`BSIM_COMPONENTS_PATH=<workspace>/tools/bsim/components` in the daemon's environment. For
systemd, that means `Environment=` lines in the unit. A `bsim` attempt without BabbleSim is
`broken` with `sim_setup_failed`.

## The audit log

The daemon records who did what in `<home>/audit/`: approvals, overrides, drains, tokens,
leases, runs started by a person or by CI, stations added and quarantined, and its own starts.
It's on by default.

```yaml
audit:
  enabled: true      # false: nothing is written
  keep_days: 400
  rate_limit: 20     # best-effort events per kind and actor, per minute
  backend: files     # the default; or a plug-in's name
  options: {}        # a plug-in backend's own settings
```

The rest of this section is about the `files` backend. A plug-in can send events elsewhere
instead ([writing plug-ins](writing-plugins.md#audit-sinks)), but `hillab audit` and
`hillab audit verify` read only the files.

### How it's stored

The files are the record. There is one file per month, `audit-YYYY-MM.jsonl`, with one JSON
event per line. The directory is mode 0700 and the files 0600. Lines are only ever appended,
never changed. The daemon and any CLI command that changes state while no daemon is running take
turns through a lock.

Each line's `prev` field is the SHA-256 of the line before it, and a month's first line chains to
the previous month's last. When the daemon starts it checks the end of the log, and records
`audit.chain_broken` if the log was cut or changed. `hillab audit verify` walks the whole chain
and exits 1 where it breaks. This catches an edited or truncated log. It can't stop the daemon's
own Unix user from rewriting all of it; only a copy on another machine protects against that.

Some events are required: approvals, overrides, drains, returns and tokens. If their event can't
be written (say the disk is full), the action isn't taken and the API answers 503
`audit_unavailable`. Other events are best effort. If one can't be written, the daemon logs a
warning and counts the drop in `/status`.

To keep the log from flooding, best-effort events are limited to `audit.rate_limit` a minute per
kind and actor (default 20). The rest become one `audit.suppressed` event with the counts.

Months whose last event is older than `audit.keep_days` (default 400; 0 keeps everything) are
deleted when the daemon starts and when a new month begins. The deletion is itself recorded as
`audit.pruned`.

The log never records secret values, token or session secrets, cookies or request bodies.

The index has an `audit` table over the files and refills it from them before each query, so
rebuilding the index loses nothing. To keep a copy off the machine, copy the directory from a
timer, for example `rsync -a <home>/audit/ backup:hillab-audit/`. Since the files are only
appended to, each copy just adds lines.

### Reading it

```sh
hillab audit --since 7d                    # the newest 100, as a table
hillab audit --kind 'station.*' --lab bench
hillab audit --actor github:alice --json   # or --jsonl: the lines as written
hillab audit --run r_01JF...
hillab audit verify
hillab audit reconcile --since 30d
```

The filters are `--since` and `--until` (`7d`, `12h` or an ISO time), `--kind` (a kind or a
glob), `--actor` (a name or an id), `--run`, `--station`, `--lab`, `--project`, `--outcome` and
`--limit`. Over the API, `GET /audit` takes the same filters and needs the `admin` scope. It also
takes `after=<id>` to continue from a page's `next`, and `limit` up to 1000.

### Checking it against the results

`hillab audit reconcile` checks the log against the results tree. It lists each mismatch and
exits 1 if it finds any. It checks:

* Leases. Every attempt that held a station has a `lease.granted` and a `lease.released`, and
  every job's `lease.granted` has its attempt. They match on the run, the job and the attempt.
  Lease events written before 0.16.1 don't name an attempt, so any attempt of the job matches
  them.
* Approvals and overrides. Every approved run has a `run.approved` for its commit, before its
  first lease. Every override in a run's record has its `run.overridden`, and the reverse.
* Stations. Every drain, return, quarantine and requalify in a station's history has its
  `station.drained`, `station.returned`, `station.quarantined` or `station.requalified`.
* Secrets. Every secret an attempt's record says it received has its `secret.delivered` with the
  same names, and every `secret.delivered` has its attempt.

It reads only files, so it needs no daemon and no index, and it works on a restored backup. It
checks from the log's first event, or from `--since` if that's later. Months pruned by
`audit.keep_days` are gone, so records older than the log can't be checked; the command tells you
where the log starts.

Some gaps have an explanation and are listed as notes, not mismatches: a run still running, a
run lost by a restore or an index rebuild, a daemon that restarted while a run held a lease, and
an in-process run (`hillab run` with no daemon) from before those were audited. `--json` gives
the same as one document: `checked` (counts by rule), `mismatches` and `notes` (each with its
rule, message and ids), and the window.

## Backups, disk and the index {#backups-disk-and-the-index}

Back up these paths. Everything else is a cache or can be derived.

| Path | What | Holds credentials |
| --- | --- | --- |
| `results/runs/`, `results/stations/`, `results/.store-id` | Records | |
| `audit/` | The audit log | |
| `config.yaml` | Configuration | |
| `tokens.json` | API tokens (hashed) | yes |
| `agents/` | Agents' stations and keys | yes |
| `auth/` | People's names pinned to their provider ids (`pins.json`) | yes |
| `secrets/` | Secrets for trusted runs | yes |
| `approvals.json`, `triage.json` | Approved commits; known-issue links | |
| the inventory, if `inventory:` points outside the home | Stations | |

`hillab backup` takes all of it in one archive while the daemon runs, and `hillab restore` puts
it back into an empty home and index, rebuilding the index as it goes. Both are covered in
[deploying](deploying.md#backups), along with a restore drill to practise with.

`artifacts/`, `work/`, `envs/`, `toolchains/` and `report/` are caches. Results are kept until
you remove them. You can delete a run's directory, then rebuild the index. The daemon keeps the
last `build_cache_size` build directories.

### Rebuilding the index

The index is derived from the files. After a restore, or if the index is ever lost or corrupt,
stop the daemon and rebuild it:

```sh
hillab index rebuild            # refuses while the daemon runs
hillab index rebuild --check    # compare the index with the records; changes nothing
```

A rebuild reads `results/` and `audit/`. Stations keep the state their history ends in, so
quarantined and drained stations stay that way, while health starts over. The queue isn't in the
records, so runs left queued or running are finished as `error` ("lost: the coordinator was
restored or its index rebuilt while this run was ..."). Logins are kept. `hillab report
--rebuild-index` does the same rebuild before generating the report.

A `run.json` or record that can't be read is skipped and listed, and the rest is rebuilt. A
rebuild that stops halfway (a crash, Ctrl-C) leaves a mark in the index, and the daemon and
`hillab run` refuse the index until `hillab index rebuild` finishes. A rebuild pointed at
another results tree's index also drops that index's logins.

The index remembers which results tree it belongs to. If the daemon is pointed at another home's
index (a copied `HILLAB_INDEX_URL`, say), it refuses to start. Rebuild the index, or point it at
the right database.

### PostgreSQL {#postgresql}

SQLite is the default and needs nothing. For a busier coordinator, or to keep the index on a
database server, use PostgreSQL 16 or newer, and install HIL Lab with the `postgres` extra
(`hillab[postgres]`). The URL holds a
password, so keep it out of `config.yaml`. Set `HILLAB_INDEX_URL`, or put the URL in a file and
set `HILLAB_INDEX_URL_FILE` (useful with systemd credentials or container secrets). Don't set
both.

```sh
HILLAB_INDEX_URL=postgresql+psycopg://hillab:PASSWORD@db.lan/hillab
```

```yaml
store:
  pool_size: 10        # connections kept open (PostgreSQL only)
  max_overflow: 20     # more, while busy
  connect_wait: 60s    # how long the daemon waits for the database at start
```

To move from SQLite:

1. Let the queue empty (check with `hillab status`), then stop the daemon.
2. Set `HILLAB_INDEX_URL` (or `HILLAB_INDEX_URL_FILE`) in the daemon's environment.
3. Run `hillab index rebuild`.
4. Start the daemon.

Only one coordinator writes to a database at a time. A second daemon with the same URL refuses
to start; this catches, for example, a restored copy started while the old one still runs. The
daemon holds a session lock on a connection of its own, with TCP keepalives, and checks it every
30 seconds. If the connection or the lock is gone (the database restarted, a link was cut), the
daemon logs that and exits non-zero. systemd restarts it and it takes the lock again, or refuses
to start if another coordinator took it in the meantime.

Connect to PostgreSQL directly or through a session-mode pooler. PgBouncer in transaction mode
isn't supported, because the session lock needs a session that stays open.

### Mirroring records to object storage

The daemon can copy records to an S3-compatible bucket (AWS S3, RustFS, Ceph, Garage, MinIO and
others). The records stay on the coordinator's disk; the bucket is an off-site copy.

```yaml
store:
  mirror:
    url: s3://hillab-records/lab1    # bucket and prefix
    endpoint: https://s3.lan:9000      # leave out for AWS
    region: us-east-1
    path_style: true                   # false: bucket.endpoint addressing
    access_key: env:HILLAB_S3_KEY    # env:NAME or file:/path, never the value
    secret_key: file:/etc/hillab/s3-secret
    ca_file: /etc/hillab/s3-ca.pem   # a private CA, if any
    interval: 1m                       # finished runs
    history_interval: 5m               # station histories and the audit log
    backend: s3                        # the default; or a plug-in's name
```

`backend` picks what the mirror writes to. Only `s3` is built in; a plug-in can add another, and
reads its own settings from `options:` ([writing plug-ins](writing-plugins.md#mirrors)). The
rest of this section describes `s3`.

Every `interval`, the daemon uploads each finished run: every file of it, then its
`MANIFEST.json` last, which lists each file's size and SHA-256. It then marks the run done
locally in `.mirrored.json` in the run's directory. If a run changes later (an override, say),
only what changed goes up again. The new manifest is sent first as `MANIFEST.next.json`, so a
restore still checks out if the upload is cut short. Station histories and the audit log's month
files are uploaded whole when they change.

Secrets, tokens, logins, agents' keys and the configuration are never uploaded. A run waits
while any of its attempts that had secrets hasn't been redacted yet; before the mirror starts,
the daemon redacts whatever a stopped daemon left behind. Deleting a run locally doesn't delete
it from the bucket. Files over 5 GiB are skipped with a warning and listed in the manifest's
`skipped`.

The mirror writes the results tree's id to the bucket prefix (`store-id`) and refuses a prefix
that holds another tree's, so give each coordinator its own prefix. If the bucket is down (a
server or connection error), the sweep stops until the next interval. If the bucket refuses a
particular run (say, a key it won't accept), that run is listed with the reason and the others
carry on.

`hillab store status` (or `GET /store`, admin scope) shows the backend, schema version, store id,
the index's counts and the mirror's state: runs pending, the last success and the last error,
and the runs that failed and why.

To restore from the bucket into a new home, copy `config.yaml` there (it says where the bucket
is), then:

```sh
hillab store pull --home /new/home     # refuses a used home; --merge to add to one
hillab index rebuild --home /new/home
```

Without `--merge`, `store pull` wants a home with no runs, no station histories and no audit log.
A home whose daemon has started even once already has an audit log, so pull into a new home and
start its daemon afterwards, or use `--merge`. A pull never overwrites a file the home already
has. A run is restored only if its manifest is in the bucket, is well formed, and every file
matches it. Other runs are listed as skipped: an upload that never finished, or a damaged object
or manifest. Files the mirror never uploaded (over 5 GiB) are listed per run. The bucket holds
only records and the audit log. Tokens, agents, secrets and logins have to come from a backup.

## Upgrading

Read the [changelog](changelog.md) first for anything that needs a change to `config.yaml`,
plans or inventories. Then take a backup. An upgrade migrates the index forward, and an older
HIL Lab refuses an index a newer one wrote, so the only way back is a restore.

=== "uv"

    ```sh
    hillab backup -o ~/hl-before-upgrade.tgz
    systemctl --user stop hillab          # running jobs finish their teardown
    uv tool upgrade hillab                # then the same on each agent's host
    systemctl --user start hillab
    ```

=== "pip"

    ```sh
    hillab backup -o ~/hl-before-upgrade.tgz
    systemctl --user stop hillab          # running jobs finish their teardown
    pipx upgrade hillab                   # then the same on each agent's host
    systemctl --user start hillab
    ```

With the [system unit](deploying.md#a-system-service), upgrade `/opt/hillab` and restart:

=== "uv"

    ```sh
    sudo "$(command -v uv)" pip install -U --python /opt/hillab/bin/python "hillab[postgres]"
    sudo systemctl restart hillab
    ```

=== "pip"

    ```sh
    sudo /opt/hillab/bin/pip install -U "hillab[postgres]"
    sudo systemctl restart hillab
    ```

With the [container image](deploying.md#the-image), pull the new tag and recreate the container
on the same volume (`docker compose pull && docker compose up -d`). Either way, check
`hillab health --ready` afterwards.

The daemon migrates the index's schema when the new version starts, and so do `hillab run`,
`index rebuild` and other commands that write. Commands that only read (`status`, `history`,
`report`, `store status`, `lab list` and so on) never migrate, because an older daemon may still
be using the index. Run against an index older than themselves, they stop with "the index is
older than this HIL Lab: restart the daemon (or run `hillab index rebuild`) to upgrade it". An
index written by a newer HIL Lab is refused rather than downgraded.

Records carry a `schema_version`. Records written by 0.16 and later are version `2`; HIL Lab
still reads version `1` records ([record formats](record-format.md)).

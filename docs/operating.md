# Operating Jigworks

For whoever runs the daemon: where things live, the configuration, the API and its tokens,
TLS, remote agents, backups and upgrades. Setting up a project is in [adopting](adopting.md),
wiring a bench in the [bench guide](bench-guide.md).

## What runs where

* **The daemon** (`jigworks daemon`) on one machine, the coordinator: it polls repos, queues
  runs, builds, runs host and QEMU tests, schedules hardware jobs on stations, writes results
  and the report, and publishes statuses and chat messages. One per home directory.
* **Stations** are local to the daemon (its inventory) or served by **agents**
  (`jigworks agent`) on bench hosts elsewhere on the network ([remote agents](remote-agent.md)).
* **Clients**: the CLI and `jigworks mcp` on the coordinator use its Unix socket; CI, other
  machines and agents use the TCP API with a token.

## The home directory

`$JIGWORKS_HOME`, else `$XDG_DATA_HOME/jigworks`, else `~/.local/share/jigworks`. Every command
takes `--home`.

| Path | What |
| --- | --- |
| `config.yaml` | The daemon's configuration (below) |
| `results/runs/<run>/` | Run and test records, attachments: **the source of truth** |
| `results/stations/<station>/history.jsonl` | Each station's event history |
| `index.db` | SQLite index of `results/` and `audit/` (or PostgreSQL, below); rebuildable |
| `results/.store-id` | The results tree's id; the index records it and refuses another tree's |
| `artifacts/` | Build artifacts by content hash |
| `work/` | Build directories (the last `build_cache_size` kept), lease and attempt scratch |
| `envs/` | Environments Jigworks built (`zephyr/`, `esp-idf/`), adopted ones (`adopted.json`), locks, and `git/`: bare repositories by project name that built Zephyr workspaces clone from (objects hardlinked), filled from each one built and pruned with them |
| `toolchains/` | Zephyr SDKs by version, ESP-IDF tools (`espressif/`) |
| `report/` | The static report (`report.out` to put it elsewhere) |
| `tokens.json` | API tokens, hashed (0600) |
| `agents/` | Registered agents' stations and keys (0600) |
| `triage.json`, `approvals.json` | Known-issue links; approved untrusted commits |
| `audit/` | The audit log, one JSONL file per month (below) |
| `daemon.sock` | The API's Unix socket (0600); a short path under `/tmp` for long homes |

Station locks live in `$JIGWORKS_LOCK_DIR`, else `/tmp/jigworks-locks-<uid>`, so every Jigworks
process of one user on a host (the daemon, `lab lease`, an agent) shares them.

## `config.yaml`

All keys are optional; [`schemas/config.schema.json`](https://github.com/jigworks-dev/jigworks/blob/main/schemas/config.schema.json) is the full
schema. Secrets can be `env:NAME` to read the environment.

```yaml
schema_version: "1"
inventory: /srv/lab            # the lab inventory (file or directory; relative: to the home); default: none
repos:
  - url: https://github.com/acme/fw.git
    poll_interval: 60s
    plan: jigworks.yaml
    webhook_secret: env:FW_WEBHOOK_SECRET   # push webhooks poll now
    pull_requests: true                     # PR heads too; forks wait for approval
    forge: { token: env:GITHUB_TOKEN }      # statuses per gate and a PR comment
workers: { host: 2, emulated: 2, build: 1 } # concurrent jobs of each kind
health:
  canary_idle: 30m             # canary before a lease on a station idle this long (null: never)
  quarantine_threshold: 0.5    # station-fault rate (EWMA of jobs) above which a station is quarantined
  quarantine_min_jobs: 4
  retry_budget: 2              # station-failure retries per job, on other stations
  requalify_cycles: 3
  reflash_after_job: true      # the canary goes back on after every job and lease
leases: { idle: 30m }          # a lease from another machine ends after this long unused (null: never)
report: { auto: true, url: https://bench.example.com/jigworks, history: 20 }
api: { listen: 127.0.0.1:8780 }
dashboard: { enabled: true }  # the live dashboard at /ui on the API listener
notify:
  - { kind: slack, url: env:SLACK_WEBHOOK }  # also matrix, zulip, ntfy
trust: { untrusted: wait }     # or build: fork PRs build and run host/QEMU tests before approval
build_cache_size: 20
environments: { build: auto, keep_days: 90, min_free_gb: 20 }  # build: off to only use adopted ones
builds: { cpus: 10, memory: 24g }  # limits for Yocto builds on this machine (default: none)
# builds: { accept_licenses: [fsl-eula] }  # licenses you, this machine's owner, accept for builds
```

`builds.accept_licenses` is for licenses a build can't proceed without and a plan must not
accept for whoever runs it ([decision 0012](decisions/0012-linux-stations.md)). The one known
today, `fsl-eula`, is NXP's binary EULA for i.MX firmware (Yocto's `ACCEPT_FSL_EULA`): read it
(`EULA.txt` in meta-freescale) before adding it. A build that needs a license the machine hasn't
accepted is `broken` with `license_not_accepted`; one that had it records
`environment.accepted_licenses`.

The daemon reads `config.yaml` at start; restart it after changes.

## Running the daemon

On Linux, a systemd user unit (in the [bench guide](bench-guide.md#run-the-daemon-as-a-service)),
with secrets in an `EnvironmentFile` (mode 0600) rather than in `config.yaml`. On macOS, see
[macOS](macos.md). `SIGTERM` stops it like Ctrl-C: running jobs finish their station teardown.

A coordinator whose jobs run on workers and stations on agents can run from the container
image or as a hardened system unit instead: see [Deploying a coordinator](deploying.md), which
also covers `/healthz`, `/readyz` and `jigworks health`.

Check on it with `jigworks status`, `jigworks lab list` and the report. A station that keeps
failing is quarantined (and announced, if `notify` is set); `jigworks lab requalify <station>`
returns it once fixed. Requalifying runs the canary `requalify_cycles` times; when every cycle
passes, the station is `ready` and its fault rate starts again from zero.

## The API, tokens and TLS

The Unix socket needs no token: anyone who can open it is the daemon's user. The TCP listener
(`api.listen`) is off until you set it, and a request on it needs a token or a person's
login session ([what answers without one](deploying.md#exposing-the-whole-api)):

```sh
jigworks token create ci -s submit -s read     # the secret is printed once
jigworks token list
jigworks token revoke <id-or-name>
```

| Scope | For |
| --- | --- |
| `read` | Dashboards, `jigworks mcp` reading results |
| `submit` | CI starting runs (only of repos in `config.yaml`) |
| `lab` | Leases, drain, requalify, repro, overrides, approvals |
| `agent` | A bench host's `jigworks agent` |
| `admin` | Everything |

The [API reference](api.md) lists every call and its scope, except the dashboard's pages, the
agents' tunnel and the station proxy, which it points to.

### Labs and who may use them

A lab is an owner boundary ([decision 0014](decisions/0014-labs.md)). In `config.yaml`, give each
lab the projects allowed on its stations, and labels for all of them:

```yaml
labs:
  - id: my-bench                 # the inventory's (and agent's) lab name
    projects: [firmware, demo]   # repos: an entry's name, else its URL's last part
    labels: { region: us-west }
  - id: guest-bench
    projects: public             # the default, as for a lab with no entry
```

A job then goes only to stations in labs that allow its project, and a test may ask for a lab
(`requires: { lab: guest-bench }`) or a lab label (`region: us-west`). A multi-node job's
stations all come from one lab.

Tokens can be restricted to labs and projects:

```sh
jigworks token create guest-admin -s lab -s read --lab guest-bench   # a lab's admin
jigworks token create guest-agent -s agent --lab guest-bench         # its agent
jigworks token create demo-ci -s submit -s read --project demo       # one project's CI
```

* `--lab`: it drains, requalifies, leases and repros only that lab's stations, an agent
  registers stations only there, and it sees only that lab's stations, leases and agents. Of
  other projects' runs it sees just the jobs that ran on its stations (consoles included).
* `--project`: it starts, overrides, approves and sees only that project's runs.
* A token restricted to labs acts for no project unless `--project` is given too. An `admin`
  token can't be restricted. The HTML report is the operator's and isn't filtered.

The listener speaks plain HTTP. Keep it on `127.0.0.1` behind a TLS reverse proxy when anything
reaches it from another host. With Caddy:

```
bench.example.com {
    handle_path /api/* {
        reverse_proxy 127.0.0.1:8780 {
            flush_interval -1          # run events are long polls
        }
    }
    handle_path /jigworks/* {
        root * /home/ci/.local/share/jigworks/report
        file_server
    }
}
```

With nginx, the same with `proxy_pass http://127.0.0.1:8780/;`, `proxy_read_timeout 60s;`
(event polls wait up to 30 s) and `proxy_buffering off;`. Clients then use
`https://bench.example.com/api` as the daemon's URL (`jigworks mcp --url`, agents'
`--coordinator`, CI's `POST /runs`).

Forge webhooks go to `/hooks` (`/api/hooks` behind the proxy above) and need no token: the repo's
`webhook_secret` verifies them.

## Fair share

When several projects share the stations, each gets its turn
([decision 0017](decisions/0017-fair-share-and-production-store.md), section 1). Within a
priority class (`release`, `interactive`, `pr`, `nightly`, `background`), the project that has
used a lab least lately goes first:

* on a free station: of the jobs waiting for it, the higher class first; then a project the
  lab lists in `own_projects`; then the project with the least station time on that lab; then
  the oldest job. A job that needs several stations (a multi-node topology) takes them all at
  once, and only if it would get each of them; a job waits only on the stations it would take
  (not on one it failed on while another matching station can still free up);
* for a free run slot (`daemon --max-runs`): the higher class first; then the project with the
  fewest running runs; then the least station time on all labs; then the oldest run.

A higher class always goes first, and nothing is preempted: a job keeps its station until it
ends. Station time is counted from when a job takes a station until it is free again, a held
station (lease reuse) included; canaries (the one an idle station gets before a job too),
requalification and people's leases count for no one. Runs of a local directory count as the project `(local)`. Past time counts less and less:
after one half-life, half as much. Lease reuse gives way: a station held for a run's next job
goes to another project's waiting job instead, if that one would get it.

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

`jigworks status` shows each queued run's project and a table of shares: weight, station
seconds used (all labs and per lab, after decay), running and queued runs. `GET /status` has
the same under `share`; a token restricted to projects sees only its projects, and a token
restricted to labs only their labs' usage. A job held
back by fair share says why in its run's `waiting` event (`"why": "my-bench/nrf-a goes to
project esp first (fair share)"`).

Usage is kept in memory. At start, the daemon rebuilds it from the index's attempts of the
last 8 half-lives, so a restart doesn't reset it (holds and a multi-station job's other
stations aren't in the index: the restored figure is close, not exact).

Worker slots (`workers:`) are per run and not shared out: fair admission already gives each
project builds and simulations in proportion.

## Remote agents

Each bench host runs `jigworks agent` with an `agent`-scope token. An agent dials out: it keeps
one WebSocket open to the coordinator's API (`/agents/<name>/tunnel`), and the coordinator
reaches the agent through it for flashing, consoles and meters, so a bench host needs no inbound
port and may sit behind NAT ([decision D39](phase3_plan.md#2-decisions-to-make-proposed-defaults)).
A reverse proxy in front of the API must pass WebSockets on (nginx: `proxy_http_version 1.1;`
and the `Upgrade`/`Connection` headers). An agent started with `--advertise` is reached at that
URL instead, the older way, which needs the coordinator to open connections to it. Setup, timing and failure handling are in
[remote agents](remote-agent.md). Agents and the coordinator should run the same Jigworks
version: upgrade them together.

## The report

`report.auto` regenerates the static report in `<home>/report` after every run (or run
`jigworks report`). Its pages:

* **Runs**: each run's jobs, gates, failure categories, size deltas and traces.
* **Tests**: one page per test, variant, target and project over the last `report.history`
  runs: the pass rate, first-try passes, retries and lab (`broken`) results, each station's
  share and median duration, charts of duration and of each measurement, and a table with one
  row per run (when, commit, event, the station of every attempt, diagnoses, measurement
  values, result). The project is the repo's (`repos:`), so two repos whose plans share a name
  get pages of their own.
* **Stations**: state, health and events per station.
* **Timeline**: which station ran what, when, one bar per attempt colored by its result, with
  lanes for builds and host or emulated jobs, over the week up to the newest attempt. Behind a
  station's bars, its states: held for the run's next job (lease reuse), restoring its
  known-good image, suspect, quarantined, drained. Activity splits into sessions at gaps of 30
  minutes (a soak, a nightly), and each lane shows how busy (and how long held) it was: stations
  that sit idle while the builds lane is full mean the builds are the bottleneck.
* **Size trends**: ROM and RAM per build target.

The report is the operator's view: everything, unfiltered. For a soak's tally, a window or one
project's view, use `jigworks history` and `jigworks timeline`, or the API's `/tests` and
`/timeline`, which show each caller only what it may see ([history](history.md)).

## Simulated networks

A `native_sim` test whose topology has an `ip` or `ethernet` medium runs in a network of its
own: a bridge, a TAP per node and the impairments as `tc netem`, inside a user and network
namespace that disappears with the attempt. No host interface is touched and nothing runs as
root. It needs Linux with `nsenter` (util-linux), `ip` and `tc` (iproute2), and the `tun`,
`bridge` and `sch_netem` kernel modules.

Ubuntu (24.04 on) doesn't let unprivileged programs create user namespaces
(`kernel.apparmor_restrict_unprivileged_userns=1`). Instead of lifting that for every program,
install Jigworks' small `jigworks-netns` helper with an AppArmor profile that allows it for that
one file, once per host:

```sh
sudo $(which jigworks) netns install    # /usr/local/libexec/jigworks/jigworks-netns + profile
jigworks netns check                    # as yourself: builds and tears down a test network
```

The helper only creates the namespace and waits; Jigworks builds the network in it. It runs with
`/usr/bin/python3` (3.12 or later), and only the installing user's group may run it. `sudo
jigworks netns uninstall` removes both. Other Linux distributions, which allow unprivileged user
namespaces, need no install: `jigworks netns check` says so. Without either, such tests are
`broken` with `network_setup_failed` and this hint.

## BabbleSim

`bsim` variants (like `native_sim` ones) run on a Linux host only; a run on macOS refuses them.
They need BabbleSim built on the host that runs them, and the daemon (or `jigworks
run`) started with `BSIM_OUT_PATH` pointing at it; Zephyr's `*_bsim` builds need it too, along
with `BSIM_COMPONENTS_PATH`. In a west workspace, add `nrf_hw_models` and the `babblesim_*`
projects (Zephyr's `west.yml` lists them in the `babblesim` group) to the manifest's
`name-allowlist`, enable the group (`group-filter: [+babblesim]`), `west update`, then:

```sh
cd tools/bsim
ln -s components/common/Makefile Makefile
BSIM_OUT_PATH=$PWD BSIM_COMPONENTS_PATH=$PWD/components make everything -j8
```

and set `BSIM_OUT_PATH=<workspace>/tools/bsim` and `BSIM_COMPONENTS_PATH=<workspace>/tools/bsim/components`
in the daemon's environment (for systemd, `Environment=` lines in the unit). A `bsim` attempt
without BabbleSim is `broken` with `sim_setup_failed`.

## The audit log

The daemon records who did what in `<home>/audit/`: approvals, overrides, drains, tokens,
leases, runs started by a person or CI, stations added and quarantined, and its own starts
([decision 0016](decisions/0016-identity-secrets-audit.md), section 6). It's on by default.

* **The files are the truth.** One file per month, `audit-YYYY-MM.jsonl`, one JSON event per
  line (directory 0700, files 0600). Lines are only appended, never changed. The daemon and CLI
  commands that change state with no daemon running take turns with a lock.
* **A hash chain.** Each line's `prev` is the SHA-256 of the line before it; a month's first
  line chains to the last month's last. The daemon checks the end of the log at start and
  records `audit.chain_broken` if it was cut or changed. `jigworks audit verify` walks it all
  and exits 1 where it breaks. This catches an edited or cut log. It can't stop the daemon's
  own Unix user from rewriting all of it; only a copy on another machine does that.
* **Some events are required.** Approvals, overrides, drains, returns and tokens: if their
  event can't be written (a full disk, say), the action isn't taken and the API answers 503
  `audit_unavailable`. Other events are best effort: a failure logs a warning and counts a
  drop in `/status`.
* **Flooding.** Best-effort events are limited per kind and actor to `audit.rate_limit` a
  minute (default 20); the rest become one `audit.suppressed` event with the counts.
* **Retention.** Months whose last event is older than `audit.keep_days` (default 400; 0 keeps
  everything) are deleted at the daemon's start and when a new month begins, and that's
  recorded (`audit.pruned`).
* **Never recorded:** secret values, token and session secrets, cookies, request bodies.

```yaml
audit:
  enabled: true      # false: nothing is written
  keep_days: 400
  rate_limit: 20     # best-effort events per kind and actor, per minute
```

Reading it:

```sh
jigworks audit --since 7d                    # the newest 100, as a table
jigworks audit --kind 'station.*' --lab bench
jigworks audit --actor github:alice --json   # or --jsonl: the lines as written
jigworks audit --run r_01JF...
jigworks audit verify
jigworks audit reconcile --since 30d
```

Filters: `--since` and `--until` (`7d`, `12h` or an ISO time), `--kind` (a kind or a glob),
`--actor` (a name or an id), `--run`, `--station`, `--lab`, `--project`, `--outcome` and
`--limit`. Over the API, `GET /audit` takes the same filters, plus `after=<id>` to continue a
page (`next` in the answer) and `limit` up to 1000; it needs the `admin` scope.

`jigworks audit reconcile` checks the log against the results tree
([decision 0018](decisions/0018-second-lab-and-production-prs.md), section 4). It lists each
mismatch and exits 1 if there is one:

* **Leases.** Every attempt that held a station has a `lease.granted` and a `lease.released`,
  and every job's `lease.granted` has its attempt. They match on the run, the job and the
  attempt (lease events from before 0.16.1 name no attempt: any attempt of the job will do).
* **Approvals and overrides.** Every approved run has a `run.approved` for its commit, before
  its first lease. Every override in a run's record has its `run.overridden`, and the reverse.
* **Stations.** Every drain, return, quarantine and requalify in a station's history has its
  `station.drained`, `station.returned`, `station.quarantined` or `station.requalified`.
* **Secrets.** Every secret an attempt's record says it got has its `secret.delivered`, with
  the same names, and every `secret.delivered` has its attempt.

It reads only files, so it needs no daemon and no index, and it works on a restored backup.
It checks from the log's first event on, or from `--since` if that's later. Months pruned by
`audit.keep_days` can't show anything, so records older than the log aren't missing anything;
the command says where the log starts. Some gaps are explained, not mismatches, and are listed
as notes: a run still running, a run lost by a restore or a rebuild, a daemon that restarted
while a run held a lease, and a run made in-process (`jigworks run` with no daemon) before
those were audited. `--json` gives the same as one document: `checked` (counts by rule),
`mismatches` and `notes` (each with its rule, message and ids), and the window.

The index has an `audit` table over the files, refilled from them before each query, so
rebuilding the index loses nothing. To keep a copy off the machine, copy the directory, for
example `rsync -a <home>/audit/ backup:jigworks-audit/` from a timer: the files are only
appended to, so each copy just adds lines.

## Backups, disk and the index

Back up these; everything else is a cache or derived:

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

`artifacts/`, `work/`, `envs/`, `toolchains/` and `report/` are caches. The index is derived:
after restoring, or if it's ever lost or corrupt, rebuild it with the daemon stopped:

```sh
jigworks index rebuild            # refuses while the daemon runs
jigworks index rebuild --check    # compare the index with the records; changes nothing
```

A rebuild reads `results/` and `audit/`. Stations keep the state their history ends in
(quarantined and drained stay so; health starts over). Runs left queued or running are
finished as `error` ("lost: the coordinator was restored or its index rebuilt while this run
was ..."), since the queue isn't in the records. Logins are kept. `jigworks report
--rebuild-index` does the same before generating the report. A `run.json` or record that
can't be read is skipped and listed, and the rest is rebuilt. A rebuild that stops half way
(a crash, Ctrl-C) leaves a mark in the index: the daemon and `jigworks run` refuse it until
`jigworks index rebuild` finishes. Pointed at another results tree's index, a rebuild also
drops that index's logins.

The index remembers which results tree it belongs to. Pointed at another home's index (a
copied `JIGWORKS_INDEX_URL`, say), the daemon refuses to start: rebuild the index, or point it
at the right database.

`jigworks backup` takes all of it in one archive while the daemon runs, and
`jigworks restore` puts it back into an empty home and index (rebuilding the index itself):
see [Deploying: backups](deploying.md#backups) and [restore](deploying.md#restore), and
practise with the [restore drill](deploying.md#the-restore-drill).

Results are kept until you remove them; a run's directory can be deleted (then rebuild the
index). Builds keep the last `build_cache_size` build directories.

### PostgreSQL

SQLite is the default and needs nothing. For a busier coordinator, or to keep the index on a
database server, use PostgreSQL 16 or newer (`pip install "jigworks[postgres]"`). The URL
holds a password, so it stays out of `config.yaml`: set `JIGWORKS_INDEX_URL`, or put it in a
file and set `JIGWORKS_INDEX_URL_FILE` (systemd credentials, container secrets). Not both.

```sh
JIGWORKS_INDEX_URL=postgresql+psycopg://jigworks:PASSWORD@db.lan/jigworks
```

```yaml
store:
  pool_size: 10        # connections kept open (PostgreSQL only)
  max_overflow: 20     # more, while busy
  connect_wait: 60s    # how long the daemon waits for the database at start
```

One coordinator writes to a database at a time: a second daemon with the same URL (a restored
copy while the old one still runs, say) refuses to start. The daemon holds a session lock on a
connection of its own, with TCP keepalives, and checks it every 30 seconds; if the connection
or the lock is gone (the database restarted, a link cut), it logs that and stops with a non-zero
exit, so systemd restarts it and it takes the lock again (or refuses, if another coordinator
took it meanwhile). Connect to PostgreSQL directly or through a session-mode pooler: PgBouncer in
transaction mode isn't supported, since a session lock needs a session that stays. To move from
SQLite:

1. Let the queue empty (`jigworks status`), then stop the daemon.
2. Set `JIGWORKS_INDEX_URL` (or `_FILE`) in the daemon's environment.
3. `jigworks index rebuild`.
4. Start the daemon.

The daemon migrates the index's schema when the new version starts (as do `jigworks run`,
`index rebuild` and other commands that write). Commands that only read (`status`, `history`,
`report`, `store status`, `lab list`...) never migrate: against an index older than they are
they stop with "the index is older than this Jigworks: restart the daemon (or run `jigworks
index rebuild`) to upgrade it", since an older daemon may still be using it. An index written
by a newer Jigworks is refused rather than downgraded.

### Mirroring records to object storage

The daemon can copy records to an S3-compatible bucket (AWS S3, RustFS, Ceph, Garage, MinIO...). The
records stay on the coordinator's disk; the bucket is an off-site copy.

```yaml
store:
  mirror:
    url: s3://jigworks-records/lab1    # bucket and prefix
    endpoint: https://s3.lan:9000      # leave out for AWS
    region: us-east-1
    path_style: true                   # false: bucket.endpoint addressing
    access_key: env:JIGWORKS_S3_KEY    # env:NAME or file:/path, never the value
    secret_key: file:/etc/jigworks/s3-secret
    ca_file: /etc/jigworks/s3-ca.pem   # a private CA, if any
    interval: 1m                       # finished runs
    history_interval: 5m               # station histories and the audit log
```

Every `interval` the daemon uploads each finished run, every file of it, then its
`MANIFEST.json` (each file's size and SHA-256) last, and marks it done locally
(`.mirrored.json` in the run's directory). A run changed later (an override) goes up again,
only what changed, its new manifest sent first as `MANIFEST.next.json` so a restore still
checks out if the upload is cut short. Station histories and the audit log's month files are
uploaded whole when they change. Secrets, tokens, logins, agents' keys and the configuration
are never uploaded, and a run waits while one of its attempts that had secrets isn't redacted
yet (the daemon redacts what a stopped daemon left before the mirror starts). Deleting a run
locally doesn't delete it from the bucket. Files over 5 GiB are skipped (with a warning) and
listed in the manifest's `skipped`.

The mirror writes the results tree's id to the bucket prefix (`store-id`) and refuses a prefix
that holds another tree's: give each coordinator a prefix of its own. A bucket that's down
(a server or connection error) stops a sweep until the next interval; a run the bucket refuses
(say, a key it won't take) is listed with the reason and the others go on.

`jigworks store status` (or `GET /store`, admin) shows the backend, schema version, store id,
the index's counts and the mirror's state: runs pending, the last success and the last error
(and the runs that failed, with why, from the daemon).

To restore from the bucket into a new home, copy `config.yaml` there (it says where the bucket
is), then:

```sh
jigworks store pull --home /new/home     # refuses a used home; --merge to add to one
jigworks index rebuild --home /new/home
```

Without `--merge`, `store pull` wants a home with no runs, no station histories and no audit
log; a home whose daemon has started once already has an audit log, so pull into a new home
(and start its daemon after), or use `--merge`. A pull never overwrites a file the home has.
A run is restored only if its manifest is in the bucket, is well formed, and every file matches
it; others are listed as skipped (an upload that never finished, a damaged object or manifest).
Files the mirror never uploaded (over 5 GiB) are listed per run. The bucket holds records and
the audit log only: tokens, agents, secrets and logins come from a backup.

## Upgrading

Take a backup first (`jigworks backup`): an upgrade migrates the index forward, and an older
Jigworks refuses an index a newer one wrote, so going back means restoring.

```sh
jigworks backup -o ~/jw-before-upgrade.tgz
systemctl --user stop jigworks          # running jobs finish their teardown
pip install -U "jigworks[hardware]"     # in the daemon's environment; then each agent's
systemctl --user start jigworks
```

With the [system unit](deploying.md#a-system-service), `sudo /opt/jigworks/bin/pip install -U
"jigworks[postgres]"` and `sudo systemctl restart jigworks`. With the
[image](deploying.md#the-image), pull the new tag and recreate the container on the same
volume (`docker compose pull && docker compose up -d`). Then check `jigworks health --ready`.

Read the [changelog](changelog.md) first for anything that needs a change to `config.yaml`,
plans or inventories. Records carry a `schema_version`: `2` after 0.16 ([record formats](record-format.md)); `1`
records are still read.

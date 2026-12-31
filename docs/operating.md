---
description: Day-to-day work for whoever runs a HIL Lab coordinator, including repositories, the home directory, API tokens, TLS and upgrades.
---

# Running a lab

This page is for whoever runs the coordinator's daemon. It covers getting a repo to run on every
push, the day-to-day work, the home directory, tokens and upgrades. To wire up a bench, start
with [building a bench](bench-guide.md). Other topics have pages of their own:

- [Deploying a coordinator](deploying.md): the container image, a hardened system unit, HTTPS.
- [Labs and fair share](labs.md): who may use which stations, and how projects share them.
- [Storage and backups](storage.md): backups, restores, the index, PostgreSQL and the mirror.
- [The audit log](audit-log.md): who did what.
- [Config format](config-format.md): every key of `config.yaml`.

## What runs where {#what-runs-where}

The daemon, `hil daemon` (`hil` is an alias for `hillab`), runs on one machine, the coordinator. It
polls your repos, queues runs, builds, runs host and QEMU tests, schedules hardware jobs on
stations, writes the results and the report, and posts commit statuses and chat messages. There is
one daemon per home directory.

Stations are either local to the daemon (listed in its inventory) or served by an agent,
`hil agent`, on a bench host elsewhere on the network. Workers, `hil worker`, can take
test code, simulations and builds off the coordinator. Both are covered in
[remote stations and workers](remote-agent.md).

The CLI and `hil mcp` on the coordinator talk to the daemon over its Unix socket. CI, other
machines, agents and workers use the TCP API with a token.

<figure class="diagram">
--8<-- "docs/diagrams/what-runs-where.html"
</figure>

## Make a repo run continuously

First get the repo passing `hil run` on the bench host. The [quickstart](quickstart.md) and
[Add your first board](first-board.md) walk through it, [A bench on your desk](desk-bench.md) builds the
bench, and [building a bench](bench-guide.md) sets up the host, the boards and USB power
switching. Then list the repo under `repos:` in `<home>/config.yaml` and start `hil daemon`.
The daemon polls the repo, so it needs no inbound access.

A few more lines of `config.yaml` connect it to the rest of your tools:

* `forge:` posts a commit status per gate and a PR comment on GitHub, GitLab or Forgejo/Gitea.
  Give it a fine-grained token with write access to commit statuses and pull requests on that one
  repo ([forge tokens](security.md#forge-tokens-and-chat-webhooks)).
* `notify:` sends failures on main, fixes and quarantines to a Slack, Matrix, Zulip or ntfy room.
  A room can ask for more: every run's outcome, or stations going suspect or drained
  ([chat rooms](#chat-rooms)).
* The coordinator serves the report at `/report` on its API listener. When `auth.public_url` is
  set, statuses and messages link each run there without further setup. If you publish the
  report somewhere else, set `report.url` to that address ([the report](#the-report)).
* `api.listen` and a token from `hil token create` let your CI start runs
  ([running from your CI](ci-submit.md)).

```yaml
repos:
  - url: https://github.com/acme/fw.git
    forge: { token: env:GITHUB_TOKEN }
notify:
  - { kind: slack, url: env:SLACK_WEBHOOK }
report: { url: https://ci.example.com/report }
api: { listen: 127.0.0.1:8470 }
```

A plug-in can add other forges and chat services
([writing plug-ins](writing-plugins.md#backends)). `forge.kind` and `notify[].kind` must name one
that is installed. Otherwise `config.yaml` doesn't load, and the error lists the installed kinds.

### Run the daemon as a service

On Linux, run it as a systemd user unit, like the one in
[building a bench](bench-guide.md#run-the-daemon-as-a-service). Keep secrets in an
`EnvironmentFile` with mode 0600 instead of in `config.yaml`. On macOS, see [macOS](macos.md). `SIGTERM` stops the daemon the same way Ctrl-C does: running jobs
finish their station teardown first.

If your jobs run on workers and your stations on agents, the coordinator can run from the
container image or as a hardened system unit instead. [Deploying a coordinator](deploying.md)
covers both, along with the health checks `/healthz`, `/readyz` and `hil health`.

## Day to day

`hil status`, `hil lab list`, the [dashboard](dashboard.md) and the report show what the
daemon is doing.

A run ends `failed` when the code or the test is wrong, and `incomplete` when the lab is: a
broken board, a flaky cable. An incomplete run stays pending on the forge. It never shows green.
A test that no station in the inventory can run ends `broken` with the diagnosis `unschedulable`,
which says what it needs. The rest of the run goes on, and a gate that covers the test keeps the
run `incomplete`.

When the lab blocks a run you need merged, `hil override <run-id> --reason "..."` publishes
it as a success under your name. HIL Lab allows it only when every failed or broken job has
station diagnoses alone. It refuses if a job has a code or test diagnosis or none at all, if a
job was cancelled, or if a ROM or RAM gate failed.

To mark a known problem, run `hil triage link <diagnosis-code-or-test> <issue-url>`. Reports
and PR comments then show the link next to matching failures.

`hil repro <job-id>` rebuilds a failed job's commit and reruns it on the same station. It
tells you whether the outcome repeated and whether the toolchain has changed since. A simulated
job reruns with its original seed
([replay a run from its seed](simulation.md#replay-a-run-from-its-seed)).

Before you unplug anything on the bench, run `hil lab drain <station>`. The station finishes
its current job first. `hil lab lease <station>` gives you a Python shell with the board's
handle, and the scheduler stays off the station until you're done. From another machine, see
[working from your laptop](remote-access.md).

`hil mcp` gives an AI assistant, such as Claude Code or an IDE assistant, tools to start runs,
wait for them, read records and logs, and drive a leased board ([AI tools](ai-tools.md#mcp-server)).

With `pull_requests: true` on the repo and an `events.pr` in the plan, pull requests run too. A
PR from a fork, opened by someone without write access, waits until you comment
`/hillab approve <sha>`. Read [security](security.md) before you turn this on.

### Quarantine and requalify

A station that keeps failing is quarantined, and the daemon announces it if `notify` is set. Fix
the station, then run `hil lab requalify <station>`. Requalifying runs the canary
`health.requalify_cycles` times (3 by default). When every cycle passes, the station is `ready`
again and its fault rate starts over from zero. [Station states](inventory-format.md#station-states)
says what moves a station between states.

### Shared equipment

When a hub or a power plug that several stations share is at fault, it's quarantined instead
of its boards (see [shared equipment](concepts.md#shared-equipment)). `hil daemon status`
lists the equipment that isn't ready and the stations behind it (on hold only when the piece is
quarantined or drained; a `suspect` piece's stations still take jobs), and the daemon sends
one `equipment_quarantined` message to rooms that listen for it or for `quarantined`.

A quarantined hub or hub port usually comes back by itself on Linux and macOS: replug the hub (or
its upstream cable), and once it enumerates again the daemon checks it and runs a canary on one
station per port behind it. A Shelly plug comes back the same way once it answers again. A piece
you drained needs a command, and so does one that doesn't come back. To requalify a piece by hand,
or to take it out for maintenance:

```sh
hil lab equipment                           # the tree, with ids
hil lab requalify bench-pi/hub:1-1.2        # its check, then a canary per port
hil lab drain bench-pi/hub:1-1.2 --reason "rewiring"
hil lab undrain bench-pi/hub:1-1.2
```

`health.equipment_min_stations` (2) and `health.equipment_window` (`10m`) set when the same
fault on several stations is charged to what they share; 0 stations turns that off. The report
has an Equipment page with each piece's faults and the stations behind it.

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
| `equipment_quarantined` | A hub, hub port or power plug was quarantined, with the stations behind it. A room listening for `quarantined` gets it too |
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

With `report.auto`, the default, the daemon regenerates the static report in `<home>/report`
after every run. You can also run `hil report` yourself. It has these pages:

* Overview, the front page: charts and lists over the last `report.history` runs
  ([overview](#report-overview)).
* Runs: every run, with filters, and a page for each run ([runs](#report-runs)).
* Tests: every test series in one list you can filter, and a page for each series
  ([tests](#report-tests)).
* Cases: a page for each case inside a test series ([cases](#report-cases)).
* Stations: state, health and events per station.
* Equipment: the shared equipment the agents and the coordinator report, such as USB hubs,
  their ports and network power plugs ([shared equipment](#shared-equipment)). The list puts
  what's quarantined, drained or suspect first, with the stations behind each piece and its
  fault count. Each piece's page has its state, the stations behind it, the pieces behind it (a
  hub's ports) and its events.
* Timeline: which station ran what and when, over the week up to the newest attempt. Each
  attempt is a bar coloured by its result, with extra lanes for builds and for host or emulated
  jobs. Behind a station's bars you see its states: kept for the run's next job (lease reuse),
  restoring its known-good image, suspect, quarantined, drained. Activity splits into sessions
  wherever there's a gap of 30 minutes, such as a soak or a nightly, and each lane shows how
  busy it was and how long it was kept. If the stations sit idle while the builds lane is full,
  the builds are the bottleneck.
* Size trends: ROM and RAM per build target.

The report is one folder. Its pages link copies of the console logs, attachments, traces and
repro scripts they show, kept under `files/` in the same folder, so the report opens from disk
and still works after you copy or move it. Each rebuild copies only what changed and removes
files that no page links to any more. `hil report --project fw-app` builds a report of one
project's runs only: its overview, runs, tests, timeline and size trends. It has no Stations
or Equipment pages, which belong to the whole lab, and its overview has no stations list.

The whole report is the operator's view, and it shows everything, unfiltered. For a soak's
tally, a time window or a view limited to what each caller may see, use `hil history` and
`hil timeline`, or the API's `/tests` and `/timeline` ([history](history.md)). The live
[dashboard](dashboard.md) is served from the API listener.

For CI systems that read JUnit XML, `hil report --format junit` writes one run's results in
that format ([JUnit XML](ci-submit.md#junit)).

#### Overview {#report-overview}

The front page covers the last `report.history` runs:

* The newest run of each project and branch.
* The newest run's jobs by status, and the status counts of each run. Runs on the branches your
  chat rooms watch (`notify[].branches`, or `main` and `master` if no room lists any) are
  counted apart from runs on other refs.
* "Failures by cause": diagnosis codes ranked by the jobs they hit, each with its count per run
  and the known-issue link `hil triage link` gave it, if any.
* The tests that failed after passing in their previous run, the most flaky tests, and the
  stations that went suspect or quarantined for a reason of their own, such as a failed canary
  or a job's station diagnosis.
* Agents that were away. While an agent is unreachable or stopping, every station it serves is
  suspect until the agent is back and the station's canary passes. A coordinator restart does
  this to every agent's stations at once. Those stations aren't listed under stations. The
  Agents list counts each outage once, and shows when the agent was last away and how many of
  its stations went suspect. It appears only when there were outages.
* Job durations, retries and flaky jobs per run, and failed and broken jobs by their `severity`
  and `owner` labels. The histogram of job durations shows the newest run. If that run has
  fewer than three timed jobs outside emulation, such as a small imported run, the histogram
  shows the newest run that has three or more and names it.

Every chart has its numbers in a table under it, and says what each mark stands for when you
point at it or move to it with the keyboard. Status counts include every test job, emulated
and imported ones too. Durations, retries and flaky counts leave out jobs that ran under
emulation, as the test pages do, because emulation's timing isn't the board's. Imported jobs
count in both. They ran on no station, so they add nothing to the stations list.

#### Runs {#report-runs}

The runs list, `runs.html`, has every run and filters for project, ref and event. Each run's
page has its jobs, gates, failure categories, size deltas, traces and a chart of its job
durations. A run that came from a CI job links back to that job. Under the counts, a folded
"Built and ran with" section lists the commit, toolchain, SDK environments, tools, west
manifest, and the stations and agents the run used. An imported run's page has "Failures by
message" instead of "Failures by cause" ([importing results](import-results.md)).

#### Tests {#report-tests}

The Tests page lists every test series, grouped by project, plan and test, with a row per
variant and target. A row shows the latest result, the history, the pass rate, whether the
series is flaky, muted or imported, and its `owner` and `severity` labels. Each group counts
its rows by result (`failed`, `broken`, `passed`, `skipped`), and failing and broken rows come
first. You can filter by result, flaky, muted, owner and severity, search by name, or group by
target to see what's wrong on one board. The filters are kept in the page's URL, so a link
opens the same view.

Each series also has a page over the last `report.history` runs: the pass rate, first-try
passes, retries and lab (`broken`) results, each station's share and median duration, charts of
the duration, of each measurement and of the flaky rate by week, and a table with one row per
run (when, commit, event, the station of every attempt, diagnoses, measurement values, result).
The project comes from the repo (`repos:`), so two repos whose plans share a name get separate
pages.

#### Cases {#report-cases}

A case is one test inside a series: a pytest test, a Twister case, a subtest. Its page has its
history strip, pass rate, flaky count, a chart of its durations, the last messages it failed
with, the console log from while it ran, and every run that ran it. The test page's Cases
table links each case to its page and gives it its own history strip.

A series of up to 100 cases has a page for each. In a bigger series, only the cases that
failed, broke, were flaky, passed only on a retry or changed status in the window get a page;
the rest are only in the Cases table.

#### Logs and attachments {#report-evidence}

Test and case pages show their evidence inline:

* A console log shows its last 200 lines, folded until you open it, with a link to the whole
  file. If the runner records when each case started and ended, as the pytest runner does with
  one phase per test, a case page shows only the log lines stamped while that case ran.
  Twister and other runners record no times per case, so their case pages show the end of the
  attempt's log and say so.
* PNG, JPEG and SVG attachments appear as images. An SVG is always loaded as an image, never
  put into the page as markup, so a script inside it doesn't run.
* Text attachments under 64 KiB open in place. Anything else is a link.
* Phases inside subtests are indented under them, and each subtest shows its total time.

All of it is read from the copies under `files/`, which have HIL Lab's tokens removed.

#### Publishing the report {#publish-the-report}

The coordinator serves the report it builds at `/report` on its API listener (`api.listen`), for
example `https://ci.example.com/report/`. The whole report shows every project, so opening it
needs a login with the admin role, or a token with the `read` scope that isn't limited to some
labs or projects. A browser sends a login's session cookie. A token pasted into
[the dashboard](dashboard.md#report) is traded for a 15-minute cookie that opens `/report`
and nothing else. A token limited with `--project` gets a 403 there, but it can still download its
project's report:

```sh
hil report --url https://ci.example.com --project fw-app --out site/
```

This writes one project's report into `site/`, ready to publish anywhere: upload it as a CI
artifact, put it on any static web server, or publish it to GitHub Pages
([an example workflow](ci-submit.md#publish-the-report)). Without `--project` you get the whole
report, which needs a token that may read everything. The command takes its credential from
`HILLAB_TOKEN`, or from `hil login`, as `hil submit` does.

Anyone who can reach a published report can read it, including the console logs and the files
your tests attach. Before a job's logs and files are saved, HIL Lab removes the secrets it gave
that job, and when the report copies a file it also removes HIL Lab's own API and session
tokens. It can't know what else in a log is private: serial numbers, internal hostnames, a key
printed by a debug build. Publish one project's report rather than the whole lab's, and read a
few of its logs before you make it public.

## The home directory

The home is `$HILLAB_HOME`, else `$XDG_DATA_HOME/hillab`, else `~/.local/share/hillab`. Every
command takes `--home`.

| Path | What |
| --- | --- |
| `config.yaml` | The daemon's configuration ([config format](config-format.md)) |
| `results/runs/<run>/` | Run and test records and their attachments. This is the source of truth. |
| `results/stations/<station>/history.jsonl` | Each station's event history |
| `index.db` | SQLite index of `results/` and `audit/`, or PostgreSQL ([PostgreSQL](storage.md#postgresql)). It can always be rebuilt. |
| `results/.store-id` | The results tree's id. The index records it and refuses another tree's. |
| `artifacts/` | Build artifacts, by content hash. [Old ones are removed](storage.md#old-build-artifacts) |
| `work/` | Build directories (the last `build_cache_size` are kept), plus lease and attempt scratch space |
| `envs/` | Environments HIL Lab built (`zephyr/`, `esp-idf/`), adopted ones (`adopted.json`), locks, and `git/`. `git/` holds bare repositories by project name; built Zephyr workspaces clone from them with hardlinked objects, and they're pruned along with the workspaces. |
| `toolchains/` | Zephyr SDKs by version and ESP-IDF tools (`espressif/`) |
| `report/` | The static report. Set `report.out` to put it elsewhere. |
| `tokens.json` | API tokens, hashed (mode 0600) |
| `agents/` | Registered agents' stations and keys (mode 0600) |
| `triage.json`, `approvals.json` | Known-issue links, and approved untrusted commits |
| `auth/` | People's roles, suspensions and invitations (`access.json`), and names pinned to their provider ids (`pins.json`) |
| `secrets/` | The secret store's values and bindings ([secrets](secrets.md#in-the-secret-store)) |
| `audit/` | The audit log, one JSONL file per month ([the audit log](audit-log.md)) |
| `daemon.sock` | The API's Unix socket (mode 0600). For long home paths it's a short path under `/tmp`. |

[What to keep](storage.md#backups-disk-and-the-index) says which of these a backup needs.

Station locks live in `$HILLAB_LOCK_DIR`, else `/tmp/hillab-locks-<uid>`. That way every HIL Lab
process run by one user on a host (the daemon, `lab lease`, an agent) shares them.

## Configuration {#configyaml}

The daemon reads `<home>/config.yaml` when it starts, so restart it after you change the file.
Every key is optional, and any secret can be written as `env:NAME` to read it from the
environment. [Config format](config-format.md) lists every section and key, with its default and
the page that explains it.

### Accepting build licenses

Some builds can't proceed without accepting a license, and a plan must not accept one on behalf
of whoever runs it. `builds.accept_licenses` is where the machine's owner accepts it instead.
The one such license is `fsl-eula`, NXP's binary EULA for i.MX firmware (Yocto's
`ACCEPT_FSL_EULA`). Read it (`EULA.txt` in meta-freescale) before you add it. A build that needs
a license this machine hasn't accepted is `broken` with `license_not_accepted`. A build that
used one records it in `environment.accepted_licenses`.

## The API, tokens and TLS {#the-api-tokens-and-tls}

The Unix socket needs no token: anyone who can open it is already the daemon's user. The TCP
listener (`api.listen`) is off until you set it. Every request to it needs a token or a person's
login session; [deploying](deploying.md#exposing-the-whole-api) lists the few routes that
answer without one.

```sh
hil token create ci --scope submit --scope read      # the secret is printed once
hil token create alice --scope read --expires 90d    # stops working after 90 days
hil token list                                       # who made each, when it expires, last use
hil token revoke <id-or-name>
```

Admins can do the same on the dashboard's [Admin page](dashboard.md#api-tokens) or
[over the API](api.md#api-tokens). People who log in can make
[personal tokens](identity.md#personal-tokens), which never do more than their owner may.

Tokens are stored hashed in `<home>/tokens.json`. Each has one or more scopes:

| Scope | For |
| --- | --- |
| `read` | Runs, jobs, records, consoles, stations, leases, history and status: dashboards, and `hil mcp` reading results |
| `submit` | CI starting runs (only of repos in `config.yaml`) and cancelling them |
| `lab` | Leases, drain, requalify, repro, overrides, approvals |
| `agent` | A bench host's `hil agent` registering its stations, or a `hil worker` |
| `admin` | Everything, including the audit log, secrets, the store and shutting the daemon down |

`--lab` restricts a token to one lab's stations, and `--project` to one project's runs
([labs and fair share](labs.md#who-may-use-a-lab)). The [API reference](api.md) lists every call
and the scope it needs. People can log in through GitHub, Google, Microsoft Entra ID or another
OpenID Connect provider instead of using tokens, and get roles rather than scopes
([logging in and roles](identity.md)).

A token never expires unless you pass `--expires` with a time such as `90d` or `12h`. Once it
expires, requests using it get a 401 that says so. It stays in the list, marked `EXPIRED`, until
you revoke it. When the daemon starts, it logs a warning for each token that has expired or will
within 14 days.

A token with the `admin` scope can make other tokens over the API. They can't do more than the token
that made them or expire later, and revoking that token revokes them too.
`hil token revoke <id> --dry-run` lists everything that would go. If that's more than one token, the
command also asks first in a terminal, unless you pass `--yes`. A script isn't asked.

Run `hil token create` and `hil token revoke` as the daemon's own user. As root they refuse, because
the daemon couldn't read the file afterwards.

The listener speaks plain HTTP. When anything reaches it from another host, keep it on
`127.0.0.1` and put a TLS reverse proxy in front, mounted at the root of its own name.
[HTTPS and webhooks](deploying.md#https-and-webhooks) has the Caddy and nginx configurations,
and how to expose only `/hooks` to a forge on the internet. Clients then use the proxy's address
as the daemon's URL: `hil mcp --url`, agents' `--coordinator`, and CI's `hil submit`.

### Remote agents and workers

Each bench host runs `hil agent` with an `agent`-scope token. The agent dials out: it keeps
one WebSocket open to the coordinator's API, and the coordinator reaches it through that for
flashing, consoles and meters. A bench host therefore needs no inbound port and can sit behind
NAT.

Run the same HIL Lab version on the coordinator, its agents and its workers, and upgrade them
together. Setup, timing and failure handling are in [remote stations and workers](remote-agent.md).

## Labs and fair share

A lab is an ownership boundary: `labs:` in `config.yaml` says which projects may use each lab's
stations, and fair share decides whose job goes first when projects wait for the same stations.
See [labs and fair share](labs.md).

## Simulation hosts

`native_sim` tests on a simulated IP network need a one-time helper install on Ubuntu, and
BabbleSim needs building on the host that runs it, unless the tests run in a container.
[Where simulations run](simulation.md#where-simulations-run) has the steps.

## The audit log

The daemon records who did what (approvals, overrides, drains, tokens, leases, secrets) in
`<home>/audit/`, a hash-chained log you can verify and check against the results. See
[the audit log](audit-log.md).

## Backups and the index

`hil backup` takes what the home must keep while the daemon runs, and `hil restore` puts
it back. The index can always be rebuilt from the records, and can live in PostgreSQL. See
[storage and backups](storage.md).

## Upgrading

Read the [changelog](changelog.md) first for anything that needs a change to `config.yaml`,
plans or inventories. Then take a backup. An upgrade migrates the index forward, and an older
HIL Lab refuses an index a newer one wrote, so the only way back is a restore.

=== "uv"

    ```sh
    hil backup -o ~/hl-before-upgrade.tgz
    systemctl --user stop hillab          # running jobs finish their teardown
    uv tool upgrade hillab                # then the same on each agent and worker
    systemctl --user start hillab
    ```

=== "pip"

    ```sh
    hil backup -o ~/hl-before-upgrade.tgz
    systemctl --user stop hillab          # running jobs finish their teardown
    pipx upgrade hillab                   # then the same on each agent and worker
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
`hil health --ready` afterwards.

The daemon migrates the index's schema when the new version starts, and so do `hil run`,
`index rebuild` and other commands that write. Commands that only read (`status`, `history`,
`report`, `store status`, `lab list` and so on) never migrate, because an older daemon may still
be using the index. Run against an index older than themselves, they stop with "the index is
older than this HIL Lab: restart the daemon (or run `hil index rebuild`) to upgrade it". An
index written by a newer HIL Lab is refused rather than downgraded.

Records carry a `schema_version`. New records are version `2`, and HIL Lab still reads version `1`
([record formats](record-format.md)).

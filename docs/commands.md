---
description: Every HIL Lab command, grouped by task, with the exit codes and JSON output that scripts can rely on.
---

# Commands

Every command is `hil <command>`, where `hil` is an alias for `hillab`: the two run the same CLI.
Run any command with `--help` for its full options.

Commands that report results take `--json` and print a versioned envelope
(`{"schema": "hillab.cli.<cmd>/1", ...}`) that scripts can rely on. Commands that read or
write results take `--home`, which defaults to `$HILLAB_HOME` or `~/.local/share/hillab`.

## Set up a project

| Command | What it does |
| --- | --- |
| `hil init [--board B] [--chip C]` | Scaffolds a plan, a sample test and an inventory, filled in from the boards it finds on USB |
| `hil init --emulated` | Scaffolds a Zephyr or an ESP-IDF project with no board: a plan and a sample test that runs in QEMU, no inventory |
| `hil check [--event E]` | Validates the plan and prints the job graph |

## Run tests

| Command | What it does |
| --- | --- |
| `hil run [--event E] [--only KIND] [--test T] [--variant V] [--target X] [--station S]` | Runs the plan now, or through the daemon if one is running. See [exit codes](#hillab-run) |
| `hil submit --url URL [--test T] [--only KIND] [--junit PATH] ...` | From a CI job: starts a run on a coordinator and waits for its gates. `--junit` writes its results as JUnit XML. See [running from your CI](ci-submit.md) and [exit codes](#hillab-submit) |
| `hil import junit FILE... --plan P --target T [--run-key K] [--close] [--url URL]` | Imports JUnit XML that your own CI produced into a run, for history, flaky detection, the report and a gate. See [bring results from your CI](import-results.md) and [exit codes](import-results.md#exit-codes) |
| `hil enqueue [repo] [ref] [--event E] [--plan-root DIR]` | Queues a run on the daemon, of a repo's ref or of a plan directory on its host |
| `hil status [run-id]` | Shows the queue, stations and recent runs, or one run |
| `hil logs <job-id> [-f]` | Shows a job's console and runner logs |
| `hil repro <job-id> [--station S]` | Rebuilds a job's commit, reruns it on the same station, and compares the outcome, toolchain and environment |
| `hil report [--out DIR] [--project P] [--open]` | Generates the static HTML report, or a report of one project's runs only. `--open` opens it in your browser |
| `hil report --url URL [--project P] [--out DIR]` | Downloads the HTML report from a coordinator into `DIR` (default `./report`), to publish elsewhere. See [publishing the report](operating.md#publish-the-report) |
| `hil report --format junit [--run R] [--out DIR] [--url URL]` | Writes one run's results as JUnit XML for CI, from this machine's results or a coordinator's. See [JUnit XML for CI](ci-submit.md#junit) |

## Read results

| Command | What it does |
| --- | --- |
| `hil history [TEST] [--case PATH] [--since 7d] [--failures] [--runs FILE] [--url URL]` | Tests' results across runs, per project: pass rates, retries, durations, and a soak's failures. `--case` follows one case of a suite. See [history](history.md) |
| `hil explain <job-id> [--attempt N] [--lines N] [--url URL]` | The evidence behind a job that didn't pass: what failed, the console around it, the last pass and what changed since. See [explain a job](history.md#explain-a-job) |
| `hil timeline [--since 24h] [--lab L] [--url URL]` | How stations were used over time: busy and held share, states and attempts |
| `hil events [--url URL]` | The lab's changes as they happen, one JSON line each. The [dashboard](dashboard.md) uses the same stream |
| `hil triage link \| unlink \| list` | Shows a known issue next to failures that match a diagnosis code or test. The failures still count |
| `hil override <run-id> --reason R` | Publishes a run the lab blocked as passed. Only allowed when every failure has a station diagnosis |

## Work with the lab

| Command | What it does |
| --- | --- |
| `hil lab list \| show \| check \| requalify` | Lists stations, shows one, runs self-checks, or requalifies a quarantined station |
| `hil lab drain \| undrain <station>` | Takes a station out of scheduling once its current job finishes, or puts it back |
| `hil lab equipment` | Shows the shared equipment (hubs, hub ports, power plugs) and the stations behind each piece. See [shared equipment](concepts.md#shared-equipment) |
| `hil lab show \| requalify \| drain \| undrain <piece>` | The same commands with an equipment id, such as `bench-pi/hub:1-1.2`, act on that piece: `show` prints its state and history, and requalifying runs its check, then a canary on one station per hub port behind it. `requalify`, `drain` and `undrain` need the daemon |
| `hil lab forget <station>` | Forgets a station that's no longer in the inventory, so the station list and the report stop showing it |
| `hil lab lease <station\|labels> [--for 30m] [--hold] [--url URL]` | Leases a station and opens a Python shell with its handle, or holds it (`--hold`) for the commands below. With `--url`, leases a coordinator's station from your laptop. See [working from your laptop](remote-access.md) |
| `hil lab power\|reset\|console <station>` | Drives a leased station from any terminal: `power on\|off\|cycle`, or a console (press Ctrl-] to leave) |
| `hil lab flash <station> <image>` | Flashes an image to a station you hold a lease on |
| `hil lab forward <station> 2222:22` | Forwards a local port to a port on the station's device |
| `hil agent -i lab/ --coordinator URL` | Serves this host's stations to a coordinator. See [remote stations](remote-agent.md) |
| `hil agent adopt NAME --token TOKEN` / `disown NAME` | On the coordinator: binds an agent's name to the token allowed to register it, or releases it |
| `hil netns install \| uninstall \| check` | Installs the helper behind simulated IP networks for `native_sim` topologies (needs sudo) |

## See what's installed

| Command | What it does |
| --- | --- |
| `hil extensions [--home H]` | Lists every extension installed here: drivers, runners, providers, build systems, plug-ins, kinds and backends. Each shows its API version and the package it comes from. Plug-ins show whether the home's `config.yaml` makes them active, and anything that didn't load is listed with the reason. See [seeing what is installed](extending.md#seeing-what-is-installed) |
| `hil lab drivers` | Lists the drivers only, by slot, with their maturity and package, and any that didn't load |

`hil lab drivers` shows the same drivers as `hil extensions`, without the API version. Use
`hil extensions` to check a new package of any kind.

## Run the coordinator

| Command | What it does |
| --- | --- |
| `hil daemon` | Runs the queue, scheduler, repo poller, health checks and the local API |
| `hil health [--ready] [--url URL]` | Exits 0 if the daemon is healthy, or ready. For probes and containers |
| `hil token create \| list \| revoke [--url URL]` | Manages API tokens for the daemon's TCP listener. With `--url`, your own [personal tokens](identity.md#personal-tokens) on that coordinator. `revoke` takes `--dry-run` and `--yes` |
| `hil githook [--install BARE_REPO]` | Prints or installs a `post-receive` hook that queues pushes |
| `hil env show \| list \| diff A B \| adopt PATH \| forget PATH \| prune` | Manages build environments: what a project's builds resolve to on this machine, what changed between two (by key or run id), registering an existing workspace or forgetting it, and deleting built ones unused for 90 days (`environments.keep_days`) |
| `hil artifacts status \| prune [--dry-run] [--days N] [--max-gb N] \| keep RUN [--undo]` | Shows what build artifacts take on this machine, removes old ones now, or keeps a run's. See [old build artifacts](storage.md#old-build-artifacts) |
| `hil index rebuild [--check]` | Rebuilds the index from `results/` and the audit log. `--check` compares counts and changes nothing. See [storage and backups](storage.md) |
| `hil backup [-o FILE\|-] [--with-artifacts] [--no-secrets]` | Writes a tar.gz of everything the home must keep, while the daemon runs. See [backups](storage.md#backups) |
| `hil restore FILE [--force]` | Restores a backup into an empty home and index, then checks, rebuilds and verifies it. See [restore](storage.md#restore) |
| `hil mcp [--url URL]` | Serves an MCP server over stdio, so an AI assistant can start runs, read records, hold leases and drive the leased boards. See [MCP server](ai-tools.md#mcp-server) |

## The optional service layer

These commands do nothing until their feature is configured. See
[deploying a coordinator](deploying.md) and [security](security.md).

| Command | What it does |
| --- | --- |
| `hil worker --coordinator URL [--sandbox podman]` | Runs builds, simulations and test code for a coordinator, with untrusted code in a rootless container |
| `hil approve <sha>` | Lets a fork pull request's commit run on hardware, after you've reviewed it |
| `hil login \| logout \| whoami [--url URL]` | Logs in to a coordinator through its identity provider (GitHub, Google, Entra or another OpenID Connect provider), and shows who it thinks you are. See [logging in and roles](identity.md) |
| `hil session list \| revoke` | Lists or revokes people's sessions on a coordinator (admins only) |
| `hil access list [--project P] [--lab L]` | On the coordinator: shows who has which role, and who is suspended. The other `hil access` commands run there too, and need no login and no running daemon |
| `hil access grant SUBJECT ROLE [--project P \| --lab L]` / `revoke GRANT\|SUBJECT` | Gives a person or a team a role, or takes it away. `revoke` takes an id from the list, or a subject, with `--project` or `--lab` if they have several roles |
| `hil access suspend PERSON [--reason TEXT] [--revoke-tokens] [--dry-run]` / `restore PERSON` | Suspends a person: their logins and requests are refused, and their roles are kept. It lists the tokens they made that still work. `restore` lets them log in again |
| `hil access export` / `apply FILE [--dry-run] [--yes]` | Prints everyone's roles as YAML, or makes the roles match such a file. `apply` shows the changes and asks first. See [roles from a file](ansible.md#roles-from-a-file) |
| `hil access import [--dry-run]` | Copies the roles an older `config.yaml` holds (`roles:` under `repos:`, `admins:` under `labs:`) to the access file, and prints the lines to delete |
| `hil secret set \| list \| rm` | Manages secrets for trusted runs, bound to refs and events. See [secrets](secrets.md) |
| `hil audit [--since 7d] [--kind K] ...` | Shows the audit log: who did what. See [the audit log](audit-log.md) |
| `hil audit verify \| reconcile` | Checks the audit log's hash chain, or matches the log against the results tree. Exits 1 on a break or a mismatch |
| `hil store status \| pull` | Shows the production store's status, and restores runs from the S3 mirror |

## Exit codes

Every command exits 0 when it succeeds and 2 for a usage error, such as an unknown option. The
two commands that start runs also use the exit code for the run's result, so a script or a CI
job can act on it. So does `hil import junit` once it closes a run
([its exit codes](import-results.md#exit-codes)).

### `hil run` {#hillab-run}

| Code | Meaning |
| --- | --- |
| `0` | The run passed |
| `1` | The run failed: at least one test failed because of the code or the test |
| `2` | The run never started: a usage error, a plan that doesn't load, or a run that ended in `error` |
| `3` | The run is incomplete: the only failures were the lab's, so it proves nothing either way |

### `hil submit` {#hillab-submit}

The same codes, with one more for a run that has no result yet:

| Code | Meaning |
| --- | --- |
| `0` | The run passed. Also what `--no-wait` exits with once the run is queued |
| `1` | The run failed: a test or a gate failed |
| `2` | The run ended in `error` (the commit couldn't be fetched, the plan is invalid), or a usage error: no credentials, a token without the needed scope, or a repo the coordinator doesn't have |
| `3` | The run is incomplete: the only failures were the lab's |
| `4` | No result yet: `--timeout` ran out, the coordinator couldn't be reached, or the run waits for approval. The run itself carries on |

[Running from your CI](ci-submit.md#exit-codes) explains how `hil submit`
waits.

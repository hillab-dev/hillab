# 0020 · Core and plug-ins: the boundary

Status: accepted by the maintainer (Dec 14 2026), with section 9's defaults: plug-ins move under
`service/` and `integrations/`; polling, cron and `githook` are core; leases as section 5; config
keys stay at the top level of `config.yaml`. Settles D49–D51 of the [Phase 4 plan](../plans/phase4_plan.md) for
milestone M1, under [decision 0019](0019-hardware-loop-identity.md): the CI service is optional and
pluggable, and still developed.

## 1. What the code looks like today

Imports from the service layer (`auth`, `audit`, `secrets`, `store`, `ops`, `adapters`,
`triggers`, `mcpserver`, `sched/fairshare`, `remote/{jobs,sandbox,egress,relay}`), by package,
at `92fb85b`:

| Package | Imports | Where |
| --- | --- | --- |
| `station`, `testkit`, `runners`, `plan`, `report`, `util` | 0 | — |
| `records` | 6 | `index.py` and `migrations.py` create the audit and session tables; `override.py` asks the auth policy who may override |
| `build` | 3 | `runner.py` delivers secrets to a build |
| `sched` | 56 | `engine.py` (secrets 12 places, publisher, git notes, fair share, audit) and `daemon.py` (auth, sessions, policy, audit sink, secrets broker, forge, trust, poller, schedule) |
| `remote` | 21 | `jobs.py` (the worker: sandbox, relay, secrets); `agent.py` runs worker jobs; `registry.py` asks auth who owns an agent |
| `api` | 35 | auth, secrets, submit and webhook routes registered in one `create_app` |
| `cli` | 49 | the service commands |

The service layer needs no extra third-party packages (OIDC and SigV4 are hand-written), so the
boundary is about what the code depends on. Optional installs (extras) are not what's at
stake.

## 2. Where the line is (D50)

**Core** is what the simple setup needs: one coordinator, SQLite or PostgreSQL, a results
directory, bench agents, and runs started by hand, by `submit`, by polling a repo or on a
schedule.

| Core | Plug-in |
| --- | --- |
| `station`, `testkit`, `runners`, `plan`, `build`, `records`, `report`, `util`, `home`, `placement` | — |
| `sched`: engine, daemon, matcher, health, stations, attempts, executor, repro | **fair share** (a queue policy) |
| `remote`: agent, tunnel, client, registry, build client, sources | **workers** (`jobs`, `sandbox`, `egress`, `relay`, attempt grants, the station proxy) |
| API: runs, records, stations, leases, history, `submit`, tokens with scopes | **auth** (OIDC, sessions, roles, project policy), **secrets**, **audit**, **store** (S3 mirror, pull), **ops** (backup, restore) |
| Who did something: a small `Principal` (today `auth/principal.py`) | |
| Git: the mirror, the poller, cron schedules, `githook` (today in `triggers/`) | **integrations**: forge statuses and PR comments, chat, ntfy, git notes, webhooks, PR trust and approval, the MCP server |
| Test code run by the coordinator itself (`execution.local: true`, today's default) | Test code run on workers (`execution.local: false`) |

Two calls the plan left open, settled here:

* **Polling, cron and `githook` are core**, not integrations: they are how the simple setup runs
  on every push without a forge. Webhooks, which need a forge, are integrations.
* **The run's trust level stays core** (a run is `trusted` or `untrusted`; untrusted runs never
  touch hardware unless approved). How trust is decided from a PR, and approvals, belong to the
  forge integration.

## 3. How plug-ins attach (D49)

* **One entry-point group, `jigworks.plugins`.** Each entry is a `Plugin` object that implements
  some of the hooks below. Jigworks's own plug-ins register the same way, so nothing is special.
* **Installed is not active.** A plug-in is active when it is installed and its config section
  is present (`auth:`, `secrets:`, `audit:`, `store:`, `fair_share:`, `workers:`, `repos[].forge`,
  `notify:` ...). With none configured, behaviour is today's local-first behaviour (decision
  0016's rule, kept).
  Two exceptions: **secrets** and **workers** are active whenever they are installed. A
  project's secrets can be in the home's store (`jigworks secret set`) with no `secrets:`
  section, and workers register themselves with no section at all (section 10).
* **Hooks are small Protocols in `jigworks/plugins.py`,** each with a core default:

| Hook | Called by | Core default | Plug-in |
| --- | --- | --- | --- |
| `identify(request) -> Principal` and `allow(principal, action, scope)` | API, daemon socket | tokens with scopes; the local user over the Unix socket | auth |
| `record(event)` | engine, daemon, API | nothing | audit |
| `secrets_for(job) -> (env, redactor)` | engine, build runner, worker | none; a plan that binds secrets is refused with `secrets_not_configured` | secrets |
| `next_job(ready) -> job` | engine | priority class, then age | fair share |
| `after_record(path)` / `after_run(run)` | engine | nothing | store mirror; forge, chat, git notes |
| `run_attempt(spec) -> record` | engine | in the coordinator's process | workers (and the sandbox) |
| `runs_from(event)` | daemon | poller, cron, `githook` | webhooks, PRs with trust |
| `tables()` / `migrations()` | index | core tables | audit, sessions, secrets metadata |
| `routers()` / `commands()` | API, CLI | core routes and commands | each plug-in's own |

* **Enforced:** an `import-linter` contract in CI forbids core from importing plug-in packages.
  A CI job runs the core suite with `JIGWORKS_PLUGINS=none`, so no plug-in loads, and the
  plug-in suites run with all of them.

## 4. Where the code goes

Plug-ins move under two packages, so the boundary shows in the tree:

```
src/jigworks/
  ...core packages, unchanged in place...
  plugins.py               # the hooks and the loader
  service/
    auth/  audit/  secrets/  store/  ops/  fairshare.py
    workers/               # jobs, sandbox, egress, relay, grants, proxy
  integrations/
    forge/  chat.py  gitnotes.py  webhooks.py  trust.py  mcp.py
```

`triggers/git.py`, `poller.py`, `schedule.py` and `githook.py` move into core as `jigworks/git/`.
`auth/principal.py` moves to `jigworks/principal.py`.

## 5. Leases (D51), smaller than planned

The audit counted six mechanisms for "who holds a station". Read closely, only one of them is a
lease:

| Today | What it is | After |
| --- | --- | --- |
| index `lease` row | The lease: who holds which stations, until when | Unchanged: the one source of truth |
| `remote/agent.py` `Lease` | The agent's end of that lease: the open handle and lock | Renamed `AgentSession`, keyed by the index lease id |
| `station/lock.py` `StationLock` | A file lock so two processes on one host never open a board | Unchanged, documented as host-local exclusion under a lease |
| `sched/grants.py` `Grant` | What an attempt's code may call through the proxy | Moves to `service/workers`, renamed `AttemptGrant` |
| `sched/engine.py` `Hold` | A Linux station kept after a pass, with its image on the board | Renamed `ImageHold`: a scheduling state on a lease, not a lease |
| `mcpserver.py` `Leases` | The MCP server's list of leases it opened, to heartbeat | Moves with the MCP server; renamed `OpenLeases` |

## 6. The god-modules

Split along the same seams, in the same milestone:

* `sched/engine.py` (2,560 lines): attempts (`sched/attempts.py`), builds (`sched/builds.py`), Linux
  holds (`sched/holds.py`), environments (`build/`), and the run loop. Secrets, publishing,
  audit and fair share leave it entirely, as hook calls.
* `sched/daemon.py` (1,660): the agent and tunnel registry, the lease API, the loops (dispatch,
  poll, schedule, sweep) and approvals (to the forge integration).
* `records/index.py` (1,641): results stay in `records/`; the queue, leases and station state move
  to `sched/state.py` on the same database.
* `api/app.py`'s 750-line `create_app`: routers registered by core and by plug-ins.

## 7. Names

* **agent / worker / build agent:** an **agent** serves stations; a **worker** runs jobs. "Build
  agent" goes; `/agents` keeps agents only, and workers get `/workers`.
* **`Store`** means only the results store; the other seven `*Store` classes are renamed for
  what they hold (`TriageLinks`, `ApprovalLog`, `SessionTable`...). **`Mirror`** is the git
  mirror; the S3 one becomes `S3Mirror`. **`Provider`** is a simulation provider; OIDC's becomes
  `IdentityProvider`.

## 8. Order of work

Each step is a commit with the full suite green; the milestone stops for review at the end.

1. `plugins.py` (hooks, loader, `JIGWORKS_PLUGINS`), the import-linter contract (allowing today's
   imports through a temporary exceptions list), and the core-only CI job.
2. Move `principal` and the git triggers into core.
3. One hook at a time, each removing its exceptions: audit, secrets, publishing, fair share, store
   mirror, auth, workers, runs from webhooks/PRs, tables, routes and commands.
4. Move the plug-ins under `service/` and `integrations/`; the exceptions list is now empty.
5. Split `engine.py`, `daemon.py`, `index.py` and `create_app`; apply section 7's names.
6. Leases as section 5.
7. On the bench: the Lenovo coordinator with its current config (auth, secrets, audit, S3
   mirror, workers) runs the Zephyr and ESP-IDF demos, and a second coordinator with no
   plug-ins configured runs the same demos.

**Done when** (plan criteria 1 and 2): the import-linter contract has no exceptions; the core
suite passes with `JIGWORKS_PLUGINS=none`; the full suite passes on SQLite and PostgreSQL; step
7 passes.

## 9. Questions for the maintainer (answered Dec 14 2026)

1. Move the plug-ins under `service/` and `integrations/`: **yes**.
2. Polling, cron and `githook` in core: **yes**.
3. Leases as section 5 (renames and moves), not "one lease model": **yes**.
4. Config keys stay at the top level of `config.yaml`; each plug-in contributes its section's
   schema: **yes**.

## 10. Decisions made during the work

* **Dec 14 2026: the secrets plug-in is active whenever it is installed.** Section 3's rule
  would leave it inactive in a home with no `secrets:` section in `config.yaml`, but secrets
  set with `jigworks secret set` live in the home's store, not in the config, so jobs would
  lose them. The plug-in's `configured()` returns true. Without the plug-in installed (or with
  `JIGWORKS_PLUGINS` leaving it out), core refuses any job that names a secret with
  `secrets_not_configured`.
* **Dec 14 2026: the access rules are core; who people are is the auth plug-in's.** Section
  3's table puts "project policy" in the auth plug-in. As built, `jigworks.policy` (which
  scope, role and lab may do which action in which project or lab, and the role levels) is
  core: tokens with scopes and labs need it with no plug-in, and it only reads the roles a
  `Principal` carries. The auth plug-in (`jigworks.service.auth`) makes people principals and
  gives them roles: OIDC providers, sessions (`identify`, `require_fresh`, `daemon_init`,
  `index_foreign`), the roles config and its checks, `/auth/*`, and `jigworks login`, `logout`,
  `whoami` and `session`. Without it no person principal exists, so the person rows of the
  table are never reached.
* **Dec 14 2026: the workers plug-in is active whenever it is installed.** Workers register
  themselves; no config section switches them on (`workers:` is the daemon's own
  concurrency). The plug-in keeps the coordinator's station proxy and attempt grants
  (`daemon_init`, `routers`) and the worker side of `jigworks agent` (`worker_sandbox`,
  `worker_jobs`). Without it the coordinator serves no station proxy and grants no attempt
  tokens, and `jigworks agent --builds/--runs/--sandbox` says the plug-in isn't loaded.
* **Dec 15 2026: names (section 7).** The three `*Store` names the section gives are used
  (`TriageLinks`, `ApprovalLog`, `SessionTable`); the other four are named for what they hold:
  `TokenRegistry` (tokens), `ArtifactBlobs` (content-addressed build outputs), `SecretFiles`
  (the secret store's files), `AuditIndex` (the audit log's index tables). `S3Mirror` and
  `IdentityProvider` as the section says. "Build agent" is gone: `BuildAgent` is
  `WorkerClient` (`remote/workerclient.py`), `build_agents` is `connected_workers`.
  `GET /agents` lists registrations that serve stations (or take no jobs), and the new
  `GET /workers` those that take builds, tests or simulations; one that does both is in each.
  The plan's fourth name, `Scope`, is history's "what a caller sees": it is `HistoryView`, so
  "scope" means only a token's.
* **Dec 15 2026: leases (section 5).** The renames are as the table says (`AgentSession`,
  `AttemptGrant`, `ImageHold`, `OpenLeases`), and `StationLock` is documented as host-local
  exclusion under a lease. One change from the table: an `AgentSession` keeps the agent's own
  id rather than the index lease's, since one index lease can hold several stations on the
  same agent (a multi-node job), and matching the ids would change the agent protocol.
* **Dec 15 2026: the bench (step 7).** Dev build 0.16.2.dev25 on the Lenovo coordinator, its
  workers and all four agents. With its config (login, secrets, audit, S3 mirror, fair share,
  workers, forge), the Zephyr demo (nRF52840 DK on `my-bench`, nRF5340 DK on `guest-bench`)
  and the ESP-IDF demo (both ESP32-C3s) passed with every gate; the audit chain verified and
  reconciled, the mirror was current and fair share charged both projects. A second
  coordinator with a default config (API, labs, `execution.local: false`; a scratch home on
  the same port, the Pi, the Beelink and the trusted worker given its tokens) ran both demos
  to the same results: no login, no mirror, no forge, publish or git notes.
  **Found:** "no plug-ins configured" still runs audit and fair share, because their defaults
  count as configured (an audit log in the home; `scheduling.fair_share` defaults to true), and
  mcp and ops always add their commands. Whether audit and fair share should default off is
  left to the maintainer.
* **Dec 15 2026: reviewed.** The maintainer approved M1 as built: the names (including
  `TokenRegistry`, `ArtifactBlobs`, `SecretFiles`, `AuditIndex`), the agent session keeping its
  own id, `GET /agents` narrowed beside `GET /workers`, and audit and fair share staying active
  under their defaults.

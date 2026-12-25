# HIL Lab: Phase 4 plan (the hardware loop)

> **Retired (Dec 25 2026).** This plan is a record of its time and is no longer updated. Open work is
> in [GitHub issues](https://github.com/hillab-dev/hillab/issues), and [where the open items went](#where-the-open-items-went) lists which.
> M0–M6, M7b and M7c are done, and so is the part of M7 that needed no new hardware.

**Status: accepted (Dec 14 2026): scope and milestone order.** Amended Dec 15 2026: the
maintainer added M3b (the live dashboard, D64, criterion 10) after M3; Dec 16 2026, M5b
(workers and their virtual runs in the lab view, D65) after M5. Each milestone's defaults (D49–D65) are confirmed when it starts. It answers the [drift audit](../audits/2026-12-14-drift.md),
under the identity set by [decision 0019](../decisions/0019-hardware-loop-identity.md). Defaults
D49–D65 are for the maintainer to accept or change. Milestones run one at a time, and each
stops for the maintainer's review before the next starts (0019 §5). Each milestone gets its
detail when it starts, as in the earlier phase plans. There are no week estimates: Phase 3
showed that build time no longer limits scope. The order and the "done when" lines do.

**The claim to prove:** a team can put HIL Lab's hardware loop under the CI it already has, or
run it on its own with no other services, and trust the verdict: a lab fault never turns a run
red, and a flaky test never hides one. Its developers can reach a lab board from their own laptop.
Anyone can add a driver for their own bench without editing HIL Lab.

**Exit gate:** the success criteria below, checked on the reference bench and in CI, followed by
a demo to potential users. Per 0019, the demo is not itself a gate.

What the audit found, in short:

* **The driver layer is closed and narrow:** `if cfg.driver ==` chains
  (`station/drivers/__init__.py`), a fixed set of remote operations (`remote/client.py:500-720`),
  a single real power driver, and no SD mux, PDU or boot-mode control.
* **Flakiness covers lab faults, not flaky tests.** `flaky` is a flag nothing reads
  (`sched/engine.py:2335`). There are two definitions of flaky, and known issues are only a
  display link.
* **The service layer is tangled into core.** `Engine` imports secrets, adapters and audit;
  `records/` imports `auth`. There are six "lease" mechanisms and three god-modules.
* **Linux is one board deep,** with no `dut.shell`. Laptop access only works on the coordinator
  host, and link quality is binary.
* **The docs claim more than the code does,** and the README is two phases stale.

---

## 1. Success criteria

| # | Criterion | How it's checked |
| --- | --- | --- |
| 1 | Core stands alone: with no service plug-ins installed, `hillab run`, the daemon, agents, `submit` and the report work. Core never imports the service layer | A CI job on a venv without the `service` extra; an import-linter contract in CI |
| 2 | The service layer still works as plug-ins: OIDC, roles, secrets, audit, fair share, S3, workers and sandbox pass their suites through the plug-in interfaces | Existing integration tests, re-pointed; the Phase 3 soak scenario re-run once |
| 3 | A driver outside the repo works: a separately installed package adds a power driver (the smart plug) and an instrument. Both work locally and through an agent, with no change to HIL Lab | An example package in `examples/`, installed from its own directory; the bench |
| 4 | A developer at a laptop off the coordinator host can open a console on a lab board, power-cycle it, flash it and forward a TCP port to it, through the coordinator, behind NAT | The bench, from the maintainer's laptop on another network |
| 5 | Flaky tests are first-class: a cross-run flaky definition is stored. A muted test (owner, expiry) runs and is recorded but doesn't turn a gate red; when the mute expires, it does again. There is a flaky-rate view per test | Integration tests; a deliberately flaky demo test on the bench |
| 6 | A link outage doesn't hurt a board's health: an agent dropping its link lowers the link's health, not the board's. RTT and jitter are measured and shown | Integration tests; a network drill like `notes/evidence/net-drill-*` |
| 7 | pytest is the primary way to write hardware tests: `dut`, measurements, monitors and attachments as fixtures. `PhaseResult` matches OpenHTF. `t.params`, multi-dimensional measurements and `subtest` work | Unit and integration tests; every example uses pytest or the kit as a library |
| 8 | The demo runs end to end, three times in a row: GitHub Actions builds and `submit`s to nRF, ESP32 and MCXA153 boards; a power pull is reported `broken` and retried; a muted flaky test; a laptop console; FRDM-IMX93 ptest with `dut.shell` | Scripted demo run on the bench |
| 9 | The docs claim only what the code does | A docs review at each milestone's end; `hillab` commands and drivers listed in docs are checked against the code in CI |
| 10 | An operator sees the lab live in a browser and acts on it: stations, agents and their link quality, the queue, running jobs and recent runs update without a reload; drain, undrain and requalify work from the page, under the same scopes as the API. With no service plug-ins it still works, with a token | On the bench, from the maintainer's laptop: stop an agent and watch its stations go `suspect` and come back; follow a run live; drain and requalify a station. The same pages in the core-only CI job |
| 11 | Boards are reached through more than a serial port: probe-rs flashes J-Link, CMSIS-DAP and ST-Link boards; an RTT console works across a flash and a reset; an SD mux writes a board's storage; a relay sets its boot mode | The bench (nRF52840/5340 DK, FRDM-MCXA153, an STM32 board, the SD mux and relay); simulated devices in CI for what isn't wired |

---

## 2. Decisions to make (proposed defaults)

Numbered on from Phase 3's D39–D48.

| # | Question | Proposed default | Needed by |
| --- | --- | --- | --- |
| D49 | One plug-in mechanism | Python entry-point groups: `hillab.drivers`, `hillab.instruments`, and one group per service interface (`hillab.auth`, `hillab.secrets`, `hillab.audit`, `hillab.store`, `hillab.scheduling`, `hillab.runners`, `hillab.integrations`). Built-ins register through the same groups, so nothing is special. An inventory or config `driver:` may also be a `module:Class` path, for in-repo experiments | M1 |
| D50 | Where the core/service line is | **Core:** `station`, `testkit`, `runners`, `records`, `plan`, `build`, `report`, `sched` minus fair share, the agent and tunnel, token auth, SQLite and PostgreSQL, the results directory, `submit`, the CLI for these. **Service plug-ins:** OIDC/sessions/roles/policy, audit chain, secrets, fair share, S3 store/mirror, backup/restore, workers + sandbox + egress + relay. **Integration plug-ins:** forge statuses, chat, ntfy, git notes, triggers (poller, cron, webhooks, githook), MCP server. One repo and one distribution, with extras (`hillab[service]`, `hillab[integrations]`) for their dependencies. A package split waits until someone needs it | M1 |
| D51 | Who holds a station | One lease model in `sched`: the index's lease row is the truth. The agent's lease, the attempt grant, the engine's hold, the file lock and the MCP server's leases become views of it, or are removed | M1 |
| D52 | The driver API | Capabilities become open slots: `power`, `console`, `flash`, `gpio`, `meter`, `storage` (SD mux and USB mass storage), `bootmode`, and named `instruments`. Each slot has a small Protocol class. A driver declares its slot, its settings schema, its maturity (`proven` / `experimental`) and its error-to-diagnosis table. Tests reach instruments as `dut.instruments["name"]` | M2 |
| D53 | Remote calls | The agent loads the same plug-ins. The coordinator's client sends one generic `call(slot, name, op, args)` and opens generic byte streams over the tunnel (console today; TCP forwarding next), replacing the per-operation client classes. The agent refuses drivers it doesn't have, with `unknown_driver` | M2 |
| D54 | Laptop access | `hillab lab console/power/flash/reset/forward <station>` from any machine with a token (or a login when the auth plug-in is installed), routed through the coordinator's API and the agent's tunnel. It takes an **interactive lease** with an idle timeout. If the developer flashed or forwarded, the station runs its canary before CI uses it again. No direct path to agents (0019) | M3 |
| D55 | Link quality | The tunnel's heartbeat carries a timestamp. The coordinator keeps RTT, jitter and loss per agent (EWMA plus recent max), shows them in `status`, the API and the report, and stamps them on each attempt. If jitter exceeds the console playout buffer during an attempt, the attempt gets a `link_jitter` note. Scheduling ignores link quality for now | M3 |
| D56 | Health: board vs link | Each diagnosis says whether it is about the **board**, the **bench** (hub, cable, host) or the **link** (agent unreachable). Link faults count against the agent's health, not the station's: two in-flight jobs on a dropped link no longer quarantine a healthy board (audit 6.1). Bench faults count against the station, with their own code, so the report can tell a dying board from a bad cable | M4 |
| D57 | Flaky, stored | A test's history key gains the case path, so each ptest/oeqa/Unity case has its own history. **Flaky** = within the last N runs (default 20) or D days (default 14) on the same key, the test both passed and failed with no change to the test's own code. A pass on in-run retry is stored as `retried_pass` and counts as evidence. The engine sets `flaky` at record time; gates and the report read the stored value, and the report's own computation goes | M4 |
| D58 | Mutes and known issues | A `known_issues:` list in the plan (`hillab.yaml`): test key or pattern, owner, expiry date, issue link, optional `match` on the failure message. Being in the plan keeps it reviewable in PRs and needs no service. A muted failure is recorded as `failed` with `muted: <issue>`. Gates count it as neither pass nor fail and list it. On expiry the plan check warns, and the next run gates normally. A coordinator-side mute (API) can come later as a service plug-in | M4 |
| D59 | Test authoring | pytest is primary. The `hillab` pytest plugin provides `dut`, `measure` (with limits), `monitor`, `attach`, `params` and `subtest` as fixtures. The test kit stays usable as a library, for phases and measurements written as plain Python. `PhaseResult` matches OpenHTF: `STOP` fails the test; `FAIL_AND_CONTINUE` continues; `SKIP` and `REPEAT` as upstream. Built now: `t.params` per variant, multi-dimensional measurements, `subtest` (ptest, oeqa and Unity groups go through it), per-phase timeout. Delayed as niche: `checkpoint`, phase branches and graphs, operator prompts | M5 |
| D60 | `dut.shell` | Linux stations expose `dut.shell`: `run(cmd, timeout) -> (rc, out)`, over SSH when the station has a link, otherwise over the console (`ConsoleShell`). `oetest` uses the same class. The `oetest` timeout kills child ssh/scp processes | M5 |
| D61 | Unbuilt schema | Declared but unbuilt plan values (provider `renode`; media `ieee802154`, `ethernet`, `uart`, `wifi`, `cellular`; `fail_fast`) are removed until built. `fastboot` and PPK2 are marked `experimental`; using an experimental driver prints a warning, and the record says so | M0 |
| D62 | The record format | Bumped to v2 in M4 (case-level history key, `flaky`, `retried_pass`, `muted`, health scope). Old `results/` trees are not migrated (0019 §4); the index rebuild skips them with a count | M4 |
| D63 | The demo | Shows: a GitHub Actions workflow in a demo repo that builds Zephyr and ESP-IDF and runs `hillab submit`; nRF52840/5340 DK, ESP32-C3 and FRDM-MCXA153; a power pull mid-run, reported `broken` and retried on a sibling; a muted flaky test; a console opened from a laptop; FRDM-IMX93 ptest plus a pytest using `dut.shell`; the report and history. It is scripted as `tests/bench/demo.py` with a checklist | M6 |
| D64 | The dashboard | A plug-in named `dashboard` in the `hillab.plugins` group (decision 0020), code under `hillab.integrations.dashboard`, that the coordinator serves under `/ui`. It uses only the public HTTP API, so anything it shows a script can also get. Server-rendered HTML with a little JavaScript and no Node build step, so the wheel stays pure Python. Live updates from a new event stream on the API (`GET /events`, server-sent events: station, agent, run and job changes), which the CLI can use too; polling until it exists. Login is the service's browser login when that plug-in is installed; otherwise a token, kept in the browser's session. Pages: lab overview (stations by lab, state, health, last events; agents with version, drivers and link quality from D55), queue and running jobs, recent runs with links into the report, one station's history. Actions: drain, undrain, requalify, and cancelling a run (a new API route), each under its existing scope and audited when audit is installed. **Not yet:** a console in the browser (M3's streams make it possible later), leases from the page, editing inventory or config | M3b |
| D65 | Workers in the lab view | The dashboard's lab view (graph and table) shows the machines that build and run tests (workers: trusted, sandboxed, Yocto builders) beside the agents that serve stations: what each takes (builds, sims, tests, sandbox) and its link health. Each running build or test shows as a chip on its worker, linked to its run, until it ends. A run's log names the worker each test went to, so a running run's jobs on `GET /events` say where they run; `/status` and the agent protocol don't change. Virtual runs are not drawn as stations: they have no health, canary or quarantine, and "running" takes no status colour. **Not yet:** a worker's queue or history page | M5b |
| D66 | probe-rs | A `probe-rs` flash driver (download, erase, reset, device id) for J-Link, CMSIS-DAP and ST-Link probes; `west` and `pyocd` stay; no separate `jlink`/`stlink` drivers ([0028](../decisions/0028-hardware-breadth.md)) | M7 |
| D67 | RTT console | An `rtt` console driver through probe-rs; it shares the probe with flashing as a shared serial port does today, and reattaches after every flash, reset and power cycle | M7 |
| D68 | Storage | A `storage` slot (`to_host`, `to_dut`, `block_device`) with `usbsdmux` and `sdwire` drivers, and a `storage` flash driver that writes an image through it, guarded | M7 |
| D69 | Boot mode | A `bootmode` slot: named modes as relay or GPIO line states, set before power-on and back to `normal` at teardown; a `relay` power driver | M7 |
| D70 | PPK2, fastboot | Run on hardware: proven, or experimental with the reason | M7 |
| D71–D79 | Windows bench hosts | The agent and the CLI's client commands on Windows 11; a platform layer; COM and `usb:` ports; `power: none` first, Shelly checked on Windows; a scheduled task; UTF-8; a Windows CI job ([0038](../decisions/0038-windows-bench-hosts.md)) | M7b |
| D80–D87 | Shared equipment | Hubs, hub ports, network plugs and other equipment several stations share: declared by drivers, charged with their faults (an `equipment` scope), quarantined and requalified as a whole, reported once ([0039](../decisions/0039-shared-equipment.md)) | M7c |

---

## 3. Milestones

### M0 · The docs tell the truth

No design choices, only corrections (0019, audit Q23):

- Commit the audit (`notes/audits/`), the drill files (`notes/evidence/`), decision 0019 and this plan.
- Rewrite the spec's summary, goals, non-goals, stance on upstreams and roadmap for 0019's
  identity; glossary "Target" defined for every build system; Labgrid added as a reference.
- README: status, scope and the command table from `cli/__init__.py`. `docs/adopting.md`:
  remove the `command` flash driver. `docs/concept-mapping.md`: phase results, categories,
  known issues and flaky as they are today, with a Labgrid column.
- D61: remove unbuilt plan values; mark `fastboot` and PPK2 experimental.
- A CI check that every command and driver named in `docs/` exists.

**Done when:** the audit's section 8.3 list is empty, and the CI check passes.

**Status (Dec 14 2026): done.** Reviewed and pushed. Every item of the audit's
8.3 list is fixed; `tests/unit/test_docs_claims.py` checks commands and drivers named in the
README and docs against the code. Also fixed: the docs site's strict build had failed since
0.16.1 on four changelog links. Full suite: 1581 passed, 20 skipped.

### M1 · The core/service boundary

- D49: the entry-point registry. D50: move the service layer and integrations behind
  interfaces that core calls through hooks (`Engine`'s 13 lazy `secrets` imports, its
  `adapters` imports, `records/`'s `auth`/`audit` imports all go).
- D51: one lease model.
- Split the god-modules along the same lines: `Engine` (builds, attempts, publishing),
  `daemon.py`, `records/index.py` (results vs queue and station state), `create_app` (routers
  registered by plug-ins).
- Names: agent / worker / build agent; `Store`, `Provider`, `Mirror`, `Scope` renamed so each
  means one thing.

**Done when:** criteria 1 and 2 pass; an import-linter contract keeps core from importing
plug-ins; the full suite passes on both SQLite and PostgreSQL.

**Status (Dec 15 2026): done; the maintainer approved it.** Decision 0020 as built
(section 10 records what changed and the bench). The import-linter contract has no
exceptions; the suite passes with plug-ins (1595), with `HILLAB_PLUGINS=none` (1405) and on
PostgreSQL 16 (1596); both demos passed on the bench with the full config and with none.

### M2 · Open drivers

- D52: slots, Protocols, maturity, a settings schema per driver; built-in drivers moved to the
  registry (no behaviour change). Instruments reachable from tests.
- D53: the generic remote call and streams; the agent loads plug-ins.
- The first external driver: a smart plug or PDU power driver (whichever the maintainer buys
  first) as a separate example package. This proves criterion 3 and removes the "USB hub only"
  limit.
- `docs/writing-drivers.md`.

**Done when:** criterion 3 passes on the bench; the fake-driver suite passes through an agent
running the plug-in registry.

**Status (Dec 15 2026): done**, reviewed and pushed. Criterion 3 passed on the real Shelly
plug (a Shelly Plug US Gen4 that powers the FRDM-IMX93) on Dec 19–20: locally on the Windows
host, a power cycle and the meter (0.0 A off, 0.03 A on); through the Beelink's agent, power on
every job and canary of that station, and the meter from a lease on the coordinator (0.000 A
off, 0.031 A on). See 0021 section 9. [Decision 0021](../decisions/0021-open-drivers.md) settles D52
and D53: the external driver targets a Shelly plug; `storage` and `bootmode` wait for a driver;
agents cut over to protocol 2. Every step is built; the reference bench runs protocol 2 and the
Shelly package against a simulated plug (0021 section 9). Criterion 3 on hardware waits for the
real plug.

### M3 · Remote access and link quality

- D54: interactive leases and `hillab lab console/power/flash/reset/forward` from a laptop.
- TCP forwarding to a DUT over the tunnel's generic streams (SSH to the IMX93 from a laptop is
  the first use).
- D55: RTT, jitter and loss measured and shown.
- Artifact upload streamed from disk, not held in memory (audit 6.3).

**Done when:** criteria 4 and 6's measuring half pass from the maintainer's laptop on a network
other than the coordinator's.

**Status (Dec 16 2026): done.** Reviewed, pushed and on the bench.
[Decision 0022](../decisions/0022-laptop-access-and-link-quality.md) settles D54 and D55: a held
lease, with the station proxy moved into core; forwarding only to addresses a device declares;
uploads streamed and resumable; protocol 3. On the bench (every machine on the protocol-3 build),
from the maintainer's Mac on a network with no route to the lab's LAN: a lease on the
FRDM-IMX93 through the coordinator's URL, power cycle, the 29 MB Yocto image flashed and
verified block by block, the console to `login:`, and `ssh` through `lab forward 2222:22`; the
lease's end ran the canary (it had flashed) and the station came back `ready`. **Criterion 4
passes.** Every agent's link is measured in `status` (RTT, jitter, loss), and two hardware
reruns' records carry `environment.link` (the Pi: 20 ms RTT, 8.8 ms peak jitter; the Beelink
on Wi-Fi: 51 ms, 90 ms): **criterion 6's measuring half passes.**

### M3b · The live dashboard

Added by the maintainer (Dec 15 2026), after M3 so it can show link quality and use M3's
streams.

**Status (Dec 16 2026): done.** Reviewed, pushed (CI green on `615e4c3`) and on the bench. [Decision 0023](../decisions/0023-live-dashboard.md) settles
D64: server-sent events (`GET /events`); plain HTML and our own JavaScript, no Node; Floor tape
on the dashboard only; cancel stops running jobs too. Criterion 10 passed on the bench from the
maintainer's laptop (Dec 16), through the Lenovo coordinator's HTTPS proxy with a GitHub login:
stopping the Pi's agent showed it `lost` and its five stations `suspect`, then each back to
`ready` as its canary passed, without a reload; a Zephyr demo run was followed from its builds
to its two hardware tests and `passed`; `my-bench/nrf52840dk-a` was drained (the history names
who and why) and requalified to `ready` from its page. The core-only CI job runs the dashboard's
tests with only that plug-in loaded.

- D64: the `dashboard` plug-in served under `/ui`; the API's event stream (`GET /events`); a
  route to cancel a run.
- Pages: lab overview, agents, queue and running jobs, recent runs, a station's history.
- Actions: drain, undrain, requalify, cancel, under the API's scopes.
- The static report stays; the dashboard links into it rather than replacing it.

**Done when:** criterion 10 passes on the bench from the maintainer's laptop, and the dashboard
works in the core-only CI job with a token.

### M4 · Flaky tests, first-class

**Status (Dec 16 2026): done.** Reviewed, pushed (CI green on `f7047b7`) and on the bench. Criterion 5 and criterion 6's
health half pass on the bench ([evidence](../evidence/m4-flaky-and-link-20261216.json)).
[Decision 0024](../decisions/0024-flaky-tests.md) settles D56,
D57, D58 and D62: flaky means it passed and failed on the same commit within the plan's window
(`flaky:`, default 20 runs or 14 days); a muted failure counts as neither pass nor fail; plan
mutes and `hillab triage` stay separate; v1 records are read as v2.

- D56: health by scope (board, bench, link); the EWMA scenario from audit 6.1 becomes a test.
  (Begun early, Dec 15 2026: a canary that failed on its agent's link or an agent's restart no
  longer counts against the board. A job's own link faults still do, until D56.)
- D57: the stored cross-run flaky definition and `retried_pass`; the case-level history key.
- D58: `known_issues:` in the plan; gates honour mutes; expiry.
- Report: flaky-rate and retry trend per test; all attempts rendered, not only the latest.
- D62: record format v2.

**Done when:** criterion 5 and criterion 6's health half pass; a deliberately flaky demo test
shows up as flaky, gets muted, and turns red again when the mute expires.

### M5 · pytest first, and the test kit finished

**Status (Dec 16 2026): done.** Reviewed and pushed. Criterion 7 passes, and every
example runs on the bench or in simulation ([evidence](../evidence/m5-examples-20261216.json)).
[Decision 0025](../decisions/0025-pytest-first.md) settles D59 and D60: `PhaseResult` as OpenHTF; the pytest plugin under `hillab run` only, and runners open
to plug-ins; the examples in pytest with one test-kit example; params from test and variant.

- D59: the pytest plugin as the primary model; the test kit as a library; `PhaseResult`
  semantics as OpenHTF; `params`, multi-dimensional measurements, `subtest`, per-phase timeout.
  Examples rewritten to match.
- D60: `dut.shell` for Linux stations.
- `docs/writing-tests.md` rewritten around pytest.

**Done when:** criterion 7 passes; every example in `examples/` runs on the bench or in
simulation.

### M5b · Workers and virtual runs in the lab view

Added by the maintainer (Dec 16 2026), after M5: a QEMU, `native_sim` or BabbleSim test takes
no station, so the lab view showed nothing while one ran.

**Status (Dec 16 2026): done.** [Decision 0026](../decisions/0026-workers-in-the-lab-view.md)
settles D65. On the bench (coordinator `0.16.2.dev90`), the maintainer watched a Yocto run's
QEMU `ptest` and `oeqa` show on the `homelab` worker in the lab view from their laptop while
its FRDM tests held `frdm-imx93-a`.

- D65: workers in the lab graph and table, with what they take and their link health; running
  builds and tests as nodes on the worker running them, from the running runs' jobs on the
  event stream.
- DESIGN.md and the specimen, if the worker node or job chip needs a new component.

**Done when:** on the bench, from the maintainer's laptop, a Yocto run's QEMU tests show on the
homelab worker while they run and disappear when they end, without a reload; a Zephyr run's
builds show on the Lenovo worker; the stations' view is unchanged.

### M6 · Demo-ready

**Status (Dec 17 2026): done.** [Decision 0027](../decisions/0027-the-demo.md) settles D63: a
public HTTPS address for the coordinator (Tailscale Funnel on the bench, after a review of what
it exposes); one new demo repository; the script cuts the power through the hub.
Criterion 8 passed three runs in a row ([0027 section 9](../decisions/0027-the-demo.md#9-results-dec-16-2026)); the
quickstart on a clean Ubuntu machine, its board half on the Pi, and criterion 9's review are
done. As a new macOS user, the old Intel Mac couldn't set up Zephyr; the maintainer closed M6
with that ([0027](../decisions/0027-the-demo.md#m6-closed-dec-17-2026)).

- D63: the demo repo's GitHub Actions workflow, `tests/bench/demo.py` and its checklist.
- `docs/quickstart.md` walked through from a clean machine, with only what the simple setup needs.
- Fix whatever the dry runs find.

**Done when:** criterion 8 passes three runs in a row, and criterion 9's review is clean. Then
comes the demo to potential users; what they say shapes M7 onwards.

### M7 · Hardware breadth

> **Moved to issues.** probe-rs and the RTT console are done. SD muxes: [#149](https://github.com/hillab-dev/hillab/issues/149); boot mode and
> relays: [#150](https://github.com/hillab-dev/hillab/issues/150); ST-Link and `fastboot` on real boards: [#151](https://github.com/hillab-dev/hillab/issues/151); PPK2: [#45](https://github.com/hillab-dev/hillab/issues/45).

**Status (Dec 17 2026): started.** The maintainer started it right after M6, before the demo, and accepted 0028.
[Decision 0028](../decisions/0028-hardware-breadth.md) proposes D66–D70: a `probe-rs` flash driver
and an `rtt` console first, on today's bench; then the `storage` slot (SD mux) and the
`bootmode` slot (relay); PPK2 and `fastboot` on their hardware. Drivers whose hardware isn't
wired ship experimental.

**Done when:** criterion 11 passes on the bench, and criterion 9's review is clean.

### M7b · Windows bench hosts

**Status (Dec 19 2026): done.** Run before M7 at the maintainer's request. The demo passed on
`lenovo-win`'s boards, a real cable pull there was `broken` and retried on the sibling, CI's
Windows job is green, and the Windows docs were reviewed against the code (PR #29); 0038
section 7 has the details and the gaps left.
[Decision 0038](../decisions/0038-windows-bench-hosts.md) settles D71–D79: the agent and the
CLI's client commands on Windows 11 (the coordinator, workers and simulation stay on Linux and
macOS); a small platform layer for locks, process groups and liveness; COM and `usb:` ports;
no hub power switching on Windows (stations start with `power: none`; the Shelly plug-in checked there); a `windows-latest` CI job. The Lenovo laptop is the Windows
bench host `jberi-lenovo`, with a spare nRF54L15 DK and an Espressif devkit; the other
spare nRF54L15 DK on a Linux host is their sibling.

**Done when:** a demo run passes on boards served by the Windows agent, a cable pull there is
reported `broken` and retried elsewhere, CI's Windows job is green, and the Windows docs pass
criterion 9's review.

### M7c · Shared equipment

**Status (Dec 20 2026): done.** Built before the rest of M7 (the maintainer moved it up). The
fake-lab replay quarantines the hub and no board; on the Pi bench a hub pulled during a job was
quarantined, held its six stations and returned them by itself when plugged back in (section 10
of the decision, with the three fixes the test turned up); criterion 9's review of the new docs
is in the same PR as this status. Raised by the maintainer after a stuck hub on the Pi took four
stations out. Section 9 of the decision lists where the build differs from the proposal.
[Decision 0039](../decisions/0039-shared-equipment.md) proposes D80–D87: equipment (hubs, hub
ports, network plugs, relay boards, SD muxes) declared by the drivers; faults charged to it
instead of each board; quarantine and recovery for the whole piece; one report and one chat
message for it.

**Done when:** a fake-lab replay of Dec 20 quarantines the hub and no board, a hub unplugged on
the bench holds its stations and returns them when plugged back in, and criterion 9's review
of the new docs is clean.

### After M7 (detail when each starts; order set by demo feedback)

> **Moved to issues:** see [where the open items went](#where-the-open-items-went).

- **M8 · Linux breadth (replacing Labgrid natively).** Boot strategies configured per board,
  not module constants (prompt, banner, login, load address, storage device); barebox; an
  RPi-class board via SD mux; TFTP/HTTP boot; a recovery path that needs no human for i.MX via
  a boot-mode relay; `recovery`'s overwrite guard without `.bmap`.
- **M9 · DUT networking on hardware.** A managed peer for Ethernet and Wi-Fi DUTs; `ip` media
  allowed on `lab` stations; link impairment on real links.
- **Service track (continues, 0019 §2).** As plug-ins: GitHub (checks, app), GitLab and
  Atlassian (Bitbucket, Jira) integrations; Phase 3's M7 (supply chain: signing, SLSA
  provenance); work for the informal second lab once its needs are known.
- **Interop where useful (0019 §3):** an allure-results exporter if a demo viewer asks for one.

---

## 4. Not in this phase

- Deleting the service layer (0019 §2: it stays and is developed).
- A package split into core and service distributions (D50: extras until someone needs it).
- Kubernetes deployment, CAN/UDS, video, Android, operator prompts, manufacturing flow.
- Importers for Labgrid or Jumpstarter configs.

---

## Where the open items went

Checked against the code on Dec 25 2026. The issues are grouped by task, not by milestone.

| From this plan | Issue |
| --- | --- |
| M7: SD mux and the `storage` slot (D68) | [#149](https://github.com/hillab-dev/hillab/issues/149) |
| M7: `bootmode` slot, relay power (D69); M8: recovery with no person | [#150](https://github.com/hillab-dev/hillab/issues/150) |
| M7: ST-Link, `fastboot` (D66, D70) | [#151](https://github.com/hillab-dev/hillab/issues/151), and [#40](https://github.com/hillab-dev/hillab/issues/40) and [#137](https://github.com/hillab-dev/hillab/issues/137) for macOS and Windows |
| M7: PPK2 (D70) | [#45](https://github.com/hillab-dev/hillab/issues/45) |
| M7c: bench tests still owed | [#67](https://github.com/hillab-dev/hillab/issues/67) |
| M8: a Raspberry Pi-class board; barebox on a real board | [#152](https://github.com/hillab-dev/hillab/issues/152) |
| M8: TFTP and HTTP boot | [#153](https://github.com/hillab-dev/hillab/issues/153) |
| M9: networking on real boards | [#156](https://github.com/hillab-dev/hillab/issues/156) |
| Service track: GitHub checks and app | [#166](https://github.com/hillab-dev/hillab/issues/166) |
| Service track: Bitbucket and Jira | [#167](https://github.com/hillab-dev/hillab/issues/167) |
| Service track: signing and provenance | [#164](https://github.com/hillab-dev/hillab/issues/164), [#165](https://github.com/hillab-dev/hillab/issues/165) |
| Service track: a second lab; the demo to potential users | [#171](https://github.com/hillab-dev/hillab/issues/171) |
| Interop: allure-results exporter | [#168](https://github.com/hillab-dev/hillab/issues/168) |
| D58: muting outside the plan | [#170](https://github.com/hillab-dev/hillab/issues/170) |
| D64: a console and leases in the dashboard | [#169](https://github.com/hillab-dev/hillab/issues/169) |

Built since the plan was written, so no issue: M8's boot settings per board, barebox (simulated
only) and `recovery`'s overwrite guard without a `.bmap`; GitLab statuses, comments, approvals and
webhooks.

Dropped, with no issue: everything in [section 4](#4-not-in-this-phase), and D59's `checkpoint`,
phase branches and graphs. Open an issue if someone needs one.

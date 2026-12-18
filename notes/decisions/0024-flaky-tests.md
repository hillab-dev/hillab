# 0024 · Flaky tests, first-class

Status: built and benched (Dec 16 2026): criterion 5 and criterion 6's health half pass on the
reference bench ([evidence](../evidence/m4-flaky-and-link-20261216.json)). Accepted by the
maintainer (Dec 16 2026), with section 9's answers: flaky means it both
passed and failed on the same commit within a window the plan sets (20 runs or 14 days unless
it says otherwise); a muted failure counts as neither pass nor fail; plan mutes and
`jigworks triage` stay separate; v1 records are read as v2. Settles D56, D57, D58 and D62 of the
[Phase 4 plan](../plans/phase4_plan.md) for milestone M4, criterion 5 and criterion 6's health half.

## 1. What the code does today

* **Two flaky definitions, and nothing reads either.** In a run, a job that failed and then
  passed on its `retries:` is stored `flaky: true` (`sched/job_attempts.py`). Across runs, the
  static report calls a test flaky when it passed and failed on the same built artifact; that
  is computed while rendering and never stored (`report/generate.py`, `flaky_note`). No gate,
  retry, mute or quarantine reads either (audit 6.1).
* **Known issues are a display link.** `jigworks triage link` shows an issue next to matching
  failures; gates never read it (`report/summary.py`). There is no test-level mute.
* **One health score per station for every fault.** Every `station`-kind diagnosis raises the
  station's fault rate (the EWMA the API calls `health`, `sched/stations.py`), whether the board
  died, a hub port stuck, or the agent's link dropped. Two in-flight jobs on a dropped link can
  quarantine a healthy board (audit 6.1). Since Dec 15 a canary that failed on the link no
  longer counts (`ab1aa36`); a job's own link fault still does.
* **History is per test, not per case.** A ptest, oeqa or Unity run records its cases
  (`CaseRecord`), but history, pass rates and flakiness are kept for the whole test only.
* Records say `schema_version: "1"`.

## 2. Flaky, stored (D57)

* **Definition.** A test is **flaky** when, on the same history key, it both passed and failed
  on the **same commit** within the window. A pass on an in-run retry (`retries:`) is one such
  pair by itself. `broken` never counts: that is the lab, not the test.
* **The window is the plan's.** `flaky: { runs: 20, days: 14 }` at the top of `jigworks.yaml`
  sets it for the project (these are the defaults); a test may set its own `flaky:`. Whichever
  limit is reached first ends the window. In the plan, a change to the window is reviewed like
  any other.
* **Stored at record time.** When a job finishes, the engine looks back over the window in the
  index and stores, on the job's summary and its last attempt's record:
  * `flaky: true` with `flaky_evidence`: the run ids (and, for a retry, the attempts) of the
    pass and the fail on that commit;
  * `retried_pass: true` when it passed only on a retry.

  Gates, the API, the dashboard and the report read the stored value; the report's own
  computation goes. Being flaky changes no gate by itself: it is evidence, shown wherever the
  test is, and the input to a mute (section 3).
* **The history key gains the case.** A test's cases (whatever its runner records in
  `cases[]`: ptest, oeqa, pytest, twister, JUnit, the test kit's subtests) get their own history
  key, `<test>::<case path>`, so one flaky case in a suite of 400 is visible as that case. The
  test's own key stays for the whole.
* **Flaky rate.** Per key over the window: runs, passes, fails, flaky pairs, retried passes.
  `jigworks history`, `GET /tests`, the report's test pages and the dashboard show it.

## 3. Mutes: `known_issues:` in the plan (D58)

```yaml
known_issues:
  - test: blink                 # a test id, a test::case key, or a glob (blink*, ptest::net-*)
    issue: https://github.com/acme/fw/issues/42
    owner: alice
    expires: 2027-01-15         # required; at most 90 days ahead
    match: "timeout waiting for 'LED on'"   # optional: only failures whose message contains this
    variant: hw                 # optional, as are target and station
```

* **In the run.** A failure that matches an unexpired entry is still recorded `failed`, with
  `muted: <issue>`. The test runs as always; nothing is skipped.
* **In the gate.** A muted failure counts as neither pass nor fail: the gate's result comes
  from the other jobs, and the gate lists the muted ones in its own line (`muted: blink (#42)`).
  A gate whose only failures are muted passes. A muted test that passes counts as a pass.
* **Expiry.** `jigworks check` warns 7 days before an entry expires, and again once it has.
  From then on the entry mutes nothing: the next run gates normally, so an expired mute turns
  the gate red again by itself. An entry without `expires`, or more than 90 days ahead, does
  not load.
* **Only the plan mutes.** Being in the repo, a mute is reviewed in the pull request that adds
  it, needs no service and works with `jigworks run`. `jigworks triage link` stays what it is:
  an operator's note shown next to failures, which never changes a gate. A coordinator-side
  mute (an API) can come later, as a service plug-in.

## 4. Health by scope (D56)

* **Each diagnosis says what it is about**: `scope: board | bench | link`.
  * **board**: the device itself (`flash_failed`, `image_write_failed`, `bootloader_timeout`,
    `recovery_timeout`, `unexpected_reset`, `reset_failed`, `gpio_failed`).
  * **bench**: what connects it (`power_failed`, `port_not_enumerating`, `device_gone`,
    `console_open_failed`, `tool_missing`, `tool_timeout`, `meter_failed`, `station_busy`,
    `sim_setup_failed`, `network_setup_failed`, `lease_revoked`).
  * **link**: the way to the agent (`agent_unreachable`, `agent_stopping`).

  A driver's error table (decision 0021) may give a scope; without one, the code's default
  applies, and unknown station codes are `bench`.
* **Board and bench faults count against the station**, as now, each with its code, so the
  report and the station page can tell a dying board from a bad cable. **Link faults don't**:
  they count against the agent, whose fault count and recent link faults show beside its link
  health (decision 0023). A job broken by its link is still `broken` and retried elsewhere.
* The audit's scenario becomes a test: two in-flight jobs on a link that drops leave the board
  `ready` after their canaries, with its health unchanged.

## 5. The record format, v2 (D62)

* `schema_version: "2"` adds `flaky_evidence`, `retried_pass`, `muted`, a diagnosis's `scope`,
  and case history keys. Every new field is optional.
* **v1 records are read as v2**: they load with the new fields at their defaults (not flaky
  beyond the old flag, not muted, a diagnosis's scope from its code). Nothing is migrated and
  no history is lost; v1 runs just lack the new facts. An index rebuild reads both.
* `schemas/record.schema.json` and the record-format docs describe v2 and say what v1 lacks.

## 6. The report and the dashboard

* The report's test pages: flaky rate and retried passes over the window, a trend of both by
  week, every attempt of a job rendered (not only the last), muted failures marked with their
  issue. The runs page lists a gate's muted jobs.
* The dashboard's runs show `flaky` and `muted` beside a job's status, with the same hover
  hints as the other states.

## 7. Order of work

1. Health by scope: the diagnosis scope, the station book and the agent's fault count; the
   audit's scenario as a test.
2. Record v2: the new fields, v1 read as v2, the schema.
3. Flaky, stored: the plan's `flaky:` window, the look-back at record time, the case history
   key; history and the API read it.
4. Mutes: `known_issues:` in the plan and `jigworks check`; gates honour them.
5. The report and the dashboard.
6. Docs (plan format, record format, a guide section), CHANGELOG.
7. The bench: criterion 5 with a deliberately flaky demo test (it shows up flaky, gets muted,
   and turns the gate red again when the mute expires); criterion 6's health half with a
   network drill like `notes/evidence/net-drill-*`.

## 8. Not in M4

* A coordinator-side mute, and muting from the dashboard.
* Automatic actions on flakiness: retrying flaky tests more, or muting them, by itself.
* Quarantining a test (as stations are): a mute is the only way a test stops gating.

## 9. Questions for the maintainer (answered Dec 16 2026)

1. Flaky rule: **same commit, within a window**, and the window is the user's to set: the
   plan's `flaky:` (defaults 20 runs, 14 days), per project with per-test overrides.
2. A muted failure in a gate: **neither pass nor fail**, listed.
3. Triage and plan mutes: **kept separate**; only the plan mutes.
4. v1 records: **read as v2**, nothing skipped.

## 10. Decisions made during the work

1. **A teardown the link stopped is the link's.** The bench case of audit 6.1 showed it: a
   network cut gives `agent_unreachable` and then `teardown_failed` (the teardown couldn't
   reach the agent either). Teardowns now return their error code, through the agent too, and
   `teardown_failed` takes the `link` scope when the code was a link code.
2. **Link faults per agent are a count, not a score.** The daemon counts jobs a link broke per
   agent over the last day (`link_faults` in `GET /status`), beside the link health decision
   0023 measures. A station whose job its link broke still goes `suspect` and runs its canary
   (it may have been left powered), but its fault rate doesn't move.
3. **A dirty tree is recorded.** "Same commit" means nothing for a run of a working tree with
   changes, so a run records `dirty` (in the run record and the index) and such runs are no
   evidence either way. A run given a commit is checked out clean.
4. **Case evidence comes from the records.** The index keeps only the cases that didn't pass
   (a ptest suite has thousands), so a case's past passes aren't in it. The look-back reads the
   window's records of the same commit instead: re-runs of one commit are few.
5. **A flaky failure is flaky too.** The verdict is stored on whichever side comes last: a
   failure on a commit that passed earlier is `flaky`, as is a pass after a failure.
   `retried_pass` is only the in-job case.
6. **Mutes match failed only, and a case mute needs every failing case.** `broken` is the lab's
   and already counts apart. A `test::case` entry mutes a job only when each failing case
   matches it, so a different failure in the same suite still turns the gate red. `expires` is
   the last day it mutes, in UTC. A job behind a muted failure (`needs:`) didn't run: its gate
   result is `unknown`, not `failed`.
7. **The failure message is left alone.** A muted record says so in `muted`, not by appending
   to its message, which triage rules and `match:` read.
8. **A canary after a link outage first ends the agent's dead leases.** The bench's link drill
   (the Pi agent frozen for 60 s during a job) left the board's fault rate at 0 and gave the
   agent the fault, but still quarantined the board: the coordinator's canary arrived 8 s after
   the agent resumed, before its expiry loop had ended the dead job's lease, and failed on the
   agent's own station lock. The agent's canary now ends leases whose heartbeats stopped before
   it takes the lock, and a canary refused as busy (409, `station_busy`) gives no verdict on the
   board, like a link fault. Rerun after the fix: both boards back to ready, fault rate 0
   ([evidence](../evidence/m4-flaky-and-link-20261216.json)).
9. **The index is version 4**: `run.dirty`; `job.retried_pass`, `job.flaky_cases` (JSON) and
   `job.muted`; `diagnosis.scope`; an index on case paths. Rows from before read as clean, not
   retried, not muted, with a scope from the code.

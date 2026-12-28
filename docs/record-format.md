---
description: The files HIL Lab writes for every test, build, run and station, and how to read them with your own tools.
---

# Record formats

Every result HIL Lab produces is a plain file you can read, archive or process with your own
tools. Each attempt at a test or build writes a test record, each run writes a run record, and
each station keeps a history of what happened to it. The index that the CLI, API and report
query (SQLite's `index.db`, or PostgreSQL) is built from these files, and `hil index rebuild`
(`hil` is an alias for `hillab`) recreates it from them at any time. The JSON Schemas are in
[`schemas/`](https://github.com/hillab-dev/hillab/tree/main/schemas).

## An example

Here is a trimmed `record.json` for an attempt whose board stopped answering partway through. The
test sends `ping` over the console every 100 ms and expects `pong` within 2 s; one reply was late,
so the attempt carries a `station` diagnosis and its status is `broken`: the lab's problem, not the
code's. The job ran again on another station.

```json
{
  "schema_version": "2",
  "kind": "test",
  "test_id": "hillab-demo/stability",
  "job_id": "j_01MA5BF9PE7713C851AFHQ5WZC",
  "attempt": 2,
  "run_id": "r_01MA5BF938X0RSJWEGAM3H25GJ",
  "variant": "hw",
  "provider": "lab",
  "runner": "pytest",
  "dut_id": "probe:000683612121",
  "station_id": "my-bench/nrf52840dk-a",
  "target": "nrf52840dk/nrf52840",
  "artifact": "sha256:04dd509613d50faae1fd17d2b135dee9439271dbdccf90062664e5e1897b506b",
  "status": "broken",
  "started_at": "2026-12-18T19:54:55.991Z",
  "duration_ms": 64477,
  "message": "test_stability.py::test_sustained_ping: did not see 'pong' within 2s (console silent while waiting; last output: '\\r\\n')",
  "phases": [
    {
      "name": "test_stability.py::test_sustained_ping", "kind": "main", "result": "error",
      "duration_ms": 56709, "message": "did not see 'pong' within 2s (...)"
    }
  ],
  "diagnoses": [
    {
      "code": "console_went_silent",
      "kind": "station",
      "scope": "board",
      "message": "did not see 'pong' within 2s (console silent while waiting; last output: '\\r\\n')",
      "phase": "test_stability.py::test_sustained_ping"
    }
  ],
  "attachments": ["attachments/console-dut.log", "attachments/driver-actions.log", "attachments/pytest.log"]
}
```

## Where the files live

```text
results/
  runs/<run-id>/
    run.json                 # RunRecord: trigger, commit, plan hash, jobs, gates, outcome
    provenance.json          # commit, west manifest lock, SDK and tool versions, flags, builder,
                             # environments (kind -> key, lock, source, what the plan named)
    jobs/<job-id>/
      repro.sh               # the equivalent `hil run` invocation
      attempts/<n>/
        record.json          # TestRecord (tests and builds share the shape)
        attachments/         # console-<role>.log, driver-actions.log, build.log, your files
  stations/<station>/history.jsonl
artifacts/sha256/<ab>/<hash>  # content-addressed files; a build's artifact id hashes its manifest
```

Every attempt keeps its own record, so a job that was retried has one `attempts/<n>/` directory
per try.

## Test record

Tests and builds use the same record. `kind` tells them apart.

| Field | Meaning |
| --- | --- |
| `schema_version` | `"2"`, or `"1"` for older records (see [Compatibility](#compatibility)) |
| `kind` | `test` or `build` |
| `test_id` | `<plan>/<test>`, or `<plan>/build:<build>` for a build |
| `job_id`, `attempt`, `run_id` | Which job, which try of it, and which run it belongs to |
| `variant`, `provider`, `runner`, `target`, `seed` | Where and how it ran |
| `params` | The test's `params:` with its variant's applied over them, so the record shows exactly what the test was told |
| `station_id`, `dut_id`, `artifact` | What it ran on, and what it ran |
| `started_at`, `duration_ms`, `message` | When it started, how long it took, and a one-line summary of what went wrong, if anything |
| `status` | `passed`, `failed` (the code), `broken` (a station, infrastructure or test defect) or `skipped` |
| `marginal` | It passed, but within marginal limits |
| `flaky`, `flaky_evidence` | The test both passed and failed on the same commit within the plan's `flaky:` window, counting this attempt. The evidence names the other side: run ids, or `attempt N` |
| `flaky_cases[]` | Case paths that are flaky on the same terms: a ptest, oeqa or Unity case, or a subtest |
| `retried_pass` | It passed only on a retry (`retries:`) after failing in the same job |
| `muted` | Set on a failure that a plan `known_issues:` entry mutes, to the entry's issue. The status is still `failed`, but gates count it neither way |
| `phases[]` | One entry per phase (see below) |
| `measurements[]` | See below |
| `cases[]` | The runner's results tree: groups, with leaves that have `status`, `duration_ms` and `message`. For the HIL Lab test kit, there is one group per subtest, with its phases as leaves |
| `diagnoses[]` | `code`, `kind` (`station`, `code`, `test` or `info`), `message`, `phase`, and for a station diagnosis its `scope` and, when shared equipment was at fault, `equipment` (see below) |
| `attachments` | Files attached to the attempt as a whole |
| `artifacts` | Build records only: each artifact's path, mapped to its `sha256:` id |
| `labels` | `owner` and `severity` |
| `environment` | Toolchain, host and lab, plus `place` (see below) |

### Phases

Each entry in `phases[]` has:

- `name`, and `kind`: `setup`, `main` or `teardown`. A test kit test names its phases; a pytest
  test records one `main` phase per test function, named by its node id
  (`test_stability.py::test_sustained_ping`).
- `subtest`: the subtest the phase belongs to, such as `wifi`, or `radio/wifi` when subtests are
  nested. It is absent outside subtests.
- `result`: `continue`, `stop`, `repeat`, `skip`, `fail` or `error`. A phase that returned
  `FAIL_AND_CONTINUE` is recorded as `fail`. `stop` ended the test and failed it.
- `duration_ms`, `measurements[]` and `attachments[]`.
- `series_started_at`: for each meter or monitor series in `attachments[]`, the UTC time its CSV's
  `t_s` counts from. A meter's is when it took its first sample, by the clock of the host the meter
  is on. A monitor's is when it started, by the clock of the host the test ran on, as in the
  phase's `started_at`. Those can be two hosts, and their clocks aren't synchronized.

### Measurements

A measurement has a `value` in SI base units (`unit`), a `display_unit`, its `validators`, its
`marginal` limits, an `outcome`, and `limit_source`, which says whether the limit came from the
test or the plan.

Two kinds of measurement carry more than one value. In both, `value` is empty.

- A measurement with `dimensions` has `points[]`, one per coordinate measured. Each point has
  `at` (dimension to coordinate), `value`, `outcome` and `is_marginal`. The measurement's
  `outcome` is `fail` if any point is.
- A measurement from a monitor has `samples` (the count), a `summary` (`min`, `max`, `mean` and
  `p99`, in SI units) and `series`, the attachment path of a CSV with columns
  `t_s,<name>_<unit>`. Its `outcome` is `fail` if any sample broke a limit.

### Diagnoses and scope

A station diagnosis also has a `scope`, which says what part of the lab was at fault:

| Scope | Meaning |
| --- | --- |
| `board` | The device itself |
| `bench` | What connects it: hub, cable, host, tools |
| `link` | The way to its agent. This counts against the agent, not the station |
| `equipment` | Shared equipment several stations sit behind, named in the diagnosis's `equipment` field (such as `bench-pi/hub:1-1.2`). This counts against that equipment, not the station's health |
| `image` | The image doesn't fit the station, such as firmware with no RTT on a station whose console is RTT (`no_rtt_block`). The job is retried on another station, and it doesn't count against this one's health |

A station diagnosis of any scope still makes the station `suspect` until its canary passes, so
a canary has checked it before it takes another job.

### How the status is decided

1. Any `station` or `test` diagnosis makes the attempt `broken`.
2. Otherwise, any failed phase, failed measurement or `code` diagnosis makes it `failed`.
3. Otherwise it `passed`.

### Where it ran

`environment.place` records where a build or simulated test ran: `kind` (`host` or
`container`), `os` and `arch`. A run under emulation adds `emulated: true`, `host_arch` and
`emulator` (the container engine). A lab test has no `place`, because it always runs on its
station's host.

## Run record

`run.json` summarizes the whole run.

`outcome` is one of:

| Outcome | When |
| --- | --- |
| `passed` | Every gate passed |
| `failed` | A gate failed |
| `incomplete` | No gate failed, but at least one is unknown |
| `queued`, `running` | The run hasn't finished |
| `awaiting_approval` | An untrusted run whose jobs are waiting for a maintainer |
| `error` | The run never started |

The other fields:

- `jobs[]` summarizes each job: its status, attempts, station and diagnoses, and its `novelty`
  (`new`, `persistent` or `new (no baseline)`). It also carries `flaky`, `flaky_evidence`,
  `flaky_cases`, `retried_pass` and `muted` as they are on the job's last attempt.
- `gates[]` holds each gate's result, its reasons, and `muted`: the muted failures it counted
  neither way.
- `baseline_run` names the run this one was compared with.
- `ci_url` is the CI job that submitted the run, when `hil submit` found one (see
  [Running from your CI](ci-submit.md#link-back-to-the-ci-job)). It is always an `http` or `https`
  URL. The coordinator refuses any other value, and any URL with spaces, quotes, angle brackets,
  parentheses, backticks or pipes.
- `trigger` says what started the run: `manual`, `poller`, `hook`, `api`, `schedule`,
  `approval`, `repro`, `submit`, or `import` for results from your own CI
  ([bring results from your CI](import-results.md)).
- `imported`, on an imported run only: `format` (`junit`), the `key` its CI jobs shared, the
  `files` it was given in order, and `last_at`, when the last one came. Its jobs have no
  station, one attempt each, and `variant_kind: imported`.

## Station history

`stations/<station>/history.jsonl` has one line per event, with these fields:

| Field | Meaning |
| --- | --- |
| `at` | When it happened |
| `kind` | What happened |
| `from`, `to` | The station's state before and after |
| `job_id` | The job, or `lease:<who>` for a person's lease |
| `detail` | More about the event |
| `cause` | Only when the station's agent, not the station, was the reason: `agent_unreachable` or `agent_stopping` |
| `agent` | The agent that `cause` or an `agent_back` event names |

The index stores each line as a `station_event`. When the state changed, its kind is written
`<kind>-><state>`, for example `lease->leased`, `end_lease->resetting` or
`canary_fail->suspect`.

Some events don't change the state, so `from` equals `to`:

| Kind | When |
| --- | --- |
| `hold` | A Linux station is kept for its run's next job (lease reuse). `job_id` is the job that passed |
| `hold_end` | No next job took the station, so it is no longer kept. The known-good image is written next |
| `restore` | After an ordinary job, the known-good image is being written back. `job_id` is the job |
| `known_good` | The known-good image was written back. `detail` is `ok`, the canary's message, or `error: ...` |
| `agent_back` | The station's agent answers again after it was unreachable. Its canary runs next |

Older lines have no `cause` or `agent`. The report recognises their outages by `detail`:
`agent <name> unreachable`, or a detail that ends in `its agent is unreachable`.

The station timeline in [history](history.md) draws a `held` band from `hold` to the next lease
or `hold_end`, and a `restoring` band from `hold_end` or `restore` to `known_good`.

## CLI JSON

Every command's `--json` output has the same envelope:

```json
{"schema": "hillab.cli.<command>/1", "ok": true, "data": ...}
```

`ok` is a boolean, and `data` holds the command's own result.

## Compatibility

This version of HIL Lab writes `schema_version: "2"`. Version 2 added the fields that track flaky
tests: `flaky_evidence`, `flaky_cases`, `retried_pass`, `muted`, and a station diagnosis's
`scope`. Every one of them is optional, so version 1 records (`schema_version: "1"`) still load
as they are. Their new fields take their defaults, and a station diagnosis's scope is worked out
from its code.

Run records written before `ci_url` existed have none, and load as they are.

Station histories written before the `hold`, `hold_end`, `restore` and `known_good` events
existed show lease reuse only as a reused lease, with no `held` band.

# Record formats (v1)

Results are files; the SQLite index (`index.db`) is rebuilt from them with
`jigworks index rebuild`. Schemas: [`schemas/`](https://github.com/jigworks-dev/jigworks/tree/main/schemas).

```
results/
  runs/<run-id>/
    run.json                 # RunRecord: trigger, commit, plan hash, jobs, gates, outcome
    provenance.json          # commit, west manifest lock, SDK and tool versions, flags, builder,
                             # environments (kind -> key, lock, source, what the plan named)
    jobs/<job-id>/
      repro.sh               # the equivalent `jigworks run` invocation
      attempts/<n>/
        record.json          # TestRecord (tests and builds share the shape)
        attachments/         # console-<role>.log, driver-actions.log, build.log, your files
  stations/<station>/history.jsonl
artifacts/sha256/<ab>/<hash>  # content-addressed files; a build's artifact id hashes its manifest
```

## Test record

| Field | Meaning |
| --- | --- |
| `test_id` | `<plan>/<test>` (builds: `<plan>/build:<build>`) |
| `job_id`, `attempt`, `run_id` | Identity; every attempt keeps its own record |
| `variant`, `provider`, `runner`, `target`, `seed` | Where and how it ran |
| `station_id`, `dut_id`, `artifact` | What it ran on, and what it ran |
| `status` | `passed`, `failed` (the code), `broken` (station, infrastructure or test defect), `skipped` |
| `marginal`, `flaky` | Passed within marginal limits; passed after failing on the same artifact |
| `phases[]` | `name`, `kind` (setup/main/teardown), `subtest` (`wifi`, or `radio/wifi` when nested; absent outside subtests), `result` (continue/stop/repeat/skip/fail/error), `duration_ms`, `measurements[]`, `attachments[]` |
| `measurements[]` | `value` in SI base units (`unit`), `display_unit`, `validators`, `marginal`, `outcome`, `limit_source` (test/plan) |
| `phases[].measurements[]` from a monitor | `samples` (count), `summary` (`min`, `max`, `mean`, `p99`, SI), `series` (attachment path of a `t_s,<name>_<unit>` CSV). `value` is empty; `outcome` is `fail` if any sample broke a limit |
| `cases[]` | Runner results tree: groups → leaves with `status`, `duration_ms`, `message`. For the Jigworks test kit, one group per subtest with its phases as leaves |
| `diagnoses[]` | `code`, `kind` (station/code/test/info), `message`, `phase` |
| `labels`, `environment` | Owner/severity; toolchain, host, lab; `place`, where it ran ([decision 0009](decisions/0009-tool-placement.md)): `kind` (`host` or `container`), `os`, `arch`, and for a run under emulation `emulated: true`, `host_arch` and `emulator` (the container engine). A lab test has none: it ran on its station's host |

Status rules: any `station` or `test` diagnosis → `broken`; else any failed phase, measurement or
`code` diagnosis → `failed`; else `passed`.

## Run record

`outcome` is `passed`, `failed` or `incomplete` (no gate failed, some unknown); `queued`,
`running` and `error` while not finished. `jobs[]` summarises each job (status, attempts,
station, diagnoses, `novelty`: `new`, `persistent` or `new (no baseline)`); `gates[]` holds each
gate's result and reasons; `baseline_run` names the comparison run.

## Station history

`stations/<station>/history.jsonl` has one line per event: `at`, `kind`, `from` and `to` (the
station's state before and after), `job_id` (the job, or `lease:<who>` for a person's lease) and
`detail`. The index keeps each as a `station_event`, its kind written `<kind>-><state>` when the
state changed (`lease->leased`, `end_lease->resetting`, `canary_fail->suspect`).

Events that change no state ([decision 0017](decisions/0017-fair-share-and-production-store.md),
section 4.7), so `from` equals `to`:

| Kind | When |
| --- | --- |
| `hold` | A Linux station kept for its run's next job (lease reuse); `job_id` is the job that passed |
| `hold_end` | The hold ended without the next job taking it; the known-good image is written next |
| `restore` | After an ordinary job, the known-good image is being written back; `job_id` is the job |
| `known_good` | The known-good image was written back: `detail` is `ok`, the canary's message, or `error: ...` |

The timeline ([history](history.md)) draws a `held` band from `hold` to the next lease or
`hold_end`, and a `restoring` band from `hold_end` or `restore` to `known_good`. Holds from before these
events existed show only as a lease reused.

## CLI JSON

Every `--json` output is `{"schema": "jigworks.cli.<command>/1", "ok": bool, "data": ...}`.

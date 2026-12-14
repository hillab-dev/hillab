# History and the timeline

Jigworks keeps every attempt's record, so it can answer "how has this test done lately?" and
"what were the stations doing?" without a script over `run.json` files. The answers come from
one query layer ([decision 0017](decisions/0017-fair-share-and-production-store.md), section 4),
shared by the CLI, the HTTP API, the MCP server and the static report.

## Projects, not plan names

History is grouped by **project**: the repo's name in `config.yaml` (`repos: - name:`), else the
last part of its URL. A plan's `name` can change in a pull request, and two repos can use the
same one, so it never decides whose history a run joins. A test's history has one **series**
per (project, variant, target).

A test is named by its id in the plan (`smoke`), or `<plan>/<test>` (`demo/smoke`) for the runs
of one plan name only. In API paths write `~` for `/` (`/tests/demo~smoke/history`).

## `jigworks history`

```
jigworks history [TEST] [--variant V] [--target T] [--project P] [--lab L] [--station S]
                 [--ref R] [--event E] [--since 7d] [--until T] [--runs FILE] [--limit 50]
                 [--failures] [--measurement phase.name] [--url URL] [--json] [--home H]
```

With no TEST, a summary: a tally of the runs by outcome, then one line per test series.

| Column | Meaning |
| --- | --- |
| RUNS | Jobs counted (one per run); `+`: there were more than `--limit` |
| PASS | passed / (passed + failed) |
| PASSED, FAILED, BROKEN | Final job statuses; `broken` is the lab's |
| RETRIED, FLAKY | Took more than one attempt; passed after failing on the same artifact |
| MEDIAN | Median duration of the passing jobs' final attempts |
| EMULATED | Runs under emulation, kept out of the other columns ([decision 0009](decisions/0009-tool-placement.md)) |
| LATEST | The newest job's status |

`--failures` adds every job that didn't pass, newest first: its run, key, status, reason,
stations, attempts and diagnosis codes. With `--runs FILE` (run ids, one per line or separated
by spaces or commas, `#` comments allowed), that is a soak's tally:

```
jigworks history --runs soak-runs.txt --failures
```

One answer holds at most 500 test series (`truncated` in the JSON) and 1000 failures, the
newest (`failures_truncated`); narrow the window, the project or the runs for the rest. The run
tally counts every run in the window (or the list). Over `--url` a run list holds at most 1000
ids; run a longer soak's list on the coordinator itself (no `--url`), which reads its index
directly.

With a TEST, its rows, newest first: run, start, commit, status, attempts with the station of
each, duration, up to four measurement values, diagnoses; then each station's attempts, passes,
failures and median duration.

| Filter | Meaning |
| --- | --- |
| `--since`, `--until` | An ISO time (`2026-12-01`, `2026-12-01T10:00:00Z`, `2026-12-01T12:00:00+02:00`; no zone is UTC) or an age (`30m`, `24h`, `7d`), on the run's start. The summary's default is the last 7 days (none with `--runs`) |
| `--project` | A project's runs (its repos') |
| `--lab`, `--station` | Jobs whose final attempt ran there |
| `--ref`, `--event` | Runs of that ref, or that event (`push`, `nightly`, ...) |
| `--limit` | Rows per series, newest first (default 50, at most 500) |
| `--measurement` | Measurements to show (`phase.name`, repeatable); default the 20 most frequent per series. Only numbers from the final attempt; text values and monitors are left out |

Locally (no `--url`), it reads this machine's index: the operator's view, everything. With
`--url`, it asks a coordinator's API with `JIGWORKS_TOKEN` or the session from
`jigworks login`, and shows what that caller may see. `--json` gives the same document either
way.

## `jigworks timeline`

```
jigworks timeline [--since 24h] [--until T] [--lab L] [--station S] [--project P]
                  [--url URL] [--json] [--home H]
```

The stations' use over a window (default the last 24 hours, at most 7 days and the newest 5000
attempts): each lane's busy and held share, then its states and attempts in time order. Lanes
are stations, plus `builds`, `host` and `emulated` for jobs that ran on no station.

| Band | From, to |
| --- | --- |
| `leased` | A job's or a person's lease (`by`: who), to its end |
| `resetting` | The lease's end, to the station's teardown passing |
| `held` | A Linux station kept for its run's next job (lease reuse), to that job's lease or the hold's end |
| `restoring` | The hold's end, to the known-good image written back |
| `suspect`, `quarantined`, `drained` | The station's state, with the reason |

Busy time is an attempt or a lease on the station; held time, the `held` bands. A state in force
when the window starts (a station quarantined last week, a restore still running) is shown from
the start. So is an attempt that started up to a day before the window and ran into it: bars and
busy time are clipped to the window (a bar's `duration_ms` stays the attempt's own).

`--project` shows only that project's attempts the caller sees whole, and the stations they
used: a project the caller can't read looks like one with no runs.

## Who sees what

Over the API (and so with `--url` and the MCP server), each caller sees what its token or roles
allow ([decisions 0014](decisions/0014-labs.md) and
[0016](decisions/0016-identity-secrets-audit.md)):

* a project's runs whole, if it may read the project;
* another project's jobs whose final attempt ran on the stations of a lab whose jobs it may see
  (a token restricted to labs, a lab's admin), as the run pages judge them. Such a job is
  whole in the timeline on every lane the caller sees; in its history, a try on a station the
  caller can't see keeps its status and times but not the station's name;
* on a station it can see, another project's attempt as a `busy` bar: the lane and the times,
  nothing else. Stations it can't see aren't shown; nor are other projects' builds;
* a test with no run it may see is a 404.

Admins and the Unix socket see everything, as the static report does.

## The API and MCP

| Route | Returns |
| --- | --- |
| `GET /tests` | The summary (`since`, `until`, `ref`, `event`, `project`, `lab`, `station`, `run` repeated up to 1000 times, `limit`, `failures`) |
| `GET /tests/{test_id}/history` | A test's series (the same filters, plus `variant`, `target`, `measurement` repeated) |
| `GET /timeline` | The timeline (`since`, `until`, `lab`, `station`, `project`) |

All need the `read` scope; the fields are in the [API reference](api.md#history). `GET
/runs?project=` takes a project the same way. The MCP server's `test_history` and
`station_timeline` tools call these, with the same filters but `run` and `measurement`
([MCP](mcp.md)).

## The static report

`jigworks report` stays the operator's whole view: a test page per series (project, test,
variant, target), and a timeline with the held and restoring bands behind the bars
([the report](operating.md#the-report)).

---
description: See how a test has done over time and what each station was doing, from the command line, the API or the report.
---

# History and the timeline

HIL Lab keeps the record of every attempt, so it can tell you how a test has done lately and
what the stations were doing, without a script over `run.json` files. The CLI, the HTTP API,
the MCP server and the static report all get their answers from the same queries, so they
agree.

## A test's history

To see how every test has done over the last 7 days, run `hil history` (`hil` is an alias for
`hillab`):

```sh
hil history
```

To see one test:

```sh
hil history smoke
```

To see every job that didn't pass, newest first:

```sh
hil history --failures
```

Run on the coordinator, `hil history` reads that machine's index and shows everything. That's
the operator's view. From anywhere else, add `--url` to ask a coordinator's API. It uses
`HILLAB_TOKEN` or the session from `hil login`, and shows only what that caller may see. Add
`--json` to get the same document as JSON either way.

### How history is grouped

History is grouped by project. A project's name is the repo's `name` in `config.yaml`
(`repos: - name:`), or the last part of the repo's URL if it has no name. The plan's `name`
doesn't decide this: it can change in a pull request, and two repos can use the same one.

Within a project, a test has one series for each variant and target.

You name a test by its id in the plan (`smoke`). To limit it to the runs of one plan name, write
`<plan>/<test>` (`demo/smoke`). In API paths, write `~` in place of `/`
(`/tests/demo~smoke/history`).

### The summary

With no test named, `hil history` prints a tally of the runs by outcome, then one line per
test series:

| Column | Meaning |
| --- | --- |
| RUNS | Jobs counted (one per run); `+`: there were more than `--limit` |
| PASS | passed / (passed + failed) |
| PASSED, FAILED, BROKEN | Final job statuses; `broken` is the lab's |
| RETRIED, FLAKY | Took more than one attempt; passed after failing on the same artifact |
| MEDIAN | Median duration of the passing jobs' final attempts |
| EMULATED | Runs under emulation, kept out of the other columns |
| LATEST | The newest job's status |

`--failures` adds every job that didn't pass, newest first, with its run, key, status, reason,
stations, attempts and diagnosis codes.

### One test

With a test named, `hil history` prints its rows, newest first. Each row has the run, start
time, commit, status, the attempts with the station of each, the duration, up to four
measurement values, and the diagnoses. After the rows comes a summary per station: attempts,
passes, failures and median duration.

### One case

A pytest file, a Twister suite or a ptest run is one test with many cases. To follow a single
case, add `--case` with its path:

```sh
hil history smoke-pytest --case tests/test_boot.py/test_boot
```

The end of the path is enough when only one case path ends that way:

```sh
hil history smoke-pytest --case test_boot
```

If the name matches several paths, the command lists them so you can pick one.

Each row is a run whose job recorded the case in its final attempt. It shows the case's
status, its attempts, the stations, the case's own duration and its message. The summary has
the same figures as a test's, overall and per station: pass rate, first-try passes, retries,
flaky runs, `broken` and the median duration.

How a case is counted:

* In an attempt that ended `broken`, the case is `broken` too, even if its runner said it
  failed. A lab fault says nothing about the code, so it stays out of the pass rate. The JSON
  keeps what the runner said in `recorded`, and the text output shows it as `broken (ran:
  failed)`.
* A case is flaky in a run when that job's record lists it in its flaky cases (see
  [flaky tests](flaky-tests.md)). A retried pass means an earlier attempt of the job failed
  this case and the last one passed it.
* `--limit` counts the test's runs, so a case that didn't run every time has fewer rows. The
  runs it was missing from are counted in `absent`.

### Tallying a soak

To tally a soak, list its run ids in a file and pass it with `--runs`. Put one id per line, or
separate them with spaces or commas. `#` starts a comment.

```sh
hil history --runs soak-runs.txt --failures
```

### Options

```text
hil history [TEST] [--variant V] [--target T] [--project P] [--lab L] [--station S]
                 [--ref R] [--event E] [--since 7d] [--until T] [--runs FILE] [--limit 50]
                 [--failures] [--measurement phase.name] [--case PATH] [--url URL] [--json]
                 [--home H]
```

| Filter | Meaning |
| --- | --- |
| `--since`, `--until` | An ISO time (`2026-12-01`, `2026-12-01T10:00:00Z`, `2026-12-01T12:00:00+02:00`; no zone is UTC) or an age (`30m`, `24h`, `7d`), on the run's start. The summary's default is the last 7 days (none with `--runs`) |
| `--project` | A project's runs (its repos') |
| `--lab`, `--station` | Jobs whose final attempt ran there |
| `--ref`, `--event` | Runs of that ref, or that event (`push`, `nightly`, ...) |
| `--limit` | Rows per series, newest first (default 50, at most 500) |
| `--measurement` | Measurements to show (`phase.name`, repeatable); default the 20 most frequent per series. Only numbers from the final attempt; text values and monitors are left out |
| `--case` | One case of the test: its path, or the end of it if only one path ends that way. Goes with a TEST, not with `--measurement` |

### Limits

One answer holds at most 500 test series and 1000 failures, the newest ones. The JSON marks a
cut with `truncated` and `failures_truncated`. To see the rest, narrow the window, the project
or the list of runs. The run tally always counts every run in the window or the list.

Over `--url`, a run list can hold at most 1000 ids. For a longer soak, run the command on the
coordinator itself without `--url`, where it reads the index directly.

## The station timeline

`hil timeline` shows how the stations were used over a window. The default window is the
last 24 hours. It can be at most 7 days and covers the newest 5000 attempts.

```text
hil timeline [--since 24h] [--until T] [--lab L] [--station S] [--project P]
                  [--url URL] [--json] [--home H]
```

Each lane is a station. There are also lanes named `builds`, `host` and `emulated` for jobs
that ran on no station. For each lane the timeline shows its busy and held share of the window,
then its states and attempts in time order.

| Band | From, to |
| --- | --- |
| `leased` | A job's or a person's lease (`by`: who), to its end |
| `resetting` | The lease's end, to the station's teardown passing |
| `held` | A Linux station kept for its run's next job ([lease reuse](linux-boards.md#sharing-a-board-between-tests)), to that job's lease, or until no job takes it |
| `restoring` | The end of a job, or of a `held` band no job took, to the known-good image written back |
| `suspect`, `quarantined`, `drained` | The station's state, with the reason |

Busy time is time with an attempt or a lease on the station. Held time is the `held` bands.

A state already in force when the window starts is shown from the start of the window. Examples
are a station quarantined last week or a restore still running. The same goes for an attempt
that started up to a day before the window and ran into it. Bars and busy time are clipped to
the window, but a bar's `duration_ms` stays the attempt's full duration.

`--project` shows only that project's attempts that the caller can see in full, and the
stations they used. A project the caller can't read looks like a project with no runs.

## Who sees what

Over the API, and so also with `--url` and through the MCP server, each caller sees what its
token or roles allow:

* A project's runs, in full, if the caller may read the project.
* Another project's jobs whose final attempt ran on stations of a lab whose jobs the caller may
  see. This applies to a token restricted to labs, or to a lab's admin, and follows the same
  rules as the run pages. Such a job appears in full in the timeline, on every lane the caller
  sees. In its history, an attempt on a station the caller can't see keeps its status and
  times, but not the station's name.
* On a station the caller can see, another project's attempt appears as a `busy` bar showing
  only the lane and the times. Stations the caller can't see aren't shown, and neither are
  other projects' builds.
* A test with no run the caller may see returns 404.

Admins and the Unix socket see everything, as the static report does.

## Explain a job

To see why one job didn't pass, give its id, from the run's page in the report or
`hil status <run-id>`:

```sh
hil explain j_01MA5BF9PE7713C851AFHQ5WZC
```

It prints, from what HIL Lab recorded:

* The failing phases, with each measurement that was out of limits next to its value in the last
  pass, the failing cases, and the diagnoses.
* The console around the failure. If its lines carry no times, or the job is a build, the end of
  the log.
* The last comparable pass: the newest earlier one of the same project, test, variant and target,
  on the same ref if there is one.
* What changed since that pass: the commit, station, artifact, tools, environment and build flags.
* For a skipped test, the build it waited on.

It doesn't name a cause: a change listed there may have nothing to do with the failure. Its notes
say what is missing, such as a test that has never passed.

If a job had several attempts, it describes the last one that didn't pass. Use `--attempt` for
another, and `--lines` for more or less of each log (60 by default, at most 500). `--url` and
`--json` work as they do for `hil history`. HIL Lab's own tokens are removed from the text, and
so are the [secrets](secrets.md) it gave the job.

A caller who sees the job only through a lab doesn't get the comparison of tools, environment and
build flags, or the build a skipped test waited on.

## The API and MCP tools

| Route | Returns |
| --- | --- |
| `GET /tests` | The summary (`since`, `until`, `ref`, `event`, `project`, `lab`, `station`, `run` repeated up to 1000 times, `limit`, `failures`) |
| `GET /tests/{test_id}/history` | A test's series (the same filters, plus `variant`, `target`, `measurement` repeated). With `case`, one case's series instead |
| `GET /jobs/{job_id}/explain` | The evidence behind a job (`attempt`, `lines`) |
| `GET /timeline` | The timeline (`since`, `until`, `lab`, `station`, `project`) |

All of them need the `read` scope. The fields are in the [API reference](api.md).
`GET /runs?project=` takes a project the same way.

The MCP server's `test_history`, `station_timeline` and `explain_job` tools call these routes. They
take the same filters, `case` included, except `run` and `measurement` (see [MCP](ai-tools.md#mcp-server)).

## The static report

`hil report` is the operator's complete view. Its overview charts the last `report.history`
runs: status per run, failures by cause, durations, retries and flaky tests. Each series
(project, test, variant, target) has a test page, and a case in a series can have a page of
its own with the history `hil history --case` gives. In a series of more than 100 cases, only
the cases that failed, broke, were flaky, passed only on a retry or changed status get one.
When the runner records when each case started and ended, as the pytest runner does, a case
page shows the console log lines from while the case ran. The timeline has the held and
restoring bands behind the bars. See [running a lab](operating.md#the-report).

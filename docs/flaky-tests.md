# Flaky tests

A flaky test is one that both passed and failed on the same code. Jigworks decides this when
each job ends and stores it, so gates, `jigworks history`, the API, the dashboard and the
report all say the same thing ([decision 0024](decisions/0024-flaky-tests.md)).

## What counts

A test is **flaky** when, for the same test, variant and target, it passed and failed on the
**same commit** within the plan's window: its last 20 runs, none older than 14 days, unless the
plan says otherwise.

```yaml
flaky: { runs: 50, days: 30 }    # the plan's window
tests:
  - id: radio
    flaky: { runs: 10 }          # one test's own
```

* A pass on a retry (`retries:`) is flaky by itself, and stored `retried_pass`.
* `broken` never counts: that is the lab, not the test.
* A run from a working tree with uncommitted changes is no evidence: its code isn't the commit's.
* A suite's cases are judged one by one too (ptest, oeqa, pytest, twister and JUnit results,
  and the test kit's subtests), so one flaky case among hundreds is named: the record's
  `flaky_cases`.

Being flaky changes no gate by itself: a flaky failure still fails. It is evidence, shown
wherever the test is, with the runs that disagree.

## Seeing it

* `jigworks history <test>`: flaky count and rate, passes only on retry, and the flaky cases.
* The report's test page: the same, a flaky-rate-by-week chart, the evidence on the latest
  attempt, and every attempt of the job.
* The dashboard: **flaky**, **passed on retry** and **muted** beside a job's status.

## Muting a known issue

While a flaky test is being fixed, mute it in the plan so it doesn't hold up everyone else:

```yaml
known_issues:
  - test: radio
    issue: https://github.com/acme/fw/issues/42
    owner: alice
    expires: 2027-01-15
    match: "timeout waiting for 'link up'"   # optional: only this failure
```

The test still runs and is recorded `failed`, with `muted: <issue>`. Gates count it neither way
and list it. When the date passes the entry mutes nothing, so the gate turns red again by
itself if the test still fails. `jigworks check` warns a week before. The full syntax is in the
[plan format](plan-format.md#known_issues).

A mute lives in the plan, so it is reviewed in the pull request that adds it and works with
`jigworks run` as well as a coordinator. `jigworks triage link` is different: an operator's note
shown next to failures, which never changes a gate.

## Lab faults are not flaky tests

A board that won't flash, a stuck hub port or a dropped link to an agent is `broken`, retried on
another station, and counted against the station (board and bench faults) or the agent (link
faults): see [station states](inventory-format.md#station-states).

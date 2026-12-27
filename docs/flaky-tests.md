---
description: How HIL Lab decides that a test is flaky, what counts as evidence, and how to mute one while you fix it.
---

# Flaky tests

A flaky test is one that both passed and failed on the same code. HIL Lab works this out when
each job ends and stores the answer with the job. Gates, `hil history` (`hil` is an alias for
`hillab`), the API, the dashboard and the report all read that stored answer, so they always agree.

## How HIL Lab decides a test is flaky

A test is flaky when it passed and failed on the same commit, for the same test, variant and
target, within the plan's flakiness window. By default the window is the test's last 20 runs,
none older than 14 days. You can change it for the whole plan or for one test:

```yaml
flaky: { runs: 50, days: 30 }    # the plan's window
tests:
  - id: radio
    flaky: { runs: 10 }          # one test's own
```

A few rules decide what counts as evidence:

* A test that passes on a retry (`retries:`) is flaky on its own. It is stored as
  `retried_pass`.
* `broken` results never count, because they say nothing about the code.
* A run from a working tree with uncommitted changes doesn't count. Its code isn't the
  commit's code.
* Suites are judged case by case as well. This covers ptest, oeqa, pytest, twister and JUnit
  results, and the test kit's subtests. If one case among hundreds is flaky, the record names
  it in `flaky_cases`.

<figure class="diagram">
--8<-- "docs/diagrams/flaky.html"
<figcaption>Results from a working tree with uncommitted changes don't count as another run of the commit.</figcaption>
</figure>

Being flaky doesn't change a gate: a flaky failure still fails. HIL Lab shows the flakiness
wherever the test appears, with the runs that disagree.

## Where you see it

* `hil history <test>` shows the flaky count and rate, passes that only came on a retry, and
  the flaky cases. `hil history <test> --case <path>` shows one case's runs and its own flaky
  count.
* The report's test page shows the same, plus a chart of the flaky rate by week, the evidence on
  the latest attempt, and every attempt of the job.
* The dashboard shows **flaky**, **passed on retry** and **muted** next to a job's status.

## Muting a test while you fix it

When you know a test is flaky and someone is fixing it, mute it in the plan so it doesn't block
everyone else:

```yaml
known_issues:
  - test: radio
    issue: https://github.com/acme/fw/issues/42
    owner: alice
    expires: 2027-01-15
    match: "timeout waiting for 'link up'"   # optional: only this failure
```

A muted test still runs. A failure is recorded as `failed`, with `muted: <issue>`. Gates don't
count it as a pass or a failure, and they list it so it stays visible.

Every mute has an expiry date. Once the date passes, the entry mutes nothing, and if the test
still fails the gate turns red again on its own. `hil check` warns you a week before a mute
expires. The full syntax is in the [plan format](plan-format.md#known_issues). Results you
import from your own CI take the same entries with `--known-issues`
([mute known failures](import-results.md#mute-known-failures)).

Because the mute lives in the plan, it gets reviewed in the pull request that adds it. It also
works the same with `hil run` as with a coordinator.

`hil triage link` is a different tool. It attaches an operator's note to failures so people
can see it next to them, and it never changes a gate.

## Lab faults are not flaky tests

A board that won't flash, a stuck hub port or a dropped link to an agent produces a `broken`
result. HIL Lab retries the job on another station and counts the fault against the station
(for board and bench faults) or the agent (for link faults). It never counts toward the test's
flakiness. See [station states](inventory-format.md#station-states).

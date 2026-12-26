# 0044 · Removing old build artifacts

Status: accepted by the maintainer (Dec 26 2026). Issue #147.

## 1. The rule

`artifacts: { keep_days: 30, max_gb: 20 }`, `0` for no limit. A build's artifacts go when unused for
`keep_days`, then the least recently used go until the total is under `max_gb`. The lab's rate
(about 10 MB a run) makes 15 GB in 30 days at 50 runs a day, so 20 GB rarely cuts the 30 days short.

These stay whatever the limits: used in the last day, an unfinished run's, a release's (event `tag`,
as with environments), and a run's kept with `hil artifacts keep`. If they alone are over `max_gb`,
the clean-up logs it and leaves them.

Records and logs get no limit: they are the lab's history, and small.

## 2. How it knows what was used

By the file's modification time, set again on each use, not by a table. A home's processes (daemon,
agent, `hil run`) then need no word from each other, and a worker, which has no run records of its
own, follows the same rule. Marking a file and removing it hold one short lock per store, so a file
just found to be there can't be removed the moment after.

Files are shared between builds, so a file goes only with the last build that has it.

## 3. When

The daemon and the agent: at start, then daily. `hil run` without a daemon: after the run, at most
once a day.

## 4. What the issue asked that needed nothing

Nothing in HIL Lab reads a finished run's artifacts: there is no download, the report doesn't link
them, and every rerun builds again. So the only place that says they're gone is `hil artifacts keep`,
and the error if a job ever finds none.

## 5. Workers stored images twice

The worker's `agent/` was a second copy: 571 of its 611 files, 1.0 GB, were in its store too. An
image and what the coordinator sent are now one file with two names, whichever came first: usually
the worker built the image itself, and is sent it again for the test.

Not covered: `agent/jobs/` (53 MB in the lab) and `agent/sources/` (8 MB) on workers.

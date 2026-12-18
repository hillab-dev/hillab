# 0026 · Workers and their running jobs in the lab view

Status: built and benched (Dec 16 2026): the maintainer saw a Yocto run's QEMU tests on the
`homelab` worker in the lab view, from their laptop. Accepted by the maintainer (Dec 16 2026),
who added M5b after reviewing M5. Settles D65
of the [Phase 4 plan](../plans/phase4_plan.md) for milestone M5b.

## 1. What the code did

* **The lab view drew only stations and the agents that serve them.** The graph and the table
  started from the stations; machines that build or run tests but serve no station (workers,
  decision 0015: the Lenovo's trusted and sandboxed workers, the homelab Yocto builder) were
  filtered out on purpose.
* **So nothing showed while a QEMU, `native_sim` or BabbleSim test ran.** Those take no station.
  They appeared only on the Queue page, as a running run's jobs.
* **The event stream already named the worker for some jobs, not all.** A running run's jobs
  (`GET /events`, from the run's log) carried `agent` for builds on workers and for tests that
  run where their build did (ptest, oeqa). A test the coordinator sent to a worker had no
  `agent`: `job_started` is logged before the worker is chosen.

## 2. What changes

* **A run's log names the worker a test's code went to**: a `job_worker` event (`job`,
  `attempt`, `agent`) right after the worker is chosen. A running run's jobs on `GET /events`
  take it as their `agent`. A hardware test run by a worker has both `station` and `agent`.
* **The lab view shows workers.** In the graph, each worker is a row under the coordinator
  (labelled *Worker*, with its link health), and its box says what it takes (`builds yocto`,
  `runs sims, tests`, the sandbox) and holds the jobs running on it, or *idle*. Work the
  coordinator runs itself (a build or simulation with no worker) sits on the *On the
  coordinator* row. In the table, a **Workers** section lists each worker with its health, what
  it takes, what is running on it now and its last contact.
* **A running job is a node, not a station.** It names the job (`smoke:emu:qemu_cortex_m3`), its
  kind and project, and carries the `running` tag; it links to the run's report page when
  `report.url` is set. It has a thin ink frame, no station state and no status colour beyond
  `running`: a virtual run has no health, canary or quarantine. It goes as soon as the job ends.
* **A hardware test the coordinator runs itself** still shows only on its station, as `leased`.

## 3. What doesn't change

* **`/status` and the agent protocol.** The plan said each worker's jobs would go in the status
  feed; they come from the running runs' jobs instead, which the stream already sends only to a
  caller who may see the whole run. A worker's jobs are visible exactly where the run is.
* **The stations' view**, the counts by state and the agents table.

## 4. Checked

* Unit and integration tests: the event stream reads `job_worker`; a run through a worker logs
  one per test (`tests/integration/test_workers.py`).
* In a browser, against a local coordinator with one worker: a simulated test showed on its
  worker in the graph and the table while it ran and left both when it ended, without a reload;
  a hardware test showed only on its station.
* On the bench (coordinator `0.16.2.dev90`, Dec 16 2026): a Yocto run's QEMU `ptest` and `oeqa`
  showed on the `homelab` worker in the maintainer's dashboard while they ran, and its FRDM
  tests on `frdm-imx93-a` as `held`.

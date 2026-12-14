### Fair share between projects

* Projects sharing a coordinator take turns. Within a priority class, the project that has used
  a lab's stations least lately gets the next free station, and the project with the fewest
  running runs (then the least station time) gets the next free run slot. A higher class still
  always goes first; nothing is preempted.
* Station time decays with `scheduling.half_life` (default `1h`). `repos[].share` weights a
  project (default 1: `share: 2` gets twice the time). `labs[].own_projects` puts a lab's own
  projects first on its stations, within a class.
* Lease reuse gives way: a station held for a run's next job goes to another project's waiting
  job instead when that job would get it.
* `jigworks status` shows each queued run's project and a share table; `GET /status` has a
  `share` block (filtered for tokens restricted to projects), and queue rows carry `project`.
  A job held back by fair share says why in its run's `waiting` event.
* Usage survives a restart: the daemon rebuilds it from the index's recent attempts.
* `scheduling.fair_share: false` keeps the old order: priority, then oldest first.

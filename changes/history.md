### History and the timeline (decision 0017, section 4)

- `jigworks history` shows tests' results across runs: with no test, a tally of the runs by
  outcome and each test's pass rate, first-try passes, retries, flaky runs and durations
  (emulated runs apart); with a test, its runs newest first with the station of each attempt,
  diagnoses and measurement values. `--failures` lists every job that didn't pass, and `--runs
  FILE` narrows it to a soak's runs: the tally soak scripts used to make from `run.json`.
- `jigworks timeline` shows the stations' use over a window (default 24 hours, at most 7 days):
  each lane's busy and held share, then its states and attempts in time order.
- Both read this machine's index, or a coordinator's API with `--url` (`JIGWORKS_TOKEN` or
  `jigworks login`); `--json` gives the same document either way.
- New routes, all with the `read` scope: `GET /tests` (the summary), `GET
  /tests/{test_id}/history` and `GET /timeline`. Each caller sees its projects' runs, other
  projects' jobs on its labs' stations, and on a station it can see, another project's attempt as
  a `busy` bar with nothing but its times. A test it can see no run of is a 404.
- New MCP tools: `test_history` and `station_timeline`.
- History is grouped by project (the repo's), never by the plan's name: two repos whose plans
  share a name have separate histories. The static report's test pages are split the same way.
- `GET /runs?project=` now takes a project (the repo's), as the new routes do, instead of a
  plan's name.
- The timeline (report, CLI and API) shows when a Linux station was held for its run's next job
  and when its known-good image was being written back, from the new `hold`, `hold_end` and
  `known_good` station events, alongside leases, resets, quarantines and drains.

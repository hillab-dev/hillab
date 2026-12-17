# Concept mapping

Jigworks borrows concepts and words, not code or formats, and aims to replace these four projects
natively ([decision 0019](decisions/0019-hardware-loop-identity.md)). Where it uses another
project's term, it means the same thing; where the meaning differs, or a feature isn't built yet,
this page says so.

| Jigworks | Jumpstarter | Labgrid | OpenHTF | Allure | Notes |
| --- | --- | --- | --- | --- | --- |
| Station | Exporter's devices | Place / target | Station | – | A schedulable fixture: device slots plus instruments, served by one host |
| Station agent | Exporter | Exporter | – | – | A daemon per bench host; it dials out to the coordinator, so the bench needs no inbound connections (Labgrid's exporter needs SSH reachability) |
| Driver | Driver | Driver | Plug | – | One slot (`power`, `flash`, `console`, `gpio`, `meter`, or a plain `instrument`), from any installed package's `jigworks.drivers` entry points ([writing drivers](writing-drivers.md)) |
| Boot sequence | – | Strategy | – | – | **Narrower than Labgrid:** one fixed U-Boot sequence for Linux stations, no per-board strategies and no `transition()` for tests (Phase 4's M8) |
| Label / selector | Labels / selectors | Matches | – | – | Same idea; selectors add revision comparison |
| Lease | Lease | Acquire / reserve | – | – | Exclusive, time-bounded, heartbeated; always ends in station teardown. From a laptop, `jigworks lab lease --url` holds one through the coordinator ([remote access](remote-access.md)) |
| DUT | DUT | – | DUT | – | `dut_id` is board-intrinsic when readable |
| Test, phase | – | – | Test, phase | Test, step | A pytest test is one phase of the record. The test kit's phase results are OpenHTF's (`STOP` ends the test and fails it; `FAIL_AND_CONTINUE` goes on), plus Jigworks' own `FAIL`, which skips the rest of its scope |
| Measurement, validator | – | – | Measurement, validator | – | Values stored in SI base units; marginal limits as in OpenHTF. A measurement with dimensions takes a value per point (`dims=` in pytest), each judged by the limits |
| Diagnosis | – | – | Diagnosis | – | Adds a **kind** (station/code/test/info) that decides `broken` vs `failed` |
| Attachment | – | – | Attachment | Attachment | Console logs and driver actions are attached automatically |
| Test record | – | – | Test record | Result | Own JSON format, one per attempt. No import or export |
| `broken` | – | – | – | `broken` | **Narrower than Allure:** station, infrastructure or test defect only; the result says nothing about the code |
| Flaky | – | – | – | Flaky | **Allure's meaning, across runs:** `flaky` means the test both passed and failed on the same commit within the plan's window, stored per job and per case; a pass on a retry is flaky by itself and also marked `retried_pass` ([flaky tests](flaky-tests.md)) |
| Category | – | – | – | Category | **No rule file:** failures are grouped by diagnosis code |
| Known issue | – | – | – | Known issue | The plan's `known_issues` mute matching failures, with an owner and an expiry (at most 90 days ahead), and gates honour them ([flaky tests](flaky-tests.md)); `jigworks triage link` only shows an issue next to failures |
| History | – | – | – | History | Keyed by test, variant and target (not yet by case path); stored in the index and queried by window |
| Plan, run, job, variant, gate | – | – | – | – | Jigworks's own orchestration layer |

Links: [Jumpstarter](https://jumpstarter.dev) · [Labgrid](https://labgrid.readthedocs.io) · [OpenHTF](https://www.openhtf.com/concepts) · [Allure](https://allurereport.org)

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
| Lease | Lease | Acquire / reserve | – | – | Exclusive, time-bounded, heartbeated; always ends in station teardown. Interactive leases work only on the coordinator host today (laptop access: Phase 4's M3) |
| DUT | DUT | – | DUT | – | `dut_id` is board-intrinsic when readable |
| Test, phase | – | – | Test, phase | Test, step | **Phase results differ from OpenHTF:** Jigworks's `stop` ends the test as passed (OpenHTF's STOP is a failure), and `fail` skips the remaining phases (OpenHTF's FAIL_AND_CONTINUE continues). Phase 4's M5 changes them to OpenHTF's meanings |
| Measurement, validator | – | – | Measurement, validator | – | Values stored in SI base units; marginal limits as in OpenHTF. `t.measure` takes a scalar; multi-dimensional measurements are a stub (M5) |
| Diagnosis | – | – | Diagnosis | – | Adds a **kind** (station/code/test/info) that decides `broken` vs `failed` |
| Attachment | – | – | Attachment | Attachment | Console logs and driver actions are attached automatically |
| Test record | – | – | Test record | Result | Own JSON format, one per attempt. No import or export |
| `broken` | – | – | – | `broken` | **Narrower than Allure:** station, infrastructure or test defect only; the result says nothing about the code |
| Flaky | – | – | – | Flaky | **Not Allure's meaning yet.** The record's `flaky` flag means "failed, then passed on a retry in the same run"; the report separately notes recent runs that both passed and failed on one artifact. Nothing gates on either. Phase 4's M4 stores one cross-run definition |
| Category | – | – | – | Category | **No rule file:** failures are grouped by diagnosis code |
| Known issue | – | – | – | Known issue | **Display only:** `jigworks triage link` shows an issue next to matching failures; it still counts against the run and has no expiry. Muting with owner and expiry that gates honour is Phase 4's M4 |
| History | – | – | – | History | Keyed by test, variant and target (not yet by case path); stored in the index and queried by window |
| Plan, run, job, variant, gate | – | – | – | – | Jigworks's own orchestration layer |

Links: [Jumpstarter](https://jumpstarter.dev) · [Labgrid](https://labgrid.readthedocs.io) · [OpenHTF](https://www.openhtf.com/concepts) · [Allure](https://allurereport.org)

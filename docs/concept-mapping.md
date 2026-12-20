# Coming from other tools

If you have used [Jumpstarter](https://jumpstarter.dev), [Labgrid](https://labgrid.readthedocs.io),
[OpenHTF](https://www.openhtf.com/concepts) or [Allure](https://allurereport.org), most of HIL
Lab's ideas will look familiar. HIL Lab shares no code or file formats with these projects, but
it borrows some of their terms. When it uses another project's term, it means the same thing.
The notes column says where the meaning differs, or where HIL Lab doesn't have a feature.

| HIL Lab | Jumpstarter | Labgrid | OpenHTF | Allure | Notes |
| --- | --- | --- | --- | --- | --- |
| Station | Exporter's devices | Place / target | Station | – | A schedulable fixture: device slots plus instruments, served by one host |
| Agent | Exporter | Exporter | – | – | One daemon per bench host. It dials out to the coordinator, so the bench needs no inbound connections. Labgrid's exporter needs to be reachable over SSH |
| Driver | Driver | Driver | Plug | – | Fills one slot (`power`, `flash`, `console`, `gpio`, `meter`, or a plain `instrument`). Drivers come from any installed package's `hillab.drivers` entry points; see [writing drivers](writing-drivers.md) |
| Boot sequence | – | Strategy | – | – | Narrower than Labgrid's: one fixed U-Boot sequence for Linux stations. There are no per-board strategies and no `transition()` for tests |
| Label / selector | Labels / selectors | Matches | – | – | The same idea. Selectors can also compare revisions |
| Lease | Lease | Acquire / reserve | – | – | Exclusive, time-bounded and heartbeated, and always ends with station teardown. From a laptop, `hil lab lease --url` (`hil` is an alias for `hillab`) holds one through the coordinator; see [working from your laptop](remote-access.md) |
| DUT | DUT | – | DUT | – | `dut_id` comes from the board itself when it can be read |
| Test, phase | – | – | Test, phase | Test, step | A pytest test is one phase of the record. The test kit's phase results match OpenHTF's: `STOP` ends the test and fails it, and `FAIL_AND_CONTINUE` carries on. HIL Lab adds `FAIL`, which skips the rest of its scope |
| Measurement, validator | – | – | Measurement, validator | – | Values are stored in SI base units, with marginal limits as in OpenHTF. A measurement with dimensions takes one value per point (`dims=` in pytest), and the limits judge each one |
| Diagnosis | – | – | Diagnosis | – | Adds a kind (station, code, test or info) that decides between `broken` and `failed` |
| Attachment | – | – | Attachment | Attachment | Console logs and driver actions are attached automatically |
| Test record | – | – | Test record | Result | HIL Lab's own JSON format, one record per attempt. There is no import or export |
| `broken` | – | – | – | `broken` | Narrower than Allure's: a station, infrastructure or test defect only. A `broken` result says nothing about the code |
| Flaky | – | – | – | Flaky | Allure's meaning, applied across runs. A test is `flaky` when it both passed and failed on the same commit within the plan's window, tracked per job and per case. A pass on a retry is flaky by itself, and is also marked `retried_pass`; see [flaky tests](flaky-tests.md) |
| Category | – | – | – | Category | There is no rule file. Failures are grouped by diagnosis code |
| Known issue | – | – | – | Known issue | The plan's `known_issues` mute matching failures, with an owner and an expiry at most 90 days ahead, and gates respect them; see [flaky tests](flaky-tests.md). `hil triage link` only shows an issue next to failures |
| History | – | – | – | History | Keyed by test, variant and target, not by case path. Stored in the index and queried by time window |
| Plan, run, job, variant, gate | – | – | – | – | HIL Lab's own orchestration layer, with no equivalent in the other four. See [how HIL Lab works](concepts.md) |

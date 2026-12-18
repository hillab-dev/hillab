# 0025 · pytest first, and the test kit finished

Status: built, benched and reviewed (Dec 16 2026): criterion 7 passes, and every example runs on the
bench or in simulation ([evidence](../evidence/m5-examples-20261216.json)). Accepted by the
maintainer (Dec 16 2026), with section 9's answers: `PhaseResult`
matches OpenHTF (STOP fails the test; FAIL stays as Jigworks' own); the pytest plugin works under
`jigworks run` only, and runners open to plug-ins like drivers; the examples move to pytest with
one test-kit example kept; params come from the test and its variant. Settles D59 and D60 of the
[Phase 4 plan](../plans/phase4_plan.md) for milestone M5 and criterion 7.

## 1. What the code does today

* **Two ways to write a hardware test.** The test kit (`runner: jigworks`): phases, declared
  measurements, subtests, checkpoints, monitors, diagnosers. And `runner: pytest`: each test
  item is a phase, with three fixtures (`jigworks`, the kit's `t`; `dut`; `station`) and
  `jigworks.measure(name, value, unit, min=, max=)`. Every example but one uses the kit.
* **`PhaseResult` isn't OpenHTF's.** `STOP` ends the test quietly (it can pass); `FAIL` fails
  the phase and skips the rest of its scope; there's no `FAIL_AND_CONTINUE`.
* **Half-built pieces.** `t.params` exists but is always empty: the plan has nowhere to set it.
  A measurement can declare `with_dimensions(...)`, but a value per dimension can't be recorded.
  A phase has no timeout of its own; only the test's `timeout:`.
* **Shells exist, `dut.shell` doesn't.** `ConsoleShell` and `SshShell` (`station/linux.py`) are
  used by ptest and oeqa; a test reaches neither.
* **Runners are a fixed list** (`jigworks`, `twister`, `pytest`, `command`, `ptest`, `oeqa`),
  chosen by an `if` chain in `sched/attempt.py`. Drivers have been open to plug-ins since M2.

## 2. pytest, the primary way (D59)

* **Fixtures.** Beside `jigworks`, `dut` and `station`:
  * `measure(name, value, unit="", *, min=, max=, marginal_min=, marginal_max=, equals=,
    matches=, dims=None)`: a measurement in the current test item, with limits (the plan's
    `limits:` for that name win, as now);
  * `attach(name, data, mime=None)`: a file on the record;
  * `monitor(name, sample, every="100ms", unit="", **limits)`: a context manager that samples
    while its block runs, recorded like the kit's monitors;
  * `params`: the test's parameters (section 4);
  * `subtest(name)`: a context manager; a failure inside fails the subtest and the test, and
    the test goes on (as the kit's subtests);
  * `node(role)`: another node of the topology.
* **Records like the kit's.** One phase per test item; module and class fixtures' setup and
  teardown are where flashing and powering off go; cases per file; diagnosis by the same rules
  (`assert` the code's, a driver error the station's, a fixture or collection error the test's).
* **Under `jigworks` only.** The fixtures come from `jigworks run` (local or through a
  coordinator), which owns the lease, the record and the diagnosis. No `pytest11` plug-in:
  nothing appears in other projects' pytest, and a plain `pytest` run of a file that uses them
  stops at pytest's own "fixture 'dut' not found" (section 10, item 1).

## 3. The test kit, finished (D59)

* **`PhaseResult` as OpenHTF:** `CONTINUE`; `FAIL_AND_CONTINUE` (the phase fails, the next
  runs); `REPEAT` (up to the phase's `repeat_limit`); `SKIP`; `STOP` (the test ends **and
  fails**: OpenHTF's meaning, a break for anyone who returned `STOP` to end early). `FAIL` stays,
  documented as Jigworks' own: the phase fails and the rest of its scope is skipped.
* **Per-phase timeout:** `@phase(timeout="30s")`. A phase over it fails with `timeout` (the
  code's, as the test's timeout is); teardown still runs.
* **Multi-dimensional measurements:** `Measurement("rssi").with_dimensions("channel", "power")`
  and `t.measure("rssi", value, channel=11, power="0dBm")`; each point is validated against the
  limits; the record keeps them as rows, the report shows a table. The pytest `measure` takes
  `dims={...}`.
* **`params`:** `t.params`, filled from the plan (section 4).
* **ptest, oeqa and Unity groups go through `subtest`'s record shape** (they already make case
  groups; this makes the kit's subtests, pytest's `subtest` and those groups one shape).

## 4. `params:` in the plan

```yaml
tests:
  - id: uart-loopback
    params: { baud: 115200, frames: 1000 }
    variants:
      hw:  { provider: lab, params: { baud: 1000000 } }   # overrides key by key
      emu: { provider: qemu }
```

The merged params are on the attempt's record (`params`), so history can tell runs apart, and
part of the job's key only through the variant (as today).

## 5. `dut.shell` (D60)

* Linux nodes get `dut.shell`: `run(cmd, timeout="60s") -> Result(rc, out)`, `put`, `get`.
  Over SSH when the station has a network link to the board (`network_host()`, decision 0012),
  else over the console (`ConsoleShell`). `rc != 0` doesn't raise; `run_ok(cmd)` does.
* oeqa's shell is the same class. Its timeout kills the ssh and scp child processes it started.
* A node with no Linux on it (a microcontroller) has no `shell`: using it is a `test`-kind
  error saying so.

## 6. Open runners

As drivers in M2 (decision 0021): a runner is a class registered under the `jigworks.runners`
entry point group: `name`, `run(spec, station, attempt_dir) -> TestRecord`, and the plan fields
it reads (`entry`, `args`). The six built-in runners register the same way; `sched/attempt.py`
looks a runner up instead of its `if` chain. The plan's `runner:` accepts any registered name;
`jigworks check` reports an unknown one. A plug-in runner runs where the attempt runs (a worker,
or in-process), under the same timeout, diagnosis and record rules.

## 7. The examples

* Every example's hardware tests in pytest: the Zephyr demo's smoke, stability, hold, timing,
  power and response; esp-idf-demo; mcx-ticker. The bench drills that run `hold` and
  `stability` keep working (same test ids).
* The Zephyr demo keeps `smoke` in the test kit as the one example of phases and declared
  measurements; the pytest smoke becomes `smoke` and the kit's becomes `smoke-kit`.
* `docs/writing-tests.md` rewritten around pytest, with a section on the kit as a library.

## 8. Order of work

1. Open runners (the registry; built-ins through it).
2. The kit: `PhaseResult`, per-phase timeout, dimensions, params (plan and record).
3. The pytest fixtures: `measure`, `attach`, `monitor`, `params`, `subtest`, `node`; the plain
   pytest message.
4. `dut.shell`; oeqa on it, with the timeout kill.
5. The examples in pytest; the docs.
6. The bench: every example runs on the bench or in simulation; criterion 7.

## 9. Questions for the maintainer (answered Dec 16 2026)

1. `PhaseResult`: **match OpenHTF**; keep `FAIL` as Jigworks' own.
2. The pytest plugin: **under `jigworks` only**, and **runners open to plug-ins** in M5.
3. The examples: **pytest everywhere, one test-kit example**.
4. Params: **test and variant**, the variant's keys winning.

## 10. Decisions made during the work

1. **Plain pytest says "fixture not found".** Section 2 first promised a message pointing at
   `jigworks run`; only a `pytest11` plug-in could print it, and answer 2 rules one out. The
   docs say how to run the tests instead.
2. **A bare number is in SI base units** in the pytest `measure` as in the kit:
   `measure("boot", 0.012, "ms")` is 12 ms, shown in ms; `measure("boot", "12ms", "ms")` says
   the same. The unit argument is how the value is shown and what the limits are in.
3. **`monitor`'s `sample` takes no arguments** (the kit's takes `t`): a pytest test has its
   fixtures in scope already.
4. **A subtest's diagnosis names the test's phase** and starts with `subtest <path>:`, so the
   test's case is broken or failed by the same rule as an error outside a subtest.
5. **Which nodes have `dut.shell`.** One whose flash driver gives a network link (SSH), else
   one with a console; with neither, `no_shell` (the test's). Jigworks can't tell a Linux
   console from a microcontroller's, so on a Zephyr console a command times out as
   `shell_timeout`. A console shell needs the board booted to a logged-in shell first.
6. **The shell on a remote station runs on its agent** (a `shell` node operation beside
   `oeqa`): the board's link is there. An agent older than this answers "no operation"; the
   protocol stays at 3, since nothing already there changed.
7. **Errors:** `ssh_unreachable` the station's; `shell_timeout` and `command_failed` (from
   `run_ok`) the code's. `rc, out = shell.run(...)` unpacks; a non-zero exit isn't an error.
8. **Timeouts kill the process group** (`station.linux.run_group`): ssh, scp and oe-test start
   in their own session, and a timeout kills what they started too.
9. **A gate's measurement splits at the last dot**, since a pytest phase has dots
   (`test_power.py::test_idle_current.idle_current`); with `test:`, a name alone
   (`measurement: idle_current`) matches it in whichever phase has it. A measurement name can't
   hold a dot in a gate.
10. **pytest is a node runner like the kit**: a simulator's host needs, a container runtime for
    native_sim and bsim, and "needs a build" apply to `runner: pytest` too
    (`plan.models.NODE_RUNNERS`).
11. **Cases a pytest test collects itself** (`unity.run`, `jigworks.add_cases`) go under that
    test's case, beside its subtests: one shape for the kit's subtests, pytest's and Unity's.
12. **The examples:** every hardware test is pytest, with the booted board in a `conftest.py`
    fixture; the test ids the bench drills use (`stability`, `hold`, `listen`) are kept. The
    Zephyr demo's `smoke` is pytest and `smoke-kit` the kit; `smoke-pytest` is gone.
13. **pytest is a dependency of Jigworks.** It never was: `runner: pytest` worked only where
    the development tools had installed it, and a plain install answered
    `No module named 'pytest'` (found on the bench).

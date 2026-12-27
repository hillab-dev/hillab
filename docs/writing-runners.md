---
description: Write a runner that lets HIL Lab run tests from another framework and record their results.
---

# Writing runners

A runner turns one attempt of a test into a record. HIL Lab's own runners (`hillab`, `pytest`,
`twister`, `command`, `ptest` and `oeqa`) are found the same way as other packages' runners, so
you can add one for your own test framework without changing HIL Lab.

A complete, packaged example is
[`examples/runner-tap`](https://github.com/hillab-dev/hillab/tree/main/examples/runner-tap),
which runs a command and reads its TAP output.

## Before you write one

A test with `runner: command` already runs any command: the test's `args`, which write JUnit XML
to `$HILLAB_OUT`, and optionally measurements to `$HILLAB_OUT/measurements.json`. A pytest suite
runs under the `pytest` runner. See [plan format](plan-format.md#tests).

Write a runner when your framework reports results some other way, such as TAP or its own log,
or when you want what a runner gives: settings that `hil check` (`hil` is an alias for `hillab`)
checks, cases and measurements read from the framework's own output, and diagnoses with codes of
your own.

## An example: a command that prints TAP

This runner runs the test's `args` and turns each `ok` or `not ok` line into a case:

```python
import subprocess

from pydantic import BaseModel, ConfigDict

from hillab.records.models import CaseRecord, DiagnosisRecord


class TapSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    todo: str = "skip"  # how a failing # TODO case counts


class TapRunner:
    name = "tap"
    needs_station = False  # the command reaches what it tests itself
    needs_entry = False  # the command is the test's args
    Settings = TapSettings

    def run(self, spec, station, record):
        settings = spec.settings_as(self.Settings)
        proc = subprocess.run(
            spec.test["args"],
            cwd=spec.plan_root,
            capture_output=True,
            text=True,
            timeout=spec.timeout_s,
        )
        cases = []
        for line in proc.stdout.splitlines():
            if not line.startswith(("ok", "not ok")):
                continue
            failed = line.startswith("not ok")
            if failed and "# TODO" in line and settings.todo == "skip":
                failed = False
            cases.append(CaseRecord(name=line, status="failed" if failed else "passed"))
        if not cases:
            record.status = "broken"
            record.diagnoses.append(
                DiagnosisRecord(code="no_results", kind="test", message="no TAP in the output")
            )
            return record
        record.cases = [CaseRecord(name=spec.test["id"], children=cases)]
        record.status = "failed" if any(c.status == "failed" for c in cases) else "passed"
        return record
```

Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."hillab.runners"]
tap = "my_runners:TapRunner"
```

Then name it in a test, with its settings under `with:`:

```yaml
tests:
  - id: selftest
    runner: tap
    args: ["./scripts/selftest.sh"]
    with: { todo: fail }
    variants:
      host: { provider: native_sim, target: native_sim }
```

The rest of this page explains each part.

## The runner class

HIL Lab makes one instance of the class and reads these attributes from it:

| Attribute | What it says |
| --- | --- |
| `name` | The name a plan uses in `runner:`. The same as its entry point's name: lower case letters, digits, `-` and `_`, starting with a letter |
| `needs_station` | `True`: the variant's [provider](writing-providers.md) opens the attempt's station, or its QEMU or simulated nodes, and HIL Lab passes the handle to `run()`. `False`: `station` is `None` and the runner reaches what it needs itself. It may be a method that takes the attempt spec and returns either |
| `needs_entry` | `True`: a test that uses this runner must set `entry`. `hil check` reports one that doesn't |
| `Settings` | Optional. A pydantic model of the settings a test may give in `with:` (see [Settings](#settings)) |
| `api` | Optional. The runner API version the class was written for, 1 if it doesn't say (see [the API version](extending.md#the-api-version)) |
| `run(spec, station, record)` | Runs the attempt and returns the record |

A class that registers under a name it doesn't have, that has no `run()`, or that asks for an API
version this HIL Lab doesn't support isn't loaded. The log and `hil extensions` say why.

## `run()`

`run(spec, station, record)` gets three arguments:

- `spec` is the attempt spec (`hillab.runners.spec.AttemptSpec`). It holds what the plan said
  about the test (`spec.test`, a dict with `id`, `args`, `entry` and the rest), the variant, the
  provider and target, the plan's directory (`spec.plan_root`), this attempt's directory
  (`spec.attempt_dir`), the time limit (`spec.timeout_s`), the plan's `env`, the merged
  `params`, the seed, and the runner's settings.
- `station` is the opened station when `needs_station` is true, otherwise `None`. Its nodes are
  in `station.nodes`, by role. `station.dut` is the one with role `dut`, or the only one. Call
  `hillab.runners.spec.node_images(spec, station)` to set each node's image from the
  attempt's builds before you flash.
- `record` is a `hillab.records.models.TestRecord` that HIL Lab has filled in with the attempt's
  ids, variant, target and environment. Its status starts as `broken`.

Set the record's `status` to `passed`, `failed`, `broken` or `skipped`, add cases, phases,
measurements and diagnoses as your framework reports them, and return it. HIL Lab sets the
duration and collects every file under `<attempt_dir>/attachments/` as an attachment.

The runner runs where the attempt runs: in a process of its own on the coordinator (or on your
machine under `hil run`), or on a worker. The test's `timeout` applies to the whole attempt.
When it runs out, HIL Lab stops the process and records the attempt `failed` with `timeout`.

## Settings

A runner that needs options of its own gives its class a `Settings` pydantic model. A test sets
them in `with:`, beside `runner:`:

```python
class TapSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str | None = None  # read the TAP from this file in $HILLAB_OUT
    todo: Literal["skip", "fail"] = "skip"
```

Read them in `run()` with `spec.settings_as(self.Settings)`, which returns an instance of your
model with your defaults filled in. `hil check` reports a test's bad `with:` as
`runner_settings`, naming the test, the runner and the setting. A runner without `Settings` takes
no settings, so any `with:` is an error for it.
[Settings in a plan](extending.md#settings-in-a-plan-with) has the rules every kind shares: what
`hil check` refuses, the JSON the settings travel as, and the second check, with
`bad_settings`, on the machine that runs the attempt.

## Errors and blame

The record's status and its diagnoses decide whose fault a failure is:

- `failed` means the code under test is at fault. Add a diagnosis of kind `code` to say why
  (`tap_bailed`, `command_failed`). A test that sets `retries` runs again.
- `broken` with a diagnosis of kind `station` means the lab is at fault, as a missing tool on
  the host would be. The job is retried, and the failure doesn't turn the run red.
- `broken` with a diagnosis of kind `test` means the test or its setup is wrong, for example a
  test that produced no results.
- A diagnosis of kind `info` is a note. It doesn't change the status.

An exception that escapes `run()` is the runner's own fault. The attempt is `broken`, with
`runner_error` and the exception's message, and the traceback goes to the attempt's
`runner.log`. Catch what you can explain and turn it into a diagnosis with a stable code instead.

## Packaging

Register each runner in the `hillab.runners` entry-point group, under its name:

```toml
[project.entry-points."hillab.runners"]
tap = "my_runners:TapRunner"
```

Install the package into HIL Lab's own environment wherever plans are checked and tests run:
your own machine for `hil check` and `hil run`, the coordinator, and every worker that takes
test jobs. [Install](install.md#packages-your-tests-and-extensions-use) shows how.
`hil check` reports a runner that isn't installed as `unknown_runner`, and an attempt on a
worker without it is `broken` with `unsupported_runner`.

Then check a plan that uses it:

```sh
hil check
```

## Testing a runner

Test the parts that read your framework's output on their own, with saved output. To test
`run()`, build an `AttemptSpec` by hand and make its record with
`hillab.sched.attempt.base_record(spec)`. The TAP package's tests do this with a small shell
script in place of a real test program.

For a run through the whole scheduler, put the runner in a plan and run `hil run`. A runner
with `needs_station = False` needs no build and no board, so a `native_sim` variant runs it on
your own machine.

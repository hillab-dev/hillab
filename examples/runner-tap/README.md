# hillab-tap: an outside runner package

A HIL Lab runner for test programs that print TAP, the
[Test Anything Protocol](https://testanything.org/). It is packaged on its own, as a team's own
runner would be. HIL Lab doesn't import it. It registers one runner, `tap`, in the
`hillab.runners` entry-point group.

The test's `args` are the command. It runs in the plan's directory, on the machine that runs the
attempt, and prints TAP on its standard output or writes it to a file in `$HILLAB_OUT`. Each
`ok` or `not ok` line becomes a case on the record. `# SKIP` cases are skipped, and so are
failing `# TODO` cases unless the settings say otherwise.

## Install

Wherever tests run: on the coordinator, and on every worker that takes test jobs.

With uv, add it to HIL Lab's tool environment. `uv tool install` replaces that environment, so
give it the extras and every `--with` package you already had (see
[packages your tests and extensions use](https://hillab.run/docs/install/#packages-your-tests-and-extensions-use)):

```sh
uv tool install "hillab[hardware]" --with /path/to/examples/runner-tap   # plus your other --with packages
```

With pipx:

```sh
pipx inject hillab /path/to/examples/runner-tap
```

## Plan

```yaml
tests:
  - id: selftest
    runner: tap
    args: ["./scripts/selftest.sh"]
    with: { todo: fail }
    variants:
      host: { provider: native_sim, target: native_sim }
```

Settings (`with:`):

| Key | Meaning |
| --- | --- |
| `file` | Read the TAP from this file in `$HILLAB_OUT`, not from standard output |
| `todo` | How a failing `# TODO` case counts: `skip` (the default) or `fail` |

`hillab check` reports a setting the runner doesn't have, or a bad value, with the test's name.

## Results

| Outcome | Status | Diagnosis |
| --- | --- | --- |
| Every case passed or was skipped, exit code 0 | `passed` (`skipped` if none ran) | |
| A case failed | `failed` | |
| `Bail out!` | `failed` | `tap_bailed` (code) |
| Fewer or more cases than the plan line said | `failed` | `tap_plan` (code) |
| Every case passed, but a non-zero exit code | `failed` | `command_failed` (code) |
| No TAP at all | `broken` | `no_results` (test) |
| The command isn't there | `broken` | `tool_missing` (station) |

The command's output is attached as `tap.log`.

## Tests

From the HIL Lab repository's root:

```sh
uv pip install -e examples/runner-tap
uv run --no-sync pytest examples/runner-tap/tests
```

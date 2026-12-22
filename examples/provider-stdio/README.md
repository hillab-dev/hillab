# hillab-stdio: an outside provider package

A HIL Lab provider for simulators that print the board's UART on standard output and read it from
standard input. It is packaged on its own, as a team's own provider would be. HIL Lab doesn't
import it. It registers one provider, `stdio`, in the `hillab.providers` entry-point group.

A test drives the simulated board through `dut.power`, `dut.flash` and `dut.console`, as it would
a real one. The simulator starts when the board has both power and an image, and flashing or a
power cycle starts it again.

## Install

Wherever plans are checked and tests run: your own machine, the coordinator, and every worker that
takes test jobs. The machines that run the tests need the simulator, and Linux or macOS.

With uv, add it to HIL Lab's tool environment. `uv tool install` replaces that environment, so
give it the extras and every `--with` package you already had (see
[packages your tests and extensions use](https://hillab.run/docs/install/#packages-your-tests-and-extensions-use)):

```sh
uv tool install "hillab[hardware]" --with /path/to/examples/provider-stdio   # plus your other --with packages
```

With pipx:

```sh
pipx inject hillab /path/to/examples/provider-stdio
```

`hillab extensions` then lists it.

## Plan

```yaml
tests:
  - id: smoke
    build: app
    entry: tests/smoke.py:test
    variants:
      sim:
        provider: stdio
        target: stm32f4_disco
        with: { command: [my-sim, --load, "{image}"] }
```

Settings (`with:`):

| Key | Meaning |
| --- | --- |
| `command` | Required. The simulator's command, as a list. `{image}` is the build's file, and `{plan}` is the plan's directory |
| `image` | The ending of the build's file to load. `.elf` by default |

The simulator runs in a directory of its own, which is removed after the attempt, so write paths
to files in your project with `{plan}`. It must flush its output after each line: many programs
don't when they write to a pipe. For one that uses C's standard output, `stdbuf -oL` in front of
the command usually helps.

## Errors

| What happened | Status |
| --- | --- |
| The simulator isn't on `PATH`, or the build has no file with that ending | `broken`, `sim_setup_failed` |
| The simulator ended by itself | As with a board that crashed, the console goes quiet, and the test fails when it waits for output |
| The simulator can't be stopped | `broken`, `sim_cleanup_failed` |

## Tests

From the HIL Lab repository's root:

```sh
uv pip install -e examples/provider-stdio
uv run --no-sync pytest examples/provider-stdio/tests
```

They run on a toy simulator, `tests/toysim.py`.

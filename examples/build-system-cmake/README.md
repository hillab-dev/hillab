# hillab-cmake: an outside build system package

A HIL Lab build system for CMake projects. It is packaged on its own, as a team's own build
system would be. HIL Lab doesn't import it. It registers one build system, `cmake`, in the
`hillab.build_systems` entry-point group.

For each target it configures the build's `source`, builds it, and keeps the `.elf`, `.bin` and
`.hex` files at the top of the build directory. The run records CMake's version.

## Install

Wherever plans are checked and built: your own machine, the coordinator, and every worker that
offers its builds (`hillab worker --builds cmake`). Those machines need CMake, a build tool such
as Ninja or Make, and your compiler, unless the build runs in a container image that has them. It
runs the two CMake steps with `sh`.

With uv, add it to HIL Lab's tool environment. `uv tool install` replaces that environment, so
give it the extras and every `--with` package you already had (see
[packages your tests and extensions use](https://hillab.run/docs/install/#packages-your-tests-and-extensions-use)):

```sh
uv tool install "hillab[hardware]" --with /path/to/examples/build-system-cmake   # plus your other --with packages
```

With pipx:

```sh
pipx inject hillab /path/to/examples/build-system-cmake
```

`hillab extensions` then lists it.

## Plan

```yaml
builds:
  - id: app
    system: cmake
    targets: [stm32f4_disco, nucleo_f411re]
    extra_args: ["-DLOG_LEVEL=debug"]
    with: { preset: release, jobs: 8 }
```

Settings (`with:`), all optional:

| Key | Meaning |
| --- | --- |
| `preset` | A configure preset from the project's `CMakePresets.json`. HIL Lab's build directory is used, not the preset's `binaryDir` |
| `target_variable` | The CMake variable that gets the target's name. `BOARD` by default |
| `jobs` | How many compile jobs to run at once. By default, the build tool decides |

`extra_args` go to the configure step. If your firmware ends up in a subdirectory, or has another
ending, set the build's `artifacts`.

## Tests

From the HIL Lab repository's root:

```sh
uv pip install -e examples/build-system-cmake
uv run --no-sync pytest examples/build-system-cmake/tests
```

The tests build a small project that needs CMake and Make or Ninja, but no compiler.

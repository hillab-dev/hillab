---
description: Write a Python package that teaches HIL Lab to build firmware with another tool, such as CMake, PlatformIO or cargo.
---

# Writing build systems

A build system turns a build in the plan into a command, runs it once per target, and tells HIL
Lab which files to keep and how big the result is. HIL Lab's own systems (`zephyr`, `esp-idf`
and `yocto`) are found the same way as other packages' systems, so you can add one for CMake,
Make, PlatformIO, cargo or your own tooling without changing HIL Lab.

A complete, packaged example is
[`examples/build-system-cmake`](https://github.com/hillab-dev/hillab/tree/main/examples/build-system-cmake),
which builds CMake projects.

## Before you write one

A build with `command:` in the plan already runs any command (see
[plan format](plan-format.md#builds)). Write a build system when several projects build the same
way, or when you want what a system gives: default artifacts, size measurements, a toolchain pin,
settings checked by `hil check` (`hil` is an alias for `hillab`), and environments recorded by key.

## An example: CMake with presets

This system configures and builds a CMake project with a preset, and keeps the ELF, the binary
and the hex file:

```python
import shutil
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from hillab.build.systems import BaseBuildSystem


class CMakeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: str = "default"
    jobs: int | None = None


class CMake(BaseBuildSystem):
    name = "cmake"
    runner = "cmake"
    tool_name = "cmake"
    default_artifacts = ("*.elf", "*.bin", "*.hex")
    Settings = CMakeSettings

    def command(
        self, build, target, build_dir, source, plan_root=None, workspace=None, settings=None
    ):
        script = (
            f'cmake -S "{source}" -B "{build_dir}" --preset {settings.preset} '
            f"-DBOARD={target} {' '.join(build.extra_args)} && "
            f'cmake --build "{build_dir}"' + (f" -j {settings.jobs}" if settings.jobs else "")
        )
        return ["sh", "-c", script]

    def requirements(self, target, in_container):
        from hillab.placement import Requirement

        if in_container:
            return []
        return [Requirement("tool", "cmake", "a CMake build", hint="install CMake 3.25 or later")]

    def preflight(self, plan_root):
        if shutil.which("cmake") is None:
            return "cmake isn't on PATH"
        return None
```

Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."hillab.build_systems"]
cmake = "my_build_systems:CMake"
```

Then name it in a build, with its settings under `with:`:

```yaml
builds:
  - id: app
    system: cmake
    targets: [stm32f4_disco, nucleo_f411re]
    with: { preset: release, jobs: 8 }
```

The rest of this page explains each part.

## The build system class

HIL Lab makes one instance of the class and reads these from it:

| Attribute or method | What it does |
| --- | --- |
| `name` | The name a plan uses in `system:`. The same as its entry point's name: lower case letters, digits, `-` and `_`, starting with a letter |
| `runner` | What the build record shows as its `runner` |
| `tool_name` | The tool named when the command isn't found: "is cmake on PATH?" |
| `default_artifacts` | Globs in the build directory for the files to keep, when the build doesn't set `artifacts` |
| `command(...)` | The argv for one target. See [`command()`](#command) |
| `cwd(plan_root, source)` | The directory the command runs in |
| `environment(env)` | Takes the variables the command would get and returns them with the system's own added |
| `extra_files(build_dir, source)` | Files to keep beyond the artifacts, by the name they get in the artifact: a config file, a lock file |
| `sizes(log_text, build_dir, files)` | `(rom_bytes, ram_bytes, how)` for the size gates. Either may be `None` |
| `tool_versions()` | The versions of the system's tools, for the run's provenance |
| `toolchain_names()`, `check_toolchain(name, want, versions)` | The toolchain names a plan may pin with `defaults.toolchain`, and the check of a pin. See [Toolchains](#toolchains) |
| `preflight(plan_root)` | Why this system can't build here at all, or `None`. Checked once per run, before any build of it starts |
| `requirements(target, in_container)` | What a machine needs to run this build, so HIL Lab places it where that holds |
| `Settings` | Optional. A pydantic model of the settings a build may give in `with:` (see [Settings](#settings)) |
| `environment_kind` | Optional. The system's environments (see [Environments](#environments)) |
| `api` | Optional. The build system API version the class was written for, 1 if it doesn't say (see [the API version](extending.md#the-api-version)) |

Subclass `hillab.build.systems.BaseBuildSystem` and you only need `name`, `runner` and
`command()`. It gives the rest a default: no extra files, run in the source directory, the
environment as it is, sizes from the first `.elf` that was kept, no tool versions, no toolchain
pins, nothing to check first, and no requirements. A class that registers under a name it
doesn't have, or that lacks one of the methods, isn't loaded. The log and `hil extensions`
say why. So does a class that asks for an API version this HIL Lab doesn't support.

## `command()`

`command(build, target, build_dir, source, plan_root=None, workspace=None, settings=None)`
returns the argv for one target:

- `build` is the plan's build (`hillab.plan.models.Build`): its `id`, `targets`, `extra_args`,
  `source` and the rest.
- `target` is the one target this job builds, from the build's `targets`.
- `build_dir` is where the build must write. Write everything there. Its path is normally
  the same each time for a plan, build and target, so a compiler that writes the path into its
  output gives the same files for the same source. HIL Lab empties it before each build, so
  every build is a full one.
- `source` is the build's `source` directory, resolved. `plan_root` is the plan's directory.
- `workspace` is the environment's directory when the system's environments run in one (see
  [Environments](#environments)), otherwise `None`.
- `settings` is the build's `with:`, as an instance of your `Settings` model with your defaults
  filled in. It is `None` for a system without `Settings`.

The command gets the build environment plus `HILLAB_TARGET`, `HILLAB_BUILD_DIR`, `HILLAB_SOURCE`,
`HILLAB_BUILD_ID` and the plan's `defaults.env`, and whatever `environment()` adds. When the plan
gives the build a container [runtime](plan-format.md#runtimes), HIL Lab runs the same argv in
the image, by the tool's name. The time limit is the build's `timeout`.

## Artifacts

HIL Lab keeps every file in the build directory that matches `default_artifacts`, or the
build's own `artifacts` globs when it sets them. `extra_files()` adds files that aren't
matched by a glob, or that live outside the build directory, under the names you give them.
The kept files go into the content-addressed artifact store together, as one artifact, which
tests of the build flash or boot.

## Sizes

`sizes()` returns `(rom_bytes, ram_bytes, how)`. `how` is a short word for the record:
`linker`, `elf`, or your tool's name. `BaseBuildSystem` reads a linker memory report from the
log if there is one, and otherwise sums the sections of the first `.elf` that was kept. Return
`None` for a size you can't tell. Gates on `rom_bytes` and `ram_bytes` then have no value to
compare.

## Toolchains

A plan can pin a toolchain with `defaults.toolchain: <name>@<version>`. HIL Lab asks each
installed system whether `name` is one of its `toolchain_names()`, and that system's
`check_toolchain(name, want, versions)` decides. `versions` is what every system's
`tool_versions()` returned. Return a `hillab.build.provenance.ToolchainCheck` with `ok`, a
message, the pin and the version found.

`tool_versions()` runs at the start of every run on a machine that builds, so keep it fast,
and return only the tools you found.

## Settings

A build system that needs options of its own gives its class a `Settings` pydantic model. A
build sets them in `with:`, beside `system:`, and `command()` gets them as its `settings`
argument. `hil check` reports a build's bad `with:` as `build_settings`, naming the build and
the setting. A system without `Settings` takes no settings, so any `with:` is an error for it.
[Settings in a plan](extending.md#settings-in-a-plan-with) has the rules every kind shares,
including the second check, with `bad_settings`, on the machine that builds.

## Environments

A build compiles against more than its own source: a Zephyr workspace, an ESP-IDF checkout, a
vendor SDK. That is its *environment*. When the environment changes, the same commit can build
differently, so HIL Lab keeps track of it. The plan says which environment a build wants, HIL
Lab picks a matching one on the machine that builds, and the run records exactly what it was.
`hil env diff` and `hil repro` then tell you what changed between two runs.

HIL Lab describes an environment by its *lock*: what a build depends on, such as versions and
commits, as a dict. A hash of the lock is the environment's *key*. Two builds with the same key
built against the same thing. [Plan format](plan-format.md#environments) shows the plan's side
for Zephyr and ESP-IDF.

A build system has environments when it has an `environment_kind`. HIL Lab's `zephyr` and
`esp-idf` systems have one each. `yocto` has none, since kas fetches the layers each build names.

### Which environment a build gets

For each build, HIL Lab asks the kind what the plan wants. Zephyr and ESP-IDF builds name theirs
with the plan's `zephyr:` and `esp-idf:` keys. A build system from a package reads it from the
build's `with:`. Then:

- If the plan names nothing, the build uses the environment HIL Lab finds on the machine without
  being told, such as the workspace `$ZEPHYR_BASE` is in. It runs with that environment as it
  is, without the kind's `variables()`. When there is none, it uses the one last adopted, with
  the kind's `variables()`, as for a named one.
- If the plan names one, the build gets the first that matches among the one HIL Lab finds,
  those adopted with `hil env adopt <path>`, and those HIL Lab built.
- If none matches, HIL Lab builds one, when the kind has a `make` method and the machine's
  `environments.build` isn't `off`. Otherwise the run doesn't start, and the message says what the
  plan wanted and what is there.

Zephyr's and ESP-IDF's kinds build a missing environment with their `make` method. A kind
without `make` builds none, so a missing one has to be adopted.

### The environment kind

`environment_kind` is an object with these:

| Attribute or method | What it does |
| --- | --- |
| `kind` | The environment's kind, recorded with it and part of its key, such as `zephyr` |
| `describes` | What `hil env adopt` takes, for its messages: "a west workspace (.west/)" |
| `found_by` | What `hil env show` says when there is none: "no west workspace (set ZEPHYR_BASE)" |
| `runs_in_workspace` | `True`: the build runs in the environment's directory, which `command()` gets as `workspace` |
| `wanted(build, plan)` | `(what the plan names, a description)` for this build. `(None, None)` when it names nothing |
| `ambient(source, provenance)` | The environment this machine has without being told, or `None`. `source` is the plan's directory, `None` for untrusted source, which must not choose it |
| `claims(path)` | Whether `path` holds an environment of this kind |
| `read(path)` | The environment at `path`, as a `hillab.build.environments.Ambient(kind, path, lock)`. Raise `ValueError` with the reason if it can't be read |
| `problem(want, env, build, ctx)` | Why `env` isn't what the plan wants, or `None` when it is |
| `variables(env, toolchain, ctx)` | The variables a build of `env` runs with, such as the SDK's path. `toolchain` is `None` for a kind of your own |
| `summary(lock)` | One line about a lock, for `hil env list` and `hil env diff` |

For example, a kind for a vendor SDK that a build names with an `sdk` setting in its `with:`:

```python
from pathlib import Path

from hillab.build.environments import Ambient


class VendorSdk:
    kind = "vendor-sdk"
    describes = "a Vendor SDK install (sdk.json)"
    found_by = "no Vendor SDK (set VENDOR_SDK)"
    runs_in_workspace = False

    def wanted(self, build, plan):
        want = build.with_.get("sdk")
        return want, want

    def ambient(self, source, provenance):
        import os

        root = os.environ.get("VENDOR_SDK")
        return self.read(Path(root)) if root else None

    def claims(self, path):
        return (path / "sdk.json").is_file()

    def read(self, path):
        import json

        try:
            info = json.loads((path / "sdk.json").read_text())
        except (OSError, ValueError) as e:
            raise ValueError(f"no Vendor SDK at {path}: {e}") from e
        return Ambient(self.kind, path, {"version": info["version"]})

    def problem(self, want, env, build, ctx):
        have = env.lock["version"]
        return None if have == want else f"the plan wants SDK {want}, {env.path} has {have}"

    def variables(self, env, toolchain, ctx):
        return {"VENDOR_SDK": str(env.path)}

    def summary(self, lock):
        return f"Vendor SDK {lock['version']}"
```

and on the build system, `environment_kind = VendorSdk()`.

Zephyr's kind has more methods, all optional: `make` to build a missing environment, `remake` to
build one again from its lock for `hil repro`, `prepare` to finish a built one for a build,
`toolchain` to pick the SDK a host build gets, and `check_image` to check a container image's
SDK. They're described on `hillab.build.environments.EnvironmentKind`, and a kind of your own
doesn't need them.

### What goes in the lock

The key is computed from the lock, so put in it everything a build depends on, and nothing that
changes without changing the build: not a path, not a time. A lock you change in a new version
of your package gives every environment a new key.

## Errors and blame

The command's exit code decides the build's status:

- `0`: the build passed. HIL Lab collects the artifacts and measures the size.
- `127` (command not found): the build is `broken` with `build_tool_missing`. The machine is
  missing the tool, which isn't the code's fault.
- Anything else: the build `failed` with `build_failed`, and the first error line of the log
  in its message.

A build that runs past its `timeout` is stopped and `failed` with `build_timeout`.

A build whose `with:` the machine that builds refuses is `broken` with `bad_settings`. A reason
from `preflight()` stops the run before anything builds, and `hil check` reports it too.

## Packaging

Register each system in the `hillab.build_systems` entry-point group, under its name:

```toml
[project.entry-points."hillab.build_systems"]
cmake = "my_build_systems:CMake"
```

Install the package into HIL Lab's own environment wherever plans are checked and built: your
own machine for `hil check` and `hil run`, the coordinator, and every worker that offers
its builds. [Install](install.md#packages-your-tests-and-extensions-use) shows how.
`hil check` reports a system that isn't installed (`unknown_build_system`) and lists the ones
that are. A worker offers builds of a system with `hil worker --builds cmake`.

`hil extensions` lists the build systems installed here, with where each comes from.

## Testing a build system

Test `command()` on its own: build a `Build` with `Build.model_validate({...})` and check the
argv it returns. To run a build through HIL Lab, put the system in a plan and run
`hil run --builds-only`. A system whose command is a small script that writes a file into
`build_dir` builds without any toolchain, which is how HIL Lab's own tests check a system from a
package end to end.

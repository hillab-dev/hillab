---
description: Every key of hillab.yaml, the plan that says what to build, which tests to run, what hardware they need and what decides a pass.
---

# Plan format

A plan, `hillab.yaml` at the root of your repository, tells HIL Lab what to build, which tests
to run, what hardware they need, and which results decide whether a run passes. It describes the
hardware by what it is (a board, a revision, a meter), never by lab, station or serial number, so
the same plan runs on any lab that has matching boards. `hil check` (`hil` is an alias for `hillab`)
validates everything on this page and prints the jobs each event would run. The JSON Schema is
[`schemas/plan.schema.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/plan.schema.json).

## An example

Three plans, trimmed from the examples in
[`examples/`](https://github.com/hillab-dev/hillab/tree/main/examples), one per platform:

=== "Zephyr"

    From [`zephyr-hil-demo`](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/hillab.yaml):
    builds one app for two boards and QEMU, runs unit tests on `native_sim`, runs a smoke test on
    QEMU and on real boards, and fails a push if ROM grows more than 1%.

    ```yaml
    schema_version: "1"
    name: zephyr-hil-demo

    defaults:
      toolchain: "zephyr-sdk@1.0.1"
      timeout: 10m

    builds:
      - id: app
        source: app
        targets: [nrf52840dk/nrf52840, esp32c3_devkitc/esp32c3, qemu_cortex_m3]

    tests:
      - id: unit
        runner: twister
        args: ["-T", tests/unit]
        variants:
          host: { provider: native_sim, target: native_sim/native/64 }

      - id: smoke
        build: app
        runner: pytest
        entry: tests/hil/test_smoke.py
        owner: firmware-team
        severity: critical
        timeout: 3m
        variants:
          emu: { provider: qemu, target: qemu_cortex_m3 }
          hw: { provider: lab, requires: { board: [nrf52840dk, esp32c3_devkitc] } }

      - id: timing
        build: app
        runner: pytest
        entry: tests/hil/test_timing.py
        needs: [smoke]
        retries: 1
        variants:
          hw: { provider: lab, requires: { board: nrf52840dk, loopback: true } }
        limits:
          ping_rtt_p50: { max: 30ms }

    gates:
      - id: rom-growth
        measurement: build.rom_bytes
        targets: [nrf52840dk/nrf52840, esp32c3_devkitc/esp32c3]
        rule: "delta_pct <= 1.0"
      - id: must-pass
        tests: [unit, smoke]
        rule: passed

    events:
      push:
        branches: [main]
        run: [unit, smoke, timing]
      tag:
        tags: ["v*"]
      manual: {}
    ```

=== "ESP-IDF"

    From [`esp-idf-demo`](https://github.com/hillab-dev/hillab/blob/main/examples/esp-idf-demo/hillab.yaml):
    builds the app and its Unity test app for the ESP32-C3, and runs both on a board.

    ```yaml
    schema_version: "1"
    name: esp-idf-demo

    defaults:
      toolchain: "esp-idf@v6.1"
      timeout: 10m

    builds:
      - id: app
        system: esp-idf
        targets: [esp32c3]
      - id: unit
        system: esp-idf
        source: test                     # the Unity test app
        targets: [esp32c3]

    tests:
      - id: smoke
        build: app
        runner: pytest
        entry: tests/hil/test_smoke.py
        variants:
          hw: { provider: lab }          # a station whose chip is the build's target
      - id: unit
        build: unit
        runner: pytest
        entry: tests/hil/test_unit.py
        variants:
          hw: { provider: lab }

    gates:
      - id: rom-growth
        measurement: build.rom_bytes
        rule: "delta_pct <= 5"
      - id: must-pass
        tests: [smoke, unit]
        rule: passed

    events:
      push:
        branches: [main]
      manual: {}
    ```

=== "Yocto"

    From [`yocto-qemu`](https://github.com/hillab-dev/hillab/blob/main/examples/yocto-qemu/hillab.yaml):
    builds `core-image-minimal` for QEMU and for the FRDM-IMX93, and runs ptest and oeqa on
    each.

    ```yaml
    schema_version: "1"
    name: yocto-qemu

    builds:
      - id: image
        system: yocto
        kas: kas/qemuarm64.yml
        machine: qemuarm64
      - id: frdm
        system: yocto
        kas: kas/frdm-imx93.yml
        machine: imx93-11x11-lpddr4x-frdm

    tests:
      - id: ptest
        build: image
        runner: ptest
        packages: [zlib, lzo, bzip2]
        timeout: 30m
        variants:
          qemu: { provider: qemu }
      - id: ptest-frdm
        build: frdm
        runner: ptest
        packages: [zlib, lzo, bzip2]
        timeout: 30m
        share_lease: true                # the next test boots the image this one wrote
        variants:
          hw: { provider: lab }
      - id: oeqa-frdm
        build: frdm
        runner: oeqa
        args: [ping, ssh, scp, date, df]
        share_lease: true
        variants:
          hw: { provider: lab }
    ```

Two more examples, `ip-ping` and `ble-link`, run on a simulated IP network and on BabbleSim;
[simulation and multi-node tests](simulation.md) walks through them.

## YAML rules

Plans are YAML 1.2, read with a safe loader. HIL Lab rejects:

- anchors and aliases;
- unquoted `yes`, `no`, `on`, `off`, `y` and `n`. Quote them if you mean the string.

Quote anything that looks like a version: `schema_version: "1"`,
`toolchain: "zephyr-sdk@1.0.1"`, `rev: "B"`.

## Top level

| Key | Meaning |
| --- | --- |
| `schema_version` | `"1"`, quoted (required) |
| `name` | The project's name: letters, digits, `.`, `_` and `-` |
| `include` | Local YAML fragments merged into the plan. They can hold `builds`, `topologies`, `tests`, `gates`, `events` and `defaults`. Fragments must be local files, not git refs |
| `defaults` | `toolchain`, `zephyr`, `esp-idf`, `manifest`, `timeout` (default `10m`), `env` and `runtime` |
| `builds` | What to build (see [Builds](#builds)) |
| `topologies` | Sets of nodes a test runs on (see [Topologies](#topologies)) |
| `tests` | What to run (see [Tests](#tests)) |
| `gates` | Which results decide the run's outcome (see [Gates](#gates)) |
| `events` | What runs when (see [Events](#events)) |
| `flaky` | The window HIL Lab judges flakiness over: `{ runs: 20, days: 14 }` (the defaults) means the last `runs` runs of a test, none older than `days`. A test can set its own. See [Flaky tests](flaky-tests.md) |
| `known_issues` | Mutes for failures you already know about (see [Known issues](#known_issues)) |

`defaults.runtime`, `defaults.zephyr`, `defaults.esp-idf` and `defaults.toolchain` are covered
under [Where builds and tests run](#where-builds-and-tests-run).

## Builds

Each entry in `builds[]` produces one build job per target.

| Key | Meaning |
| --- | --- |
| `id` | The build's id |
| `system` | `zephyr` (the default, `west build`), `esp-idf` (`idf.py build`), `yocto` (`kas build`, see [Yocto builds](#yocto-builds)), or the name of a build system a package adds (see [Writing build systems](writing-build-systems.md)) |
| `with` | Settings for the build system, if it takes any (see [Settings](#settings)) |
| `source` | The app directory, relative to the plan (default `.`) |
| `targets` | Zephyr: board targets, such as `nrf52840dk/nrf52840` or `qemu_cortex_m3`. ESP-IDF: chips, such as `esp32c3` or `esp32s3`. Yocto: machines, such as `qemuarm64` |
| `kas`, `machine`, `image` | Yocto only. `kas` is the kas file, relative to the plan; join several with `:`. `machine` is the same as `targets: [<machine>]`. `image` is the image to build, if it isn't the kas file's `target` |
| `timeout` | This build's time limit. The default is `defaults.timeout`, except for Yocto, where it is `6h` unless `defaults.timeout` is set |
| `extra_args` | Zephyr: passed to CMake (`west build -- ...`). ESP-IDF: passed to `idf.py` before `build`, for example `-DSDKCONFIG_DEFAULTS=sdkconfig.ci` |
| `snippets` | Zephyr only: `west build -S ...` |
| `artifacts` | Globs relative to the build directory. The default for Zephyr is `zephyr/zephyr.{elf,hex,bin}`. For ESP-IDF it is `flasher_args.json`, `*.elf`, `*.bin`, and every image `flasher_args.json` names |
| `zephyr`, `esp-idf` | The framework this build uses, if not the one in `defaults` (see [Environments](#environments)) |
| `runtime` | Where this build runs, if not `defaults.runtime` (see [Runtimes](#runtimes)) |
| `secrets` | Names of coordinator secrets the build needs. Trusted runs only. See [Secrets](secrets.md) |
| `command` | A shell command to run instead of the build system's. It gets `HILLAB_TARGET`, `HILLAB_BUILD_DIR` and `HILLAB_SOURCE`. It may write `qemu-command.json`, an argv with `{kernel}` and `{workdir}` placeholders, for the QEMU provider |

Every build records three measurements in its `build` phase: `rom_bytes`, `ram_bytes` and
`build_time`.

`hil check` reports a `system` that isn't installed where it runs, and lists the ones that
are:

```text
hillab.yaml:6: error: build 'app': build system 'cmake' is not installed (installed: esp-idf, yocto, zephyr); a plug-in adds one under the hillab.build_systems entry point group [unknown_build_system]
```

A build with its own `command` doesn't run its system, so its `system` isn't checked.

### ESP-IDF builds

An ESP-IDF build keeps `sdkconfig` in the build directory instead of the project, so builds for
different chips don't interfere and the checkout stays clean. It stores `sdkconfig` and the
component manager's `dependencies.lock` with the images.

`rom_bytes` is the image's size in flash and `ram_bytes` is the chip's RAM in use, both from
ESP-IDF's `esp_idf_size`.

The build's jobs run on devices whose `chip` label matches the target. That label defaults to the
`esptool` flash driver's `chip` setting.

### Reproducible builds

Rebuilding the same source gives the same artifact, wherever it's checked out or built. To get
there, a Zephyr build maps the paths that compilers write into the binary (debug info,
`__FILE__`) to fixed names. It does this through `EXTRA_CFLAGS`, `EXTRA_CXXFLAGS` and
`EXTRA_AFLAGS`, added after the plan's own, and through `NSI_BUILD_C_OPTIONS` for native_sim's
runner.

| Path | Becomes |
| --- | --- |
| the west workspace | `/hillab/ws` |
| the project (the plan's directory) | `/hillab/plan` |
| the build's `source` | `/hillab/src` |
| the build directory | `/hillab/build` |

This is what lets `hil repro`, which rebuilds from a fresh checkout, compare artifacts byte
for byte. To point a debugger at your sources, add a substitution. In gdb, for example:
`set substitute-path /hillab/src <your source>`, plus `/hillab/ws` for Zephyr's own sources.

`command:` builds and ESP-IDF builds aren't mapped. ESP-IDF has its own option for this,
`CONFIG_APP_REPRODUCIBLE_BUILD`.

### Yocto builds {#yocto-builds}

A `system: yocto` build runs `kas build <kas file>` once per machine:

```yaml
builds:
  - id: image
    system: yocto
    kas: kas/qemuarm64.yml
    machine: qemuarm64
```

It runs in the kas image (`ghcr.io/siemens/kas/kas`), at a
[version](platform-support.md#tool-versions) HIL Lab pins by digest, unless the build names its own
`runtime`. With `runtime: host` it runs the `kas` on `PATH`.

- Each build keeps a work directory per machine under
  `<home>/work/yocto/`, holding the layers kas checks out and bitbake's `TMPDIR`, so the next
  build reuses it. Downloads and sstate are shared by every build on the machine, in
  `<home>/cache/yocto/{downloads,sstate}`.
- The machine's `config.yaml` limits builds with `builds: {cpus, memory}`
  (see [config format](config-format.md#builds)). That sets the container's CPUs and memory, and
  bitbake's `BB_NUMBER_THREADS` and `PARALLEL_MAKE`.
- Artifacts come from `tmp/deploy/images/<machine>/`, under their stable (symlink) names.
  The default set is `*.rootfs.wic*`, `*.rootfs.ext4*`, the manifest, the SPDX SBOM,
  `*.qemuboot.conf`, `*.testdata.json`, the kernel (`Image`, `zImage` or `bzImage`), `*.dtb`,
  and i.MX's boot image `imx-boot`.
- A kas file with NXP's layers (meta-freescale, meta-imx) builds only on a machine
  whose owner accepted NXP's EULA, with `builds: {accept_licenses: [fsl-eula]}` in its
  `config.yaml`. `hil check` warns about it (`needs_license`). A plan can't accept a license
  on the machine owner's behalf.
- The record keeps the kas lock (`kas dump --lock`) as the attachment
  `kas.lock.yml`, its hash as `environment.kas.lock`, and each layer's commit as
  `environment.layer.<repo>`.
- A build killed partway through (exit 130, 137 or 143, from a Docker
  restart for example) leaves half-written objects behind. The runner cleans the recipes whose
  tasks were running (`bitbake -c clean`) and retries once. A build interrupted in an earlier run
  is cleaned before the next one starts.

## Tests

| Key | Meaning |
| --- | --- |
| `id` | The test's id |
| `build` | The build whose artifact the test uses. Required for `runner: hillab` without a `topology` |
| `topology` | The topology whose nodes the test runs on. The nodes carry the builds (see [Topologies](#topologies)) |
| `runner` | `hillab` (the test kit), `pytest` (see [pytest tests](#pytest-tests)), `twister` (native_sim), `command` (writes JUnit XML to `$HILLAB_OUT`), `ptest` (see [ptest tests](#ptest-tests)), `oeqa` (see [oeqa tests](#oeqa-tests)), or one an installed package adds. `hil check` reports a runner that isn't installed |
| `with` | Settings for the runner, for a runner that takes them (see [Settings](#settings)) |
| `entry` | For the test kit, `path/to/file.py:name`. For pytest, a file, a directory or a node id (`file.py::test_x`) |
| `args` | Twister, pytest or `ptest-runner` arguments (`["-k", "not slow"]`), oeqa's suites (`TEST_SUITES`), or the command to run |
| `packages` | `ptest` only: the packages whose ptests run (default: every installed one) |
| `variants` | A map of name to variant (see [Variants](#variants)). At least one |
| `needs` | Tests that must pass first, in each of their selected variants |
| `targets` | Narrow the targets this test runs on |
| `timeout` | The time limit per attempt |
| `retries` | How many times to re-run a `failed` attempt. A pass after a failure is stored as `flaky` and `retried_pass` |
| `flaky` | This test's own flakiness window (`runs`, `days`), instead of the plan's |
| `share_lease` | Linux stations only. After this test passes, the run's next test of the same build that also sets `share_lease` boots the image already on the board instead of writing it again. The known-good image goes back after the last one. Never used for untrusted runs. The run record counts each job's `image_writes` and `known_good_writes` |
| `owner`, `severity` | Labels on the record. `severity` is `blocker`, `critical`, `normal`, `minor` or `trivial` |
| `limits` | Measurement name to `min`, `max`, `marginal_min`, `marginal_max`, `equals` or `regex`. These override the test's own limits. [Units](writing-tests.md#units) in the values (`15uA`, `2s`) must match the declared unit. For a measurement with dimensions, the limits apply to every point |
| `params` | Name to a plain value (a string, number, boolean, or a list of them). The test reads them as `t.params` or through the pytest `params` fixture. A variant's own `params:` override these key by key (`hw: { provider: lab, params: { baud: 1000000 } }`), and the merged params go on the record |
| `secrets` | Names of coordinator secrets the test needs. Trusted runs only. See [Secrets](secrets.md) |

### Variants

A variant says where a test runs: on hardware, in QEMU, or in a simulator. A test can have
several, and events pick which ones run.

| Key | Meaning |
| --- | --- |
| `provider` | `lab` (hardware), `qemu` (emulated), `native_sim` (a Zephyr `native_sim` build run as a process on the host; works with every runner), `bsim` (BabbleSim, see [BabbleSim nodes](#babblesim-nodes-bsim)), or one an installed package adds. `native_sim` and `bsim` need Linux, either a Linux host or a container runtime (see [Where jobs run](#where-jobs-run)). Elsewhere, a run refuses a `hillab` or `pytest` test on them before building, and `hil check` warns. `hil check` reports a provider that isn't installed (`unknown_provider`) |
| `with` | Settings for the provider, for a provider that takes them (see [Settings](#settings)) |
| `target` | For `qemu` and `native_sim`, the target to run. For `lab`, it narrows the expansion |
| `requires` | `lab` only. A selector (see [Selectors](#selectors)), or a list with one selector per topology role (`- { role: client, board: nrf52840dk }`) |
| `impairments` | Replaces the topology medium's impairments for this variant, so you can have a clean `sim` and a lossy `sim-lossy` that different events pick. Needs an `ip` or `ethernet` medium |
| `seed` | Fixes a simulated attempt's seed (see [native_sim nodes](#native_sim-nodes) and [BabbleSim nodes](#babblesim-nodes-bsim)). Without it, each attempt draws one |
| `sim_length` | `bsim` only: the simulated time, default `60s`. The same as `with: { sim_length: ... }`. Set it in one place or the other |
| `runtime` | Where this variant's simulated tests run, if not `defaults.runtime` |
| `params` | Applied over the test's `params`, key by key |

A `lab` variant expands to one job per build target for which at least one inventory device has
a matching `target` and satisfies the selector. It leaves out the targets a simulator runs, such
as `qemu_*`, `native_sim` and `*_bsim`. A simulated variant without a `target` runs on the
build's targets that its provider runs: a `qemu` variant on the `qemu_*` targets, for example.

### Selectors

A selector is a map of label to constraint. It is matched against a device's labels merged over
its station's labels.

| Constraint | Example |
| --- | --- |
| Exact value | `board: nrf52840dk` |
| One of a set | `board: [a, b]` |
| Revision comparison | `rev: ">=B"`. Letters compare alphabetically; numbers and dotted numbers compare numerically |
| Present | `meter: true` |
| Absent | `meter: false` |

Every device also has a `target` label and one label per kind of instrument wired to it. The
[inventory format](inventory-format.md) lists the labels a device gets automatically.

### pytest tests

With `runner: pytest`, each attempt runs pytest on `entry` in its own process, with the node
leased for the whole session. `entry` is a file, a directory or a node id
(`tests/hil/test_ble.py::test_pair`), and `args` are passed to pytest (`["-k", "not slow"]`).
Tests get the hardware through fixtures, such as `dut`, `measure` and `hillab`:

```python
import pytest


@pytest.fixture(scope="module")
def booted(dut, hillab):
    dut.power.cycle()
    dut.flash(hillab.artifact)
    dut.console.expect("app ready", timeout="10s")
    yield dut
    dut.power.off()


def test_crc(booted):
    booted.console.send("crc hillab\r\n")
    m = booted.console.expect(r"crc (0x[0-9A-F]{4})", timeout="3s")
    assert m.group(1) == "0xFA57"
```

[Writing a hardware test](writing-tests.md#fixtures) lists every fixture.

Each test function becomes a phase of the record (`test_board.py::test_crc`) and a case under
its file. Results follow the test kit's rules:

- An `assert` or `pytest.fail` is `failed`: the code's fault.
- A driver error is diagnosed as the test kit does it. A lost board is the station's fault, so
  the attempt is `broken` and retried.
- A fixture or collection error is the test's fault (`broken`).
- Collecting nothing is `no_tests`.

The plan's `limits` apply to `measure()` by name. pytest's output is attached as `pytest.log`.
Your project's own `conftest.py` and pytest configuration load as usual.

### ptest tests

With `runner: ptest`, the test boots its Yocto build's image in QEMU and runs `ptest-runner` on
the console. The image needs `ptest-runner`, the packages' ptests, and a root login without a
password (`empty-root-password`), as in `examples/yocto-qemu`:

```yaml
tests:
  - id: ptest
    build: image
    runner: ptest
    packages: [zlib, lzo, bzip2]
    timeout: 30m
    variants:
      qemu: { provider: qemu }
```

- QEMU is the build's own, run headless by its `runqemu` from the stored kernel and rootfs, with
  user-mode networking and in snapshot mode, so nothing the test does persists. The test
  therefore runs on the machine that built the image, which needs Python and `zstd`.
- The boot is checked in stages: the kernel (`Linux version`, within 60 s), a login prompt
  (300 s), then a root shell (30 s). A stage that doesn't arrive is `kernel_timeout`,
  `login_timeout` or `shell_timeout`, and the test is `broken`. The `boot` phase measures
  `boot_time`.
- Each package becomes a group of cases, `ptest:<package>`, with one case per `PASS:`, `FAIL:` or
  `SKIP:` line and the package's `DURATION:`. A package that times out or is cut off gets a
  failed case (`timeout` or `incomplete`). The output is attached as `ptest.log`.
- With a `lab` variant on a Linux board's build, the image is first written to the board and
  booted through U-Boot (see [Yocto and embedded Linux](linux-boards.md)).

### oeqa tests

With `runner: oeqa`, the test runs Yocto's own runtime tests, `testimage`, which boots the image
in QEMU and tests it over SSH. `args` lists the suites (`TEST_SUITES`). Without it, the kas
file's or Yocto's defaults for the image apply.

```yaml
tests:
  - id: oeqa
    build: image
    runner: oeqa
    args: [ping, ssh, scp, date, df]
    variants:
      qemu: { provider: qemu }
```

- It runs `kas build --task testimage` again in the build's work directory, in the build's
  runtime and with the machine's build limits, so it runs on the machine that built the image.
  HIL Lab adds a kas file of its own that sets `IMAGE_CLASSES += "testimage"`, boots QEMU
  headless with user-mode networking (`TEST_RUNQEMUPARAMS = "slirp nographic"`, no TAP or root),
  and sets the suites.
- testimage tests whatever is in the deploy directory, so HIL Lab checks that it holds the test's
  image before and after. If it doesn't, because a later build replaced it or testimage rebuilt
  it, the test is `broken` (`image_changed`).
- Each module becomes a group of cases, `oeqa:<module>`, with one case per `<Class>.<method>`,
  its duration and, unless it passed, its log. QEMU that doesn't start is `boot_failed`
  (`broken`). The attachments are `oeqa.log` and this run's `testresults.json`.
- With a `lab` variant on a Linux board's build, the image is written to the board and booted
  through U-Boot first, and oeqa runs the tests the build exported (`testexport`) against the
  board over SSH.

## Settings (`with:`) {#settings}

A build system, runner or provider can take settings of its own. Give them in `with:`, beside
the key that names it:

| `with:` on | Beside | Built-ins that take settings | `hil check` error |
| --- | --- | --- | --- |
| A build | `system:` | None | `build_settings` |
| A test | `runner:` | None | `runner_settings` |
| A variant | `provider:` | `bsim`: `sim_length`, the simulated time (default `60s`) | `provider_settings` |

```yaml
builds:
  - id: app
    system: cmake                        # a build system from a package
    targets: [stm32f4]
    with: { preset: release, jobs: 8 }

tests:
  - id: selftest
    runner: tap                          # a runner from a package
    args: ["./scripts/selftest.sh"]
    with: { file: result.tap, todo: fail }
    variants:
      host: { provider: native_sim, target: native_sim }
  - id: hr-link
    topology: hr
    runner: pytest
    entry: tests/test_hr.py
    variants:
      sim: { provider: bsim, with: { sim_length: 10s } }
```

Each extension defines its settings, so its own documentation lists them. The `tap` runner is
[`examples/runner-tap`](https://github.com/hillab-dev/hillab/tree/main/examples/runner-tap).

`hil check` checks `with:` against the settings the extension declares. These are errors:

- a setting it doesn't have, which is often a typo
  (`with.fiel: not a setting (settings: file, todo)`);
- a value of the wrong type, or one it doesn't accept (`with.todo: Input should be 'skip' or
  'fail'`);
- a required setting that `with:` leaves out;
- any `with:` at all for an extension that takes no settings, which includes every built-in
  except `bsim`.

Each error names the build or test (and variant), the extension and the setting, and points at
its line in the plan. With `todo: maybe` on the `tap` test, `hil check` prints something like:

```text
hillab.yaml:7: error: test 'selftest': runner 'tap': with.todo: Input should be 'skip' or 'fail' [runner_settings]
```

Other rules:

- A setting left out gets the extension's default.
- When the extension isn't installed where you run `hil check`, the check reports it as
  unknown and leaves `with:` alone.
- A build with its own `command` doesn't run its build system, so `hil check` warns that its
  `with:` is unused (`build_settings_unused`).
- `bsim`'s `sim_length` can also be set on the variant itself. Set it in one place or the other.
- The machine that runs the job checks `with:` again with its own copy of the extension. A build
  or attempt it refuses is `broken` (`bad_settings`).

To write an extension that takes settings, see
[settings in a plan](extending.md#settings-in-a-plan-with).

## Topologies

A test that drives several nodes names a topology: its nodes, each with a role and a build, and
the medium that connects them. Tests address nodes by role (`node("client")` in pytest,
`t.node("client")` in the test kit), so the same test can run on a simulated variant and a
hardware one. [Simulation and multi-node tests](simulation.md) is the guide.

```yaml
topologies:
  echo-pair:
    nodes:
      - { role: client, build: client }
      - { role: server, build: server }
    medium:
      kind: ip
      impairments:
        - { link: client-server, delay: 80ms, jitter: 20ms, loss: "2%" }

tests:
  - id: echo
    topology: echo-pair
    entry: tests/echo.py:test
    variants:
      sim: { provider: native_sim }
      sim-lossy: { provider: native_sim, impairments: [{ link: "*", loss: "10%" }] }
```

| Key | Meaning |
| --- | --- |
| `nodes` | One or more `{ role, build }`. Roles are unique. A test's jobs run on the targets that every node's build shares. A per-node `provider` is reserved for topologies that mix providers, which HIL Lab doesn't run |
| `same_host` | `true` leases every node's station from one bench host, so that times from its boards can be compared. Default `false`: any stations of one lab. Only the `lab` provider reads it |
| `medium.kind` | `ip`, `ethernet` or `ble`, at most one per topology. The schema refuses other media |
| `medium.services` | Reserved for helper services on the network, such as an echo server or a broker. `hil check` refuses it: run a helper with `network.run()`, or as a node |
| `medium.impairments` | `{ link, delay, jitter, loss, duplicate, reorder, rate }`. `link` is two roles joined by `-` (`client-server`), or `*` for every link. Only an `ip` or `ethernet` medium takes impairments |

A test without a `topology` gets an implicit one-node topology, `dut`, with the test's `build`.
In a test, that only node is also `dut`. Each node's image is `node(role).image`, and
`hillab.artifact` is the first node's. A one-node topology runs on a station's device whatever
that device's role in the inventory, and the record notes the topology in its `environment`.

### Which providers run a topology {#which-providers-run-a-topology}

| Provider | Several nodes | Medium |
| --- | --- | --- |
| `native_sim` | Yes, one process per node | `ip` or `ethernet`, or none |
| `bsim` | Yes, BabbleSim devices on one radio | `ble`, or none |
| `lab` | Yes, one station per role | `ble` (the air between the boards), or none |
| `qemu` | No | None |

A provider from a package says what it runs. One-node topologies run on every provider. Only the
`hillab` and `pytest` runners address a topology's nodes, so a test with several nodes needs one
of them. `hil check` refuses a topology that its variant's provider or its runner can't run.

### Several stations at once

A multi-node topology on `lab` leases one station per role, all together or not at all, so a job
never holds one board while it waits for another. Give `requires` as a list to set a selector
per role. A role the list leaves out takes any device of the target. A map applies to every
role.

```yaml
variants:
  hw:
    provider: lab
    requires:
      - { role: central, board: nrf52840dk }
      - { role: peripheral, board: nrf52840dk, rev: ">=B" }
```

Each node is the matching device of its station, flashed with its role's image
(`node("central").image`) and logged as `console-<role>.log`. The record's `environment` lists
the stations by role.

- With `same_host: true` on the topology, all the stations come from one bench host: one agent's,
  or the coordinator's own. If no host has a station for every role, the job is `unschedulable`.
- A role that no device matches is an error in `hil check` (`lab_no_target`). In a run, the job
  is `unschedulable`.
- Roles that can't each get a station of their own are `unschedulable`.
- The canary, teardown and health accounting run per station. A station diagnosis on such an
  attempt counts against all of its stations, since the record doesn't say which board
  misbehaved.

### native_sim nodes

Each node of a `native_sim` test is its build's `zephyr.exe`. It starts when the test powers it
on (`node(role).power.on()`, after `flash(node(role).image)`), with its UART on the node's
console (`-uart_stdinout`), logged as `console-<role>.log`. A test's nodes take one `host`
worker slot each, up to the pool's size.

Node `i`, in role order, gets the attempt's seed plus `i`, passed as `-seed` when the app has
native_sim's entropy driver. Nodes therefore draw different random values, such as a random
MAC, and the same values on a rerun. See
[replay a run from its seed](simulation.md#replay-a-run-from-its-seed).

Teardown stops every node and checks that none is left. A node that outlives it is
`sim_cleanup_failed`, and the attempt is `broken`. [Cleanup](simulation.md#cleanup) covers a
test process that is killed before its teardown runs.

#### Simulated IP networks

With an `ip` or `ethernet` medium, each attempt gets a network of its own: a bridge and a TAP per
node. On a host, this needs Linux and, on Ubuntu, a helper installed once; see
[simulated networks on a host](simulation.md#simulated-networks).

- Each node gets its TAP, a MAC and an IPv4 address in `192.0.2.0/24` (`.1`, `.2`, ... in role
  order) through native_sim's options (`-eth-if`, `-mac-addr`, `-ipv4-addr`). The builds need
  `CONFIG_ETH_NATIVE_TAP` and networking, but no addresses of their own. A build with
  `CONFIG_ETH_NATIVE_TAP_RANDOM_MAC` draws its MAC from its seed instead.
- The host side has `192.0.2.254`, and `2001:db8::254/64`, the prefix Zephyr's network samples
  configure for IPv6.
- Impairments apply in each direction, so a `delay` of 80ms is 160ms round trip. A node's
  impairments follow the TAP it sends from, not its MAC or address, so they apply whatever the
  firmware configures.
- An app that uses Zephyr's POSIX API (`CONFIG_POSIX_API`, as Zephyr's socket samples do) needs
  an embedded C library: picolibc, which comes with the toolchain or as the west module.
  Without it, Zephyr falls back to the host's C library, and the app's `socket()` calls reach
  the host instead of Zephyr's network stack. They fail with errno 93, or block the whole
  simulation in a host `accept()`, and the node never answers on the network. Apps that use
  Zephyr's own APIs (`zsock_*`, the net shell) aren't affected.

In a test, `hillab.network` (`t.network` in the test kit) has `address(role)`, `host_address`
(`192.0.2.254`), `host_address6`, and `run(argv)`, which runs a command on the network, such as
`ping`, `nc` or a test server:

```python
def test_reachable(hillab):
    net = hillab.network
    res = net.run(["ping", "-c", "3", net.address("server")])
    assert res.returncode == 0, res.stdout
```

### BabbleSim nodes (`bsim`) {#babblesim-nodes-bsim}

A `bsim` variant runs a topology's nodes as BabbleSim devices on one simulated 2.4 GHz radio. It
is for `*_bsim` builds (`nrf52_bsim`, `nrf5340bsim/...`). Its medium, if it names one, is `ble`.
The host needs BabbleSim; see [BabbleSim on a host](simulation.md#babblesim).

```yaml
topologies:
  hr:
    nodes:
      - { role: central, build: central }
      - { role: peripheral, build: peripheral }
    medium: { kind: ble }

tests:
  - id: hr-link
    topology: hr
    runner: pytest
    entry: tests/test_hr.py
    variants:
      sim: { provider: bsim, with: { sim_length: 10s } }
```

- A node joins the simulation when the test powers it on after flashing its image. It can join
  only once: after that it can't be power-cycled, reset or reflashed (`not_supported`). The
  simulation waits until every node has joined.
- The simulation runs for `sim_length` of simulated time (default `60s`), which takes far less
  real time. When it ends, the devices exit and each console holds the whole run, which
  `expect()` reads as usual.
- Console lines carry BabbleSim's prefix, the device and the simulated time
  (`d_00: @00:00:01.000000  ...`). Time a behaviour from those stamps, not from `matched_at`,
  which is host time.
- The radio gets the attempt's seed, and node `i` (in role order) gets the seed plus `i + 1`.
  The same seed replays the same run, console for console.
- Each device's Tx, Rx, RSSI and CCA, as BabbleSim's CSV dumps, is attached under `radio/`.
- Teardown stops the devices and the radio and removes BabbleSim's FIFOs. Anything that
  outlives it is `sim_cleanup_failed`, as for `native_sim`.

## Gates

Gates decide a run's outcome. Each gate checks either that tests passed or that a measurement
stayed within a rule.

| Key | Meaning |
| --- | --- |
| `id` | The gate's id |
| `tests` + `rule: passed` | Every job of these tests (or `test:variant`) that the event selected must pass. A `broken` job makes the gate `unknown`, not `failed` |
| `measurement` + `rule` | `build.rom_bytes` or `build.ram_bytes`, per target. For example `"delta_pct <= 1.0"`, `"value < 256KiB"` or `"delta <= 2KiB and delta_pct <= 1"` |
| `measurement` + `test` + `rule` | A test's measurement (`phase.name`), per job of that test (or `test:variant`), compared with the baseline run's job for the same variant and target. See below |
| `targets` | Limit a measurement gate to these targets |
| `baseline` | A ref, commit or run id to compare with. The default is the last completed run on the same branch |

A test measurement gate catches drift that is still inside the test's limits. For example,
`measurement: idle_current.idle_current`, `test: power`, `rule: "delta_pct <= 10"` catches idle
current creeping up. The value counts even if the test failed. A job with no value makes the gate
`unknown`, or `failed` if the job failed. If the baseline ran on another station, the gate notes
it.

The run's outcome follows from its gates:

- `failed` if any gate failed;
- `incomplete` if any gate is `unknown`;
- `passed` otherwise.

A plan without gates gets one implicit gate that covers every job. A failure muted by a
`known_issues:` entry counts neither way: the gate's result comes from the other jobs, and the
gate lists the muted ones.

## Known issues {#known_issues}

A `known_issues:` entry mutes a failure you already know about. The test still runs and its
result is recorded, but the failure doesn't turn a gate red until the entry expires.

```yaml
known_issues:
  - test: blink                 # a test id, test::case, or a glob of either (blink*, ptest::net-*)
    issue: https://github.com/acme/fw/issues/42
    owner: alice
    expires: 2027-01-15         # the last day it mutes; at most 90 days ahead
    match: "timeout waiting for 'LED on'"   # optional
    variant: hw                 # optional, as are target and station (globs)
```

| Key | Meaning |
| --- | --- |
| `test` | A test id, or `test::case` for a case in its results tree (`ptest::net/tcp-*`). Globs are allowed. With a case, every failing case of the job must match, so another failure in the same suite still counts |
| `issue`, `owner` | Where the issue is tracked, and who is fixing it (both required) |
| `expires` | Required, at most 90 days ahead. From the day after, the entry mutes nothing and the test gates again. `hil check` warns a week before and again once it has expired |
| `match` | Mute only failures whose message, code diagnoses or failing cases' messages contain this text |
| `variant`, `target`, `station` | Narrow the entry to these (globs) |

Only `failed` is muted. `broken` is the lab's fault and already counts separately. A muted
failure is recorded as `failed` with `muted: <issue>`.

`hil triage link` does something different: it adds a note shown next to failures and never
changes a gate.

## Events

`events` decides what runs when. Each event can list what it runs in `run`, as tests or
`test:variant`. Without `run`, an event runs every test and variant. `targets` narrows the whole
event. Selecting a test without the tests it `needs` is an error.

| Event | When it runs |
| --- | --- |
| `push` | On a push. `branches` takes globs |
| `tag` | On a tag. `tags` takes globs |
| `manual` | When you start it by hand |
| `submit` | When another CI hands a run over with `hil submit` (see [running from your CI](ci-submit.md)) |
| `pr` | On pull request heads, when the repository's entry in `config.yaml` has `pull_requests: true`. `branches` takes globs for the PR's base. PRs from forks wait for approval (see [security](security.md)) |
| Any other name | A scheduled event, which needs `cron` |

A scheduled event looks like `nightly: {cron: "0 2 * * *"}`. When the time comes, the daemon
starts a run on the head of the repository's default branch, or on the event's first literal
`branches` entry. Times are in the coordinator's local time. Times missed while the daemon was
down aren't caught up.

`hil run --event <name>` runs any event by hand.

## Where builds and tests run

By default, builds and simulated tests run on the host, with the Zephyr, ESP-IDF and SDK that
HIL Lab finds there. These keys change that:

| Key | Set in | Meaning |
| --- | --- | --- |
| `runtime` | `defaults`, a build, a variant | `host`, or a container image (see [Runtimes](#runtimes)) |
| `zephyr`, `esp-idf` | `defaults`, a build | The framework version (see [Environments](#environments)) |
| `manifest` | `defaults` | Short for `zephyr: { manifest: ... }` |
| `toolchain` | `defaults` | A pin checked against what's installed (see [Toolchain pins](#toolchain-pins)) |

A build's own setting wins over `defaults`. The guides:
[pinning Zephyr and the SDK](zephyr.md#pinning-zephyr-and-the-sdk),
[where simulations run](simulation.md#where-simulations-run) and [macOS](macos.md).

### Runtimes

| Value | Meaning |
| --- | --- |
| `host` | The default: run on the machine itself |
| `{ image: <ref>@sha256:..., engine: docker }` | Run in a container of this image, pinned by digest, such as `ghcr.io/embeddedcontainers/zephyr:posix-1.0.1SDK@sha256:...`. `engine` is `docker` or `podman`, by default whichever is first on `PATH`. Another name is an error when the plan loads, and `hil check` lists the engines it knows |

Rules for containers:

- Builds run with the project, the build directory and the west workspace mounted at their host
  paths.
- A Zephyr build adds the workspace's Python packages (`scripts/requirements-base.txt`) to the
  image. HIL Lab derives an image `hillab-runtime:<hash>` from it, once per image and
  requirements, and records both.
- A `native_sim` or `bsim` test runs in its builds' runtime. If the two differ, that's
  `runtime_mismatch`. A container is a Linux runtime, so it meets their Linux-only rule.
- A `native_sim` test gets one container per attempt. The nodes run in it, and it's removed at
  teardown. With an `ip` medium, the container is the network, and HIL Lab adds `iproute2`,
  `ping` and `nc` to the image.
- A `bsim` test runs there too. HIL Lab builds BabbleSim in the image from the workspace's
  `tools/bsim/components`, once per image and sources. It goes into the environment when HIL Lab
  built that environment, and into `<home>/work/bsim` otherwise. HIL Lab gives it to `*_bsim`
  builds and to the simulation. BabbleSim builds only on x86-64, so on Apple silicon a `bsim`
  test needs an amd64 image, which Docker Desktop emulates.
- In a container, only `hillab` and `pytest` tests on `native_sim` or `bsim`, and `oeqa` tests,
  run. A run refuses the others, such as Twister and `command` tests.
- On arm64 (Apple silicon), build `native_sim/native/64`. The default `native_sim` is a 32-bit
  x86 build.

#### The SDK in a container

In a container, the Zephyr sources come from the build's environment and the SDK comes from the
image, so the two must agree. The image's SDK and the one Zephyr's `SDK_VERSION` asks for must
have the same major version, and must match a `zephyr-sdk@` pin if there is one.

HIL Lab reads the image's SDK version from its config, without starting it. It looks for, in
order:

1. the label `org.zephyrproject.sdk.version` (embeddedcontainers images);
2. `ZSDK_VERSION` in its environment (Zephyr's own CI images);
3. the version in `ZEPHYR_SDK_INSTALL_DIR` (`/opt/toolchains/zephyr-sdk-1.0.1`).

It reads these from the local image or, before the image is pulled, from the registry. An image
of your own can declare its SDK with one line:

```dockerfile
LABEL org.zephyrproject.sdk.version="1.0.1"
```

With a declaration, a mismatch is refused before the environment is built, if the SDK that
Zephyr asks for is already known (in `<home>/envs/git`, or a repro's lock). In every case, it is
refused before the app is built. For an image that declares nothing, HIL Lab looks inside, where
`ZEPHYR_SDK_INSTALL_DIR`, CMake's package registry or `/opt/toolchains` point.

### Where jobs run {#where-jobs-run}

Each tool says what it needs from the place it runs: an OS, an architecture, some access
(`NET_ADMIN`, `/dev/net/tun`, a probe, a serial port), or a program on `PATH`.

| Tool | Needs |
| --- | --- |
| `native_sim` | Linux, and x86 unless the target is `native_sim/native/64` (the default build is 32-bit) |
| `bsim` | Linux and x86-64 (BabbleSim) |
| The `ip` medium | Network namespaces. In a container, the attempt gets them. On the host, it needs Linux with `nsenter`, `ip` and `tc` |
| A Zephyr build on the host | `west` |

A build or simulated test runs on the host or in a container runtime. A container runtime is
Linux, with the image's architecture once the image is here, and an unknown architecture until
it's pulled. `hil check` prints under each job where it runs, or why it can't, with these
warnings:

| Warning | Meaning |
| --- | --- |
| `linux_only` | The place isn't Linux |
| `placement` | Another requirement isn't met, such as BabbleSim in an arm64 image |
| `emulated` | An amd64 image on an arm64 engine. It runs, but slower, and its timing is less steady |

A run refuses a simulated test that can't run where it would, for the same reasons, before
building anything.

A lab test runs on its station's host. HIL Lab checks what the station's drivers need (a probe,
serial access, `nrfutil`, `uhubctl`, ...) against that host:

- A station served by an agent is checked against the profile the agent sent when it registered:
  OS, architecture, device access such as membership of `dialout`, and which tools it has, with
  versions. An agent that hasn't sent a profile, because it runs an older version, doesn't count
  against the job.
- A station this machine serves is checked against this machine.

`hil check` prints the stations a job can run on and their host. It warns (`placement`), with
what's missing, only when every candidate station belongs to an agent and none of their hosts
can run the job. It doesn't warn about stations this machine serves, because `hil check`
often runs somewhere else, such as in CI or on a laptop, whose tools say nothing about the bench.

### Toolchain pins

`toolchain` is checked against what's installed:

| Pin | Rule |
| --- | --- |
| `zephyr-sdk@X.Y.Z` | Must match the SDK's `sdk_version`, or the run fails |
| `esp-idf@v6.1` (a release), `esp-idf@v6.1.1` (a patch) | Must match the ESP-IDF in `$IDF_PATH` (default `~/esp/esp-idf`) |
| `image@sha256:...` | Recorded. Container builds don't use it: give the image in `runtime` |

### Environments {#environments}

`zephyr` and `esp-idf` name the framework a build uses. Set them in `defaults` or on a build.
Yocto builds have no environments: kas fetches the layers each build names. A build system from
a package may have environments of its own, usually named in the build's `with:`.

| Value | Meaning |
| --- | --- |
| `zephyr: v4.5.0` | A ref of Zephyr's repository: a tag, a branch (resolved each run) or a commit. Short for `{ version: v4.5.0 }` |
| `zephyr: { version: v4.5.0, projects: [hal_nordic, cmsis_6] }` | The same, and these projects must be in the workspace |
| `zephyr: { manifest: west.yml }` | The project's own west manifest. `defaults.manifest: west.yml` is short for this |
| `esp-idf: v6.1` | An ESP-IDF release (`v6.1`) or patch (`v6.1.1`) |

Each run resolves what its Zephyr and ESP-IDF builds use to a lock:

- For Zephyr: every project of the west workspace at its commit, Zephyr's version, the SDK it
  asks for (its `SDK_VERSION`), and its Python requirements.
- For ESP-IDF: its version and commit, `tools.json`, and its Python requirements.

The lock's hash is the environment's key. The run's provenance records each environment: its
key, its lock, where it was found, and what the plan named. Each build record carries its key as
`environment.env`.

| Command | What it does |
| --- | --- |
| `hil env show` | Resolves a project's environments without running it |
| `hil env list` | Lists the environments on this machine, then others seen in runs |
| `hil env diff` | Compares two environments, by key or by run id |
| `hil env adopt <path>` | Lets runs use a west workspace or an ESP-IDF checkout you already have |
| `hil env forget` | Stops using an adopted environment. Its files stay |
| `hil env prune` | Deletes unused environments (see [Cleaning up](#cleaning-up)) |

`hil repro` also reports how the rerun's environment differs from the original's.

#### Which environment a build gets

- If the plan names nothing, the build uses the environment HIL Lab finds: the workspace `west`
  finds, or `$ZEPHYR_BASE`'s, and `$IDF_PATH`. When it finds none, the build uses the one last
  adopted on this machine with `hil env adopt`. It's recorded the same way as a named one.
- If the plan names one, the build gets the first match among the environments adopted on this
  machine and those HIL Lab built. When none matches, HIL Lab builds one, unless the machine's
  [`environments.build`](config-format.md#environments) is `off`. While it does, the run shows `env  building ...`.
- If nothing matches and building is off or fails, the run fails, saying what the plan wanted
  and what is there.
- `hil repro` rebuilds each build against the environment the original used, by key. If
  that environment is gone, it rebuilds it from the recorded lock.

When HIL Lab builds an environment, it does so once, under a lock, in `<home>/envs/<kind>/<id>`:

- For Zephyr, it's a west workspace of Zephyr's manifest at that commit (narrowed to
  `projects:`, plus BabbleSim when a target is `*_bsim`), or of the plan's manifest. Where it
  can, it clones from the most recently used workspace on the machine. It gets its own Python
  environment, with its requirements and its own west, which its builds use. BabbleSim is built
  on x86-64 Linux. West runs in that workspace with `ZEPHYR_BASE` set to its Zephyr. If it has
  BabbleSim (`tools/bsim`), `BSIM_OUT_PATH` and `BSIM_COMPONENTS_PATH` point at its own, and a
  `bsim` test runs its builds' BabbleSim.
- For ESP-IDF, it's the release's tag, with `install.sh` run for the chips being built. Tools are
  shared in `<home>/toolchains/espressif`. ESP-IDF builds get `IDF_PATH`.

A host build of a named Zephyr gets the SDK that Zephyr asks for (its `SDK_VERSION`). HIL Lab
uses that exact version if it's installed, otherwise the newest installed SDK with the same major
version. It looks in `<home>/toolchains` first, then where the SDK installs itself
(`~/zephyr-sdk-*`, `/opt`, CMake's registry). If there's none, HIL Lab installs it into
`<home>/toolchains` with the toolchains the targets need, and adds missing toolchains to SDKs it
installed. A `toolchain: zephyr-sdk@X` pin must then match the SDK picked. A container build uses
its image's SDK.

#### Several Zephyr versions on one machine

Adopt one workspace per version. HIL Lab never changes an adopted workspace. It reads the
workspace's key again each time it's used, so a workspace you update by hand becomes a
different environment.

West checks out commits, not tags, so HIL Lab asks the remote for a tag's commit once and keeps
it in `<home>/envs/tags.json`. A branch is asked about on every run.

#### Cleaning up

HIL Lab deletes environments it built, and SDKs it installed, that haven't been used for
`environments.keep_days` (90). It does this at most once a day, and keeps any that a release run
(event `tag`) still in the results used. When free space drops below `environments.min_free_gb`
(20 GB), the least recently used go first, but never one used in the last day. If that doesn't
free enough space, nothing is built.

`hil env prune [--dry-run] [--days N]` does the same by hand. Adopted environments, and the
ones HIL Lab finds on the machine without being told, are never touched.

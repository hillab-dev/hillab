# Level 1: Try it, no hardware

This is the first of five [levels](levels.md). You start with a laptop and a git repository.
You finish with a passing `hillab run --only emulated` and a report to open, all without a
board. The test runs in an emulator on the same machine, and no daemon is involved.

```text
your laptop
  ├─ hillab run          the plan and the scheduler, in one process
  ├─ build               west, idf.py or kas
  └─ test, emulated      QEMU on this machine
```

## How long it takes {#how-long-it-takes}

Installing the toolchain is most of it. One timed run of the Zephyr route on Linux, in a fresh
Ubuntu 24.04 container with 4 CPUs and 8 GB, with Zephyr 4.5.0 and SDK 1.0.1, reached a second
green run in about 13 minutes:

| Step | Time |
| --- | --- |
| apt packages for Zephyr | 56 s |
| `uv tool install hillab` | 4 s |
| `west` and the workspace (`west init`, `west update`) | 8 min 37 s |
| Zephyr Python requirements | 1 min 26 s |
| `west sdk install -t arm-zephyr-eabi` | 39 s |
| `hillab init` and `hillab check` | 2 s |
| First `hillab run --only emulated` (build, then QEMU) | 27 s |
| Second run | 19 s |

`west update` is the long step and depends on your network. This is one run, so treat it as an
order of magnitude.

The ESP-IDF route is build-only. In the same kind of container, with ESP-IDF v6.1.1 and the
[hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf) project, it took about
11 and a half minutes from nothing to a second passing `hillab run --builds-only`:

| Step | Time |
| --- | --- |
| apt packages for ESP-IDF | 28 s |
| `uv tool install hillab` | 4 s |
| `git clone --recursive` of ESP-IDF | 6 min 16 s |
| `./install.sh esp32c3` | 1 min 43 s |
| `hillab init --chip esp32c3` and `hillab check` | 2 s |
| First `hillab run --builds-only` (the app and the test app) | 1 min 28 s |
| Second run | 1 min 28 s |

The second ESP-IDF run takes as long as the first. macOS and Windows haven't been timed.

The Yocto route is slow the first time, because it builds an image. One timed run on Linux used
an `ubuntu:24.04` container with 4 CPUs that started the build in Docker through the host's
socket, with the build container capped at 8 CPUs and 20 GB, on a shared 16-thread server:

| Step | Time |
| --- | --- |
| apt packages | 19 s |
| `uv tool install hillab`, clone, `hillab check` | 7 s |
| First `hillab run --only emulated`: the build of `core-image-minimal` | 2 h 21 min |
| The `ptest` test in QEMU | about 9 min |
| Second run, with the build reused | 10 min |

The whole first run took 2 h 31 min and left about 60 GB in the HIL Lab home after the second
run. The build is most of the time and disk; a faster machine will be quicker, and so will a
machine that already holds the downloads and sstate. The second run was still 10 minutes: it
repeats the QEMU tests, not the build. This is one run, so treat the figures as an order of
magnitude.

## What you need

- **A laptop** running Linux, macOS or Windows 11. What each can do is in
  [platform support](platform-support.md#level-1).
- **Your project in a git repository.**
- **uv**, which fetches a suitable Python itself ([install uv](https://docs.astral.sh/uv/getting-started/installation/)),
  or pipx with Python 3.11 or newer.
- **A toolchain for your target.** Pick your target in the steps below.

Which targets can run without a board:

| Target | Without hardware | Needs |
| --- | --- | --- |
| Zephyr | A run in QEMU (`qemu_cortex_m3`) | A Zephyr workspace and SDK; QEMU |
| ESP-IDF | None. There is no emulated run. You can build only, with `hillab run --builds-only`, and test on a board at [Level 2](level-2-first-board.md) | ESP-IDF v6.1, on Linux or macOS |
| Yocto | A run in QEMU | Linux with Docker or Podman |

Not yet verified: Level 1 on macOS with Zephyr has one manual run on an Apple-silicon Mac that
passed, which no CI job repeats, and no QEMU run on a Mac is in CI. The ESP-IDF build-only run
has one passing run on Linux, and nothing else is confirmed for it. The Yocto build and `ptest`
passed once on Linux, as timed above; no other system has a Yocto run. Check them on yours.

## Steps

### 1. Install HIL Lab

=== "Linux"

    ```sh
    uv tool install hillab
    ```

=== "macOS"

    ```sh
    uv tool install hillab
    ```

=== "Windows"

    `hillab run` refuses to run on native Windows. It prints:

    ```text
    hillab run (a local run) runs on Linux or macOS; on Windows, use WSL or a container. Here, HIL Lab runs the agent (hillab agent, without --builds, --runs or --sandbox) and the client commands with --url.
    ```

    So Level 1 on Windows means WSL2. Open a WSL2 Ubuntu shell and follow the Linux tabs
    inside it.

    ```sh
    uv tool install hillab
    ```

    !!! warning "Windows: not yet verified"

        WSL2 isn't a path anyone has run end to end. These steps are unverified on Windows:

        - Installing WSL2 (`wsl --install -d Ubuntu`) and then following the Linux tabs inside it.
        - Reaching a green `hillab run --only emulated` inside WSL2.
        - Opening the report, which sits in WSL2's filesystem, from a Windows browser.
        - Docker Desktop on Windows: `hillab run` refuses before it looks for a container engine.

        What is verified on Windows is the agent and the client commands; see
        [Windows](windows.md).

`uv tool install hillab` puts `hillab` and `hil` in `~/.local/bin`. The base install is enough
here. [Install HIL Lab](install.md) covers extras and pinning a version per project.

### 2. Install the toolchain and an emulator

=== "Zephyr"

    You need a [Zephyr workspace and SDK](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
    and Python 3.12 or newer, which Zephyr requires. If
    `west build -b qemu_cortex_m3 samples/hello_world` works, you're set. HIL Lab finds `west`
    on your `PATH`, so keep your Zephyr virtual environment activated, or see
    [Install HIL Lab](install.md) for the alternatives.

    === "Linux"

        The Zephyr SDK ships QEMU for Linux. Install the Arm toolchain with
        `west sdk install -t arm-zephyr-eabi`.

    === "macOS"

        The SDK has no macOS QEMU, so install it with Homebrew. HIL Lab finds `qemu-system-*`
        on `PATH`.

        ```sh
        brew install qemu
        west sdk install -t arm-zephyr-eabi
        ```

    === "Windows"

        Do this inside WSL2, as on Linux. See the warning above.

    If you have no app, copy `zephyr/samples/hello_world` into a new git repository.

=== "ESP-IDF"

    Install **ESP-IDF v6.1** by following
    [Espressif's guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/),
    for example into `~/esp/esp-idf` with `./install.sh esp32c3`. HIL Lab finds it through
    `$IDF_PATH` or at `~/esp/esp-idf`, and sets up its environment itself, so you don't need to
    source `export.sh`. This works on Linux and macOS, not on native Windows.

    If you have no project, clone
    [hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf).

=== "Yocto"

    You need a **Linux machine with Docker or Podman**. HIL Lab runs kas in its container
    image, so you don't install kas or Yocto's host tools. Leave plenty of disk space: a Yocto
    build uses tens of gigabytes. On macOS, and on Windows with Docker Desktop, the run fails
    its host-OS requirement: there is no green Yocto run on either.

### 3. Scaffold the project

=== "Zephyr"

    ```sh
    cd your-zephyr-app
    export ZEPHYR_BASE=~/zephyrproject/zephyr   # only if the app lives outside your west workspace
    hillab init
    ```

    `init` writes `hillab.yaml`, a first test in `tests/hil/smoke.py` and an inventory in
    `lab/stations.yaml`. It scaffolds for an nRF52840 DK unless you pass `--board`, but you
    don't need that board: the emulated test runs on `qemu_cortex_m3` whatever the board is.
    Ignore `lab/stations.yaml` for now. [Level 2](level-2-first-board.md) fills it in.

=== "ESP-IDF"

    ```sh
    cd your-esp-idf-project
    hillab init --chip esp32c3
    ```

    `init` recognizes an ESP-IDF project by its `CMakeLists.txt` including `project.cmake`, and
    pins the ESP-IDF release it finds. Without `--chip`, it reads `CONFIG_IDF_TARGET` from
    `sdkconfig.defaults`. If the project has a Unity test app in `test/`, `init` adds a build
    and a test for it too.

=== "Yocto"

    `hillab init` doesn't scaffold Yocto projects. Start from the example instead: it builds
    `core-image-minimal` for QEMU's arm64 machine and runs the ptests of zlib, lzo and bzip2 and
    Yocto's `oeqa` runtime tests.

    ```sh
    git clone https://github.com/hillab-dev/hillab
    cp -r hillab/examples/yocto-qemu my-image && cd my-image
    ```

    Leave `my-image` as a plain directory, not a git repository. In a timed run, the `oeqa` test ended
    `broken` with a kas error ("All concatenated config files must belong to the same repository
    or all must be outside of versioning control") when the project directory held a `.git`, and
    passed once the `.git` was removed. `ptest` and the build were fine either way. Not yet
    verified: why the lab's nightly `oeqa` run passes, and a fix.

    The plan, `hillab.yaml`, names the kas files in `kas/`. The example also builds for the
    FRDM-IMX93, which needs NXP's EULA accepted on the build machine; until you add that board,
    run only the QEMU tests, as below.

## The plan it wrote

=== "Zephyr"

    `hillab init` writes this `hillab.yaml` (the name and `toolchain` follow your directory
    and the SDK it finds):

    ```yaml
    schema_version: "1"
    name: your-zephyr-app

    defaults:
      toolchain: "zephyr-sdk@1.0.1"
      timeout: 10m

    builds:
      - id: app
        source: .
        targets: [nrf52840dk/nrf52840, qemu_cortex_m3]

    tests:
      - id: smoke
        build: app
        runner: hillab
        entry: tests/hil/smoke.py:test
        variants:
          emu: { provider: qemu, target: qemu_cortex_m3 }
          hw:
            provider: lab
            requires: { board: nrf52840dk }

    gates:
      - id: must-pass
        tests: [smoke]
        rule: passed

    events:
      push:
        branches: [main]
      manual: {}
    ```

    The test has two variants. `emu` runs in QEMU and is the one you run now. `hw` asks the lab
    for an nRF52840 DK, which you don't have yet, so you select only the emulated variant with
    `--only emulated`. [How HIL Lab works](concepts.md) explains why the plan never names a
    specific board.

=== "ESP-IDF"

    `init` writes a plan with an `esp-idf` build for your chip and a hardware variant
    (`hw: { provider: lab }`) of the smoke test. It has no emulated variant. See the
    [ESP-IDF page](esp-idf.md) for the plan.

=== "Yocto"

    The example's `hillab.yaml` has a QEMU variant for the ptests and the `oeqa` tests. See
    [Yocto and embedded Linux](linux-boards.md).

Validate it:

```sh
hillab check            # validates the plan and prints the job graph for each event
```

With no board, `hillab check` still prints the hardware job and says why it can't run, for
example `can't run on any station: ... runner nrfutil needs nrfutil on PATH`. That's expected
at this level. It ends with `plan ok` when the plan itself is sound. Skip `hillab lab check`;
it needs a board.

## Verify

=== "Zephyr"

    ```sh
    hillab run --only emulated
    ```

    `--only emulated` runs the build and the QEMU test and leaves out the board's job. The
    gate `must-pass` then sees only the jobs you selected. You see `PASS` for the build and for
    `smoke:emu`, then `gate must-pass: passed`.

=== "ESP-IDF"

    ```sh
    hillab run --builds-only
    ```

    This builds for your chip and runs no test. A green test run needs a board: go to
    [Level 2](level-2-first-board.md).

=== "Yocto"

    ```sh
    hillab run --only emulated       # build the QEMU image and boot it for ptest and oeqa
    ```

    The first build took 2 h 21 min and about 60 GB of disk in the run described in
    [How long it takes](#how-long-it-takes). Later builds reuse the downloads and sstate.

`hillab run` exits with:

| Code | Meaning |
| --- | --- |
| `0` | Passed |
| `1` | Failed: at least one test failed because of the code or the test |
| `2` | Usage or plan error; the run never started |
| `3` | Incomplete: the only failures were the lab's, so the run proves nothing either way |

`hillab submit` adds a code 4; see [the exit codes](ci-submit.md#exit-codes).

Then generate the report. `hillab report` prints where it wrote it, so you can open it with
your own tools, or use the command for your system:

=== "Linux"

    ```sh
    hillab report && xdg-open ~/.local/share/hillab/report/index.html
    ```

=== "macOS"

    On a Mac, HIL Lab keeps its data in the same XDG location.

    ```sh
    hillab report && open ~/.local/share/hillab/report/index.html
    ```

=== "Windows"

    Inside WSL2, run `hillab report` and open the file it prints from your Windows browser.
    Reaching that path from Windows is covered by the warning above.

The report shows each test, its console log, its measurements and where it ran.

## Pitfalls

- **`no plan at hillab.yaml; run 'hillab init' to create one`**: you're not in the project's
  directory, or you haven't run `hillab init`.
- **A Windows refusal** means you ran `hillab run` natively. Use WSL2, as
  [step 1](#1-install-hil-lab) says.
- **The run fails its `hw` variant, or a gate wants a board**: you left out `--only emulated`.
  Without it, `hillab run` also wants the board.
- **The emulated test can't start on a Mac**: install QEMU with `brew install qemu`. HIL Lab
  looks for `qemu-system-*` on `PATH`; `HILLAB_QEMU_BIN` overrides which binary it uses.
- **`west` isn't found**: keep your Zephyr virtual environment activated so HIL Lab finds it.
  Set `ZEPHYR_BASE` if the app lives outside the west workspace.
- **ESP-IDF isn't found**: set `IDF_PATH`, or install it at `~/esp/esp-idf`. HIL Lab looks for
  ESP-IDF on Linux and macOS only.

## Next: add a board

You have a green run with no hardware. [Level 2: Add your first board](level-2-first-board.md)
plugs one board into this laptop and runs the `hw` variant. After that,
[Level 3](level-3-desk-bench.md) moves the boards to a bench host that stays on. The whole map
is on [Your path](levels.md).

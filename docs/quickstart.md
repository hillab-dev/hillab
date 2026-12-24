# Try it, no hardware

This guide needs only a laptop and a git repository.
You end with a passing `hil run` (`hil` is an alias for `hillab`) and a report to
open, all without a board. The test runs in an emulator on the same machine, and no daemon is
involved.

```text
your laptop
  ├─ hil run             the plan and the scheduler, in one process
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
| `hil init` and `hil check` | 2 s |
| First `hil run --only emulated` (build, then QEMU) | 27 s |
| Second run | 19 s |

That run scaffolded with a plain `hil init`, whose plan also has a board in it. With
`--only emulated`, it builds and runs the same two jobs as the steps below.

`west update` is the long step and depends on your network. This is one run, so treat it as an
order of magnitude.

For ESP-IDF, only a build has been timed, not the emulated run. In the same kind of container, with ESP-IDF v6.1.1 and the
[hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf) project, it took about
11 and a half minutes from nothing to a second passing `hil run --builds-only`:

| Step | Time |
| --- | --- |
| apt packages for ESP-IDF | 28 s |
| `uv tool install hillab` | 4 s |
| `git clone --recursive` of ESP-IDF | 6 min 16 s |
| `./install.sh esp32c3` | 1 min 43 s |
| `hil init --chip esp32c3` and `hil check` | 2 s |
| First `hil run --builds-only` (the app and the test app) | 1 min 28 s |
| Second run | 1 min 28 s |

The second ESP-IDF run takes as long as the first. macOS and Windows haven't been timed.

The Yocto route is slow the first time, because it builds an image. One timed run on Linux used
an `ubuntu:24.04` container with 4 CPUs that started the build in Docker through the host's
socket, with the build container capped at 8 CPUs and 20 GB, on a shared 16-thread server:

| Step | Time |
| --- | --- |
| apt packages | 19 s |
| `uv tool install hillab`, clone, `hil check` | 7 s |
| First `hil run --only emulated`: the build of `core-image-minimal` | 2 h 21 min |
| The `ptest` test in QEMU | about 9 min |
| Second run, with the build reused | 10 min |

The whole first run took 2 h 31 min and left about 60 GB in the HIL Lab home after the second
run. The build is most of the time and disk; a faster machine will be quicker, and so will a
machine that already holds the downloads and sstate. The second run was still 10 minutes: it
repeats the QEMU tests, not the build. This is one run, so treat the figures as an order of
magnitude.

## What you need

- **A laptop** running Linux, macOS or Windows 11. What each can do is in
  [platform support](platform-support.md#try-it-no-hardware).
- **Your project in a git repository.**
- **uv**, which fetches a suitable Python itself (`brew install uv` on macOS, `winget install astral-sh.uv` on Windows, or
  [install uv](https://docs.astral.sh/uv/getting-started/installation/) on Linux),
  or pipx with Python 3.11 or newer.
- **A toolchain for your target.** Pick your target in the steps below.

Which targets can run without a board:

| Target | Without hardware | Needs |
| --- | --- | --- |
| Zephyr | A run in QEMU (`qemu_cortex_m3`) | A Zephyr workspace and SDK; QEMU |
| ESP-IDF | A run in QEMU, for the ESP32, ESP32-C3 and ESP32-S3. Other chips build only | ESP-IDF v6.1 and Espressif's QEMU |
| Yocto | A run in QEMU | Linux with Docker or Podman |

Not yet verified: this guide on macOS with Zephyr has one manual run on an Apple-silicon Mac that
passed, which no CI job repeats, and no QEMU run on a Mac is in CI. The ESP-IDF run in QEMU
has passed on Linux (x86-64), and has not been tried on a Mac. The Yocto build and `ptest`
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

    ```powershell
    uv tool install --python 3.12 hillab
    ```

    This guide works on Windows itself, with Zephyr and with ESP-IDF. See
    [HIL Lab on Windows](windows.md#what-has-been-tested) for what has run. WSL2 with an Ubuntu
    distribution, following the Linux tabs, is the other way.

    !!! warning "Windows: not yet verified"

        - ESP32-S3 apps in Espressif's QEMU on Windows. The ESP32 and ESP32-C3 have run.
        - `eim` installing Python or Git itself: the PC it ran on had both.
        - The steps on this page inside WSL2, and opening its report from a Windows browser.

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

        Install the tools and QEMU with winget, open a new terminal, and install the Arm
        toolchain:

        ```powershell
        winget install Kitware.CMake Ninja-build.Ninja oss-winget.gperf oss-winget.dtc 7zip.7zip
        winget install SoftwareFreedomConservancy.QEMU
        west sdk install -t arm-zephyr-eabi
        ```

        Then point Zephyr at that QEMU. The one in Zephyr SDK 1.0.1 doesn't start on Windows,
        because [a DLL is missing](https://github.com/zephyrproject-rtos/sdk-ng/issues/1161):

        ```powershell
        $env:QEMU_BIN_PATH = "C:\Program Files\qemu"
        ```

        This lasts until you close the terminal. To keep it for new ones, also run
        `setx QEMU_BIN_PATH "C:\Program Files\qemu"`.

    If you have no app, copy `zephyr/samples/hello_world` into a new git repository.

=== "ESP-IDF"

    You need **ESP-IDF v6.1** and **Espressif's QEMU**. The QEMU from Homebrew, winget or your
    distribution doesn't have Espressif's chips. HIL Lab finds both and sets up ESP-IDF's
    environment itself, so you don't need to activate it first.

    === "Linux"

        Install ESP-IDF by following
        [Espressif's guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/),
        for example into `~/esp/esp-idf` with `./install.sh esp32c3`. HIL Lab finds it through
        `$IDF_PATH` or at `~/esp/esp-idf`. Then add QEMU, which `install.sh` leaves out:

        ```sh
        . ~/esp/esp-idf/export.sh
        python $IDF_PATH/tools/idf_tools.py install qemu-riscv32    # ESP32-C3
        python $IDF_PATH/tools/idf_tools.py install qemu-xtensa     # ESP32 and ESP32-S3
        ```

        QEMU needs a few system libraries, which
        [Espressif's QEMU page](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/tools/qemu.html)
        lists.

    === "macOS"

        The same steps as on Linux. Espressif's QEMU page lists the libraries to install with
        Homebrew.

    === "Windows"

        Install both with Espressif's installer, `eim`:

        ```powershell
        winget install Espressif.EIM-CLI
        ```

        Open a new terminal, without administrator rights, and run:

        ```powershell
        eim install -i v6.1.1 -t esp32,esp32c3 -a true --idf-tools qemu-riscv32,qemu-xtensa
        ```

        `-t` lists your chips, and `-a true` installs Python or Git if they're missing. HIL Lab
        uses the ESP-IDF that's selected in `eim`, or the one in `IDF_PATH`.

        If winget stops at Git because you have another build of it, add `--skip-dependencies`
        to the first command.

    If you have no project, clone
    [hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf). It comes with a plan
    for a board, so add `--force` to `hil init` in the next step to replace it.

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
    hil init --emulated
    ```

    In PowerShell, the second line is `$env:ZEPHYR_BASE = "$HOME\zephyrproject\zephyr"`.

    `init` writes `hillab.yaml` and a first test in `tests/hil/smoke.py`. With `--emulated`, the
    test runs in QEMU only, on `qemu_cortex_m3`. [Add your first board](first-board.md) runs the
    same test on hardware. If your HIL Lab doesn't have `--emulated` yet, use `hil init`, and add
    `--only emulated` to `hil run` below.

=== "ESP-IDF"

    ```sh
    cd your-esp-idf-project
    hil init --emulated --chip esp32c3
    ```

    `init` recognizes an ESP-IDF project by its `CMakeLists.txt` including `project.cmake`, and
    pins the ESP-IDF release it finds. Without `--chip`, it reads `CONFIG_IDF_TARGET` from
    `sdkconfig.defaults`. If the project has a Unity test app in `test/`, `init` adds a build
    and a test for it too. With `--emulated`, the tests run in QEMU only.
    If your HIL Lab refuses `--emulated` here, it's older than 0.19.0: leave it out, and use
    `hil run --builds-only` below.

=== "Yocto"

    `hil init` doesn't scaffold Yocto projects. Start from the example instead: it builds
    `core-image-minimal` for QEMU's arm64 machine and runs the ptests of zlib, lzo and bzip2 and
    Yocto's `oeqa` runtime tests.

    ```sh
    git clone https://github.com/hillab-dev/hillab
    cp -r hillab/examples/yocto-qemu my-image && cd my-image
    ```

    With a HIL Lab older than 0.19.0, leave `my-image` as a plain directory, not a git repository: the `oeqa`
    test ends `broken` with a kas error ("All concatenated config files must belong to the same
    repository or all must be outside of versioning control") when the project holds a `.git`.
    Since 0.19.0 it can be one: this example ran as a git repository, and the build, `ptest` and `oeqa` all passed, leaving the working tree clean.

    The plan, `hillab.yaml`, names the kas files in `kas/`. The example also builds for the
    FRDM-IMX93, which needs NXP's EULA accepted on the build machine; until you add that board,
    run only the QEMU tests, as below.

## The plan it wrote

=== "Zephyr"

    `hil init --emulated` writes this `hillab.yaml` (the name and `toolchain` follow your directory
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
        targets: [qemu_cortex_m3]       # add your board's target when you have one

    tests:
      - id: smoke
        build: app
        runner: hillab
        entry: tests/hil/smoke.py:test
        variants:
          emu: { provider: qemu, target: qemu_cortex_m3 }
          # hw: { provider: lab, requires: { board: nrf52840dk } }    # the same test on a board

    gates:
      - id: must-pass
        tests: [smoke]
        rule: passed

    events:
      push:
        branches: [main]
      manual: {}
    ```

    The test has one variant, `emu`, which runs in QEMU. The commented `hw` variant would ask the
    lab for an nRF52840 DK. [How HIL Lab works](concepts.md) explains why the plan asks for a kind
    of board and never names a specific one.

=== "ESP-IDF"

    `init` writes a plan with an `esp-idf` build for your chip and a smoke test with one variant,
    `emu: { provider: qemu }`. A commented `hw` variant shows how to run the same test on a board
    later. See the [ESP-IDF page](esp-idf.md) for the plan.

=== "Yocto"

    The example's `hillab.yaml` has a QEMU variant for the ptests and the `oeqa` tests. See
    [Yocto and embedded Linux](linux-boards.md).

Validate it:

```sh
hil check               # validates the plan and prints the job graph for each event
```

It ends with `plan ok` when the plan is sound. If the plan has a hardware variant, as one from
a plain `hil init` does, `hil check` also prints that job and may say why it can't run yet. That's
expected without a board. Skip `hil lab check`; it needs a board.

## Verify

=== "Zephyr"

    ```sh
    hil run
    ```

    You see `PASS` for the build and for `smoke:emu`, then `gate must-pass: passed`.

=== "ESP-IDF"

    ```sh
    hil run
    ```

    You see `PASS` for the build and for `smoke:emu`, then `gate must-pass: passed`.

=== "Yocto"

    ```sh
    hil run --only emulated          # build the QEMU image and boot it for ptest and oeqa
    ```

    The first build took 2 h 21 min and about 60 GB of disk in the run described in
    [How long it takes](#how-long-it-takes). Later builds reuse the downloads and sstate.

`hil run` exits with:

| Code | Meaning |
| --- | --- |
| `0` | Passed |
| `1` | Failed: at least one test failed because of the code or the test |
| `2` | Usage or plan error; the run never started |
| `3` | Incomplete: the only failures were the lab's, so the run proves nothing either way |

`hil submit` adds a code 4; see [the exit codes](ci-submit.md#exit-codes).

Then generate the report. `hil report` prints where it wrote it, so you can open it with
your own tools, or use the command for your system:

=== "Linux"

    ```sh
    hil report && xdg-open ~/.local/share/hillab/report/index.html
    ```

=== "macOS"

    On a Mac, HIL Lab keeps its data in the same XDG location.

    ```sh
    hil report && open ~/.local/share/hillab/report/index.html
    ```

=== "Windows"

    ```powershell
    hil report
    start $env:LOCALAPPDATA\hillab\report\index.html
    ```

The report shows each test, its console log, its measurements and where it ran.

## Pitfalls

- **`no plan at hillab.yaml; run 'hillab init' to create one`**: you're not in the project's
  directory, or you haven't run `hil init`.
- **`... runs on Linux or macOS`, on Windows**: the coordinator, workers and sandboxes don't run
  there. `hil run` does.
- **The run wants a board**: the plan has a hardware variant, as one from a plain `hil init`
  does. `hil run --only emulated` leaves it out.
- **The emulated test can't start on a Mac**: install QEMU with `brew install qemu`. HIL Lab
  looks for `qemu-system-*` on `PATH`; `HILLAB_QEMU_BIN` overrides which binary it uses.
- **`qemu-system-arm.exe exited at once, with status 0xC0000135`, on Windows**: that's the Zephyr
  SDK's QEMU, which lacks a DLL. Install QEMU with winget and set `QEMU_BIN_PATH`, as in
  [step 2](#2-install-the-toolchain-and-an-emulator), then run again.
- **`no QEMU with the esp32c3 here`**: an ESP-IDF test needs Espressif's QEMU, from
  [step 2](#2-install-the-toolchain-and-an-emulator).
- **`west` isn't found**: keep your Zephyr virtual environment activated so HIL Lab finds it.
  Set `ZEPHYR_BASE` if the app lives outside the west workspace.
- **ESP-IDF isn't found**: set `IDF_PATH`, install it at `~/esp/esp-idf`, or install it with
  Espressif's `eim`.

## Related guides

You have a green run with no hardware. [Add your first board](first-board.md) plugs one board
into this laptop and runs the `hw` variant. [A bench on your desk](desk-bench.md) is for boards
that stay plugged into a host that stays on. [All guides](guides.md) lists the rest.

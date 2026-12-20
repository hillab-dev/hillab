# Quickstart

This guide takes a project from zero to a test passing on a real board, then sets it up to run
on every push. Pick your platform in the tabs below; the steps after them are the same for all
three.

## Before you start

Hardware tests are best on **Linux**. On macOS, builds and emulated tests work, but boards
plugged into a Mac have had little testing; see [macOS](macos.md). A Windows PC can serve its
boards to a coordinator on Linux or macOS; see [Windows](windows.md). You also need your project
in a git repository, and either
[uv](https://docs.astral.sh/uv/getting-started/installation/), which fetches a suitable Python
itself, or pipx with Python 3.11 or newer.

=== "Zephyr"

    You need:

    - **A working [Zephyr workspace and SDK](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)**,
      and Python 3.12 or newer, which Zephyr requires. If
      `west build -b <your board> samples/hello_world` works, you're set.
    - **Your app.** No app handy? Copy `zephyr/samples/hello_world` into a new git repo.
    - **A board on USB.** An nRF52840 DK works (it also needs
      [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util) with its
      `device` command, and SEGGER J-Link), and so does an ESP32 DevKitC.
    - Optional: `qemu-system-arm` and the SDK's Arm toolchain
      (`west sdk install -t arm-zephyr-eabi`). `hillab init` adds an emulated test on
      `qemu_cortex_m3` whatever your board is. Without these, delete that test's `emu` variant
      from `hillab.yaml`, or it fails the gate.

    Plan on under an hour, most of it spent on the first build.

=== "ESP-IDF"

    You need:

    - **ESP-IDF v6.1**, installed by following
      [Espressif's guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/),
      for example into `~/esp/esp-idf` with `./install.sh esp32c3`. HIL Lab finds it through
      `$IDF_PATH` or at `~/esp/esp-idf`, and sets up its environment itself, so you don't need to
      source `export.sh`.
    - **Your project.** No project handy? Clone
      [hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf).
    - **An ESP32 board on USB**, such as an ESP32-C3 DevKitC.

    Plan on under an hour, most of it spent on the first build.

=== "Yocto"

    You need:

    - **A Linux machine with Docker or Podman.** HIL Lab runs kas in its container image, so you
      don't install kas or Yocto's host tools yourself. Leave plenty of disk space: a Yocto build
      uses tens of gigabytes.
    - **Time for the first build.** It takes hours. Later builds reuse the downloads and sstate
      and take minutes.
    - **No board, to start.** The example's tests boot the image in QEMU. Adding a Linux board,
      such as NXP's FRDM-IMX93, comes after; see [Yocto and embedded Linux](linux-boards.md).

A USB hub that can switch power per port is optional for every platform. It lets HIL Lab
power-cycle a board instead of only resetting it; see
[USB hub power switching](bench-guide.md#usb-hub-power-switching). The [bench guide](bench-guide.md)
covers tool installs, USB permissions and common pitfalls.

## Install HIL Lab

=== "uv"

    ```sh
    uv tool install "hillab[hardware]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[hardware]"
    ```

The `hardware` extra brings esptool, pyOCD and the GPIO and meter libraries a bench host uses.
For Zephyr, keep your Zephyr virtual environment activated so HIL Lab can find `west`, or
install HIL Lab into it instead. [Install HIL Lab](install.md) covers that, other extras, and
pinning a version per project.

## Scaffold your project

=== "Zephyr"

    Plug the board in first, because on Linux `init` looks for it.

    ```sh
    cd your-zephyr-app
    export ZEPHYR_BASE=~/zephyrproject/zephyr   # only if the app lives outside your west workspace
    hillab init --board nrf52840dk/nrf52840     # or esp32c3_devkitc/esp32c3, esp32s3_devkitc/esp32s3/procpu, ...
    ```

=== "ESP-IDF"

    Plug the board in first, because on Linux `init` looks for it.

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
    git init && git add . && git commit -m "Start from the HIL Lab Yocto example"
    ```

    The plan, `hillab.yaml`, names the kas files in `kas/`. The example also builds for the
    FRDM-IMX93, which needs NXP's EULA accepted on the build machine; until you add that board,
    run only the QEMU tests, as below.

For Zephyr and ESP-IDF, `init` writes the plan, `hillab.yaml`, a first hardware test in
`tests/hil/smoke.py`, and your bench's inventory in `lab/stations.yaml`. On Linux it fills the
inventory in from the boards it found on USB: the probe serial, a stable console port and, on a
switchable hub, the hub port. Elsewhere it writes a template with `CHANGE-ME` values to fill
in. The test uses HIL Lab's test kit; you can write the next ones with pytest, as [writing a
hardware test](writing-tests.md) shows.

The plan belongs to the project and never names a specific board or serial port. The inventory
in `lab/` belongs to whoever runs the hardware. [How HIL Lab works](concepts.md) explains why
they're kept apart.

## Check the plan and the lab

```sh
hillab check            # validates the plan and prints the job graph for each event
hillab lab check        # runs driver self-checks, then power-cycles each board and flashes its canary
```

If something is missing, such as a tool, a USB permission or the framework, both commands say
what it is and how to fix it. With no board yet, skip `hillab lab check`.

## Run it

=== "Zephyr"

    ```sh
    hillab run                       # everything: builds, QEMU and hardware
    hillab run --only hardware       # just the boards
    ```

=== "ESP-IDF"

    ```sh
    hillab run                       # build, flash and test on the board
    hillab run --test smoke          # one test
    ```

=== "Yocto"

    ```sh
    hillab run --only emulated       # build the QEMU image and boot it for ptest and oeqa
    ```

Then open the report:

```sh
hillab report && xdg-open ~/.local/share/hillab/report/index.html
```

The first run takes a while because of the builds. The report shows each test, its
console log, its measurements and which board it ran on.

`hillab run` exits with:

| Code | Meaning |
| --- | --- |
| `0` | Passed |
| `1` | Failed: at least one test failed because of the code or the test |
| `3` | Incomplete: the only failures were the lab's, so the run proves nothing either way |
| `2` | Usage or plan error; the run never started |

## Run on every push

Add your repo to `~/.local/share/hillab/config.yaml`:

```yaml
repos:
  - url: git@github.com:you/your-app.git
    poll_interval: 60s
```

Then start the daemon:

```sh
hillab daemon                    # queue, scheduler, repo poller and health checks
hillab status                    # the queue, the stations and recent runs
```

The daemon polls the repo, so the bench needs no inbound access. While it runs, `hillab run`
hands work to it and streams the output, so CI and people never fight over a board. To keep it
running after you log out, use the systemd unit in the
[bench guide](bench-guide.md#run-the-daemon-as-a-service).

## Add a second board and a canary

With two boards of the same kind, a lab failure (an unplugged board, a failed flash, a console
that goes silent) is retried on the other one instead of failing your run. Give each station a
canary: a known-good image, and the banner it prints. HIL Lab flashes it to check a board it
suspects, so it can tell a broken board from broken code. The Zephyr demo shows
[how to set one up](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md),
and [Yocto and embedded Linux](linux-boards.md) covers canaries for Linux boards.

## Next steps

- [Write hardware tests](writing-tests.md) with measurements, limits and fixtures.
- Read the page for your platform: [Zephyr](zephyr.md), [ESP-IDF](esp-idf.md) or
  [Yocto and embedded Linux](linux-boards.md). [Platforms](platforms.md) compares them.
- [Run from your existing CI](ci-submit.md) with `hillab submit`, or post commit statuses and
  a PR comment straight from the daemon ([running a lab](operating.md)).
- Before running pull requests from forks, read [security](security.md).
- Look at a complete example:
  [zephyr-hil-demo](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo),
  [esp-idf-demo](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo) or
  [yocto-qemu](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu).

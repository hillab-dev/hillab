# Quickstart

This guide takes a Zephyr app from zero to a hardware test passing on your own board, then
sets it up to run on every push. Plan on under an hour, most of it spent on the first build.

## Before you start

You need:

- **Linux** for hardware tests. On macOS, builds and QEMU work but hardware is untested; see
  [macOS](macos.md).
- **Python 3.12 or newer.** HIL Lab itself runs on 3.11, but Zephyr needs 3.12, and
  `hillab check` warns you if your Zephyr wants something newer.
- **A working [Zephyr workspace and SDK](https://docs.zephyrproject.org/latest/develop/getting_started/index.html).**
  If `west build -b <your board> samples/hello_world` works, you're set.
- **Your app's git repository.** No app handy? Copy `zephyr/samples/hello_world` into a new
  git repo.
- **A supported board on USB.** An nRF52840 DK works (it also needs
  [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util) with its `device`
  command, and SEGGER J-Link), and so does an ESP32 DevKitC. The [bench guide](bench-guide.md)
  covers tool installs, USB permissions and common pitfalls.

Optional:

- `qemu-system-arm` and the SDK's Arm toolchain (`west sdk install -t arm-zephyr-eabi`).
  `hillab init` adds an emulated test on `qemu_cortex_m3` whatever your board is. If you don't
  install these, delete that test's `emu` variant from `hillab.yaml`, or it fails the gate.
- A USB hub that can switch power per port, so HIL Lab can power-cycle your boards. See
  [USB hub power switching](bench-guide.md#usb-hub-power-switching).

## Install and scaffold

Install HIL Lab into the same Python environment as west, then let it scaffold your repo. Plug
the board in first, because `init` looks for it.

```sh
pip install "hillab[hardware]"

cd your-zephyr-app-repo
export ZEPHYR_BASE=~/zephyrproject/zephyr   # only if the app lives outside your west workspace
hillab init --board nrf52840dk/nrf52840     # or esp32c3_devkitc/esp32c3, esp32s3_devkitc/esp32s3/procpu, ...
```

`init` writes three files and prints what it found on USB:

| File | What it is |
| --- | --- |
| `hillab.yaml` | The plan: what to build, which tests to run, and what hardware they need |
| `tests/hil/smoke.py` | A first hardware test, written with pytest |
| `lab/stations.yaml` | Your bench: the board's probe serial, a stable console port and, on a switchable hub, its hub port |

The plan belongs to the project and never names a specific board or serial port. The inventory
in `lab/` belongs to whoever runs the hardware. [How HIL Lab works](concepts.md) explains why
they're kept apart.

## Check the plan and the lab

```sh
hillab check            # validates the plan and prints the job graph for each event
hillab lab check        # runs driver self-checks, then power-cycles each board and flashes its canary
```

If something is missing, such as a tool, a USB permission or the Zephyr workspace, both
commands say what it is and how to fix it.

## Run it

```sh
hillab run                       # everything: builds, QEMU and hardware
hillab run --only hardware       # just the boards
hillab report && xdg-open ~/.local/share/hillab/report/index.html
```

The first run takes a few minutes because of the builds. The report shows each test, its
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
running after you log out, use the systemd unit in the [bench guide](bench-guide.md#run-the-daemon-as-a-service).

## Add a second board and a canary

With two boards of the same kind, a lab failure (an unplugged board, a failed flash, a console
that goes silent) is retried on the other one instead of failing your run. Give each station a
canary, a known-good image HIL Lab flashes to check a board it suspects, so it can tell a
broken board from broken code. The demo project shows
[how to set one up](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md).

## Next steps

- [Write hardware tests](writing-tests.md) with measurements, limits and fixtures.
- [Run from your existing CI](ci-submit.md) with `hillab submit`, or post commit statuses and
  a PR comment straight from the daemon ([running a lab](operating.md)).
- Before running pull requests from forks, read [security](security.md).
- Look at [examples/zephyr-hil-demo](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo):
  unit tests on `native_sim`, a smoke test on QEMU and on boards, a stability test, a timing
  test with limits, and a ROM-growth gate.
- Using ESP-IDF or Yocto? See [ESP-IDF projects](esp-idf.md) and
  [Yocto images and Linux boards](linux-boards.md).

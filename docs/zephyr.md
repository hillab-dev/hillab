---
description: Build, flash and test Zephyr apps with west and HIL Lab, on real boards, in QEMU, on native_sim and on BabbleSim.
title: Hardware-in-the-loop testing for Zephyr
---

# Zephyr

HIL Lab builds Zephyr apps with `west`, flashes them onto any board Zephyr supports, and tests
them on hardware, in QEMU, as `native_sim` programs on Linux, and on BabbleSim's simulated
radio. This page covers what's specific to Zephyr. Everything else, from the plan to the report,
works the same as for the [other platforms](platforms.md).

Examples:

- [zephyr-hil-demo](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo):
  unit tests on `native_sim`, a smoke test on QEMU and on boards, a timing test with limits and a
  ROM-growth gate.
- [mcx-ticker](https://github.com/hillab-dev/hillab/tree/main/examples/mcx-ticker): an
  FRDM-MCXA153 flashed with pyOCD.
- [ble-link](https://github.com/hillab-dev/hillab/tree/main/examples/ble-link) and
  [ip-ping](https://github.com/hillab-dev/hillab/tree/main/examples/ip-ping): two-node tests on
  BabbleSim and on a simulated IP network.
- [link-quality](https://github.com/hillab-dev/hillab/tree/main/examples/link-quality): 802.15.4
  packet reception between two nRF52840 DKs, per channel and direction, with a check for
  interference so that a noisy room isn't reported as a firmware bug.

## Set up a project

You need a working [Zephyr workspace and SDK](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
and Python 3.12 or newer. Install HIL Lab, keep the Zephyr virtual environment activated so
HIL Lab can find `west` (or install HIL Lab into it; see
[finding west](install.md#zephyr-finding-west)), plug in your board, and scaffold the project:

=== "uv"

    ```sh
    uv tool install "hillab[hardware]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[hardware]"
    ```

Then scaffold your app with `hil init` (`hil` is an alias for `hillab`):

```sh
cd your-zephyr-app
export ZEPHYR_BASE=~/zephyrproject/zephyr   # only if the app lives outside your west workspace
hil init --board nrf52840dk/nrf52840
```

`init` writes the plan, a smoke test, and an inventory, which on Linux it fills in from the
boards it finds on USB. It also adds an emulated test on `qemu_cortex_m3`. The
[quickstart](quickstart.md) walks through the emulated run, and
[Add your first board](first-board.md) adds a board.

## Builds

A build's `system` is `zephyr` by default, and its `targets` are Zephyr board targets:

```yaml
builds:
  - id: app
    source: app
    targets: [nrf52840dk/nrf52840, nrf5340dk/nrf5340/cpuapp, qemu_cortex_m3]
    snippets: [rtt-console]                    # west build -S ...
    extra_args: ["-DEXTRA_CONF_FILE=ci.conf"]  # passed to CMake after --
```

Each target is a build job running `west build`. The artifacts default to
`zephyr/zephyr.{elf,hex,bin}`, and every build records `rom_bytes`, `ram_bytes` and
`build_time`, so a gate can stop ROM growth:

```yaml
gates:
  - id: rom-growth
    measurement: build.rom_bytes
    targets: [nrf52840dk/nrf52840]
    rule: "delta_pct <= 1.0"
```

Zephyr builds are reproducible: HIL Lab maps the workspace, project, source and build paths to
fixed names, so `hil repro` can compare a rebuild byte for byte. See
[reproducible builds](plan-format.md#reproducible-builds).

## Pinning Zephyr and the SDK

With nothing pinned, a build uses the workspace `west` finds (or `$ZEPHYR_BASE`'s) and the SDK
that Zephyr asks for. The run records exactly what it used either way. To pin them:

```yaml
defaults:
  zephyr: v4.5.0                     # a tag, a branch or a commit of Zephyr
  toolchain: "zephyr-sdk@1.0.1"      # the run fails if the installed SDK differs
```

`zephyr:` can also name your own west manifest (`{ manifest: west.yml }`) or require certain
projects (`{ version: v4.5.0, projects: [hal_nordic, cmsis_6] }`). If no workspace on the machine
matches, HIL Lab builds one, and installs the SDK it needs. To use workspaces you already have,
register them with `hil env adopt <path>`; one per Zephyr version works well. See
[environments](plan-format.md#environments).

Builds can also run in a container image pinned by digest, such as one of Zephyr's CI images.
See [runtimes](plan-format.md#runtimes).

## Flashing and consoles

A station's inventory names how its board is flashed. For Zephyr boards the choices are:

| Driver | Use it for |
| --- | --- |
| `west` | Whatever `west flash` supports, with a `runner`: `nrfutil`, `jlink`, `nrfjprog`, `pyocd` or `openocd` |
| `pyocd` | CMSIS-DAP probes such as NXP's MCU-Link and DAPLink, without west on the bench host |
| `probe-rs` | J-Link, CMSIS-DAP and ST-Link probes |
| `esptool` | Zephyr apps on ESP32 boards |

```yaml
devices:
  - role: dut
    target: nrf52840dk/nrf52840
    serial: "001050012345"
    flash: { driver: west, runner: nrfutil }
    console: { driver: serial, port: usb:001050012345 }
```

The console is usually the board's UART over USB. For firmware that logs over RTT instead, the
`rtt` console reads it through the debug probe. The `rtt-console` snippet moves the console to
RTT but leaves the shell on the UART: for a shell over RTT, also set
`CONFIG_SHELL_BACKEND_RTT=y`, `CONFIG_SHELL_BACKEND_SERIAL=n` and `CONFIG_UART_CONSOLE=n`
([`rtt`](inventory-format.md#rtt) lists what it needs). The
[inventory format](inventory-format.md) lists every driver's settings, and the
[bench guide](bench-guide.md) covers installing nrfutil, J-Link, pyOCD and probe-rs.

## Testing without hardware

A Zephyr test can run in three places besides a board, and one test can have all of them as
variants:

| Variant | `provider` | What runs |
| --- | --- | --- |
| Emulated | `qemu` | The board image under QEMU, such as `qemu_cortex_m3`. Needs `qemu-system-*` and the SDK's toolchain |
| Host | `native_sim` | The app as a Linux program. Fast, and can join a simulated IP network |
| Radio | `bsim` | `*_bsim` boards on BabbleSim's simulated 2.4 GHz radio, for BLE |

```yaml
tests:
  - id: smoke
    build: app
    runner: pytest
    entry: tests/hil/test_smoke.py
    variants:
      emu: { provider: qemu, target: qemu_cortex_m3 }
      hw: { provider: lab, requires: { board: nrf52840dk } }
```

`native_sim` and BabbleSim need Linux, and BabbleSim needs x86-64. On a Mac, they run in a
container. [Simulation and multi-node tests](simulation.md) covers topologies, simulated
networks and replaying a run from its seed.

## Twister and ztest

Existing Twister suites run as they are, with `runner: twister`. Each Twister case becomes a
case in the record:

```yaml
tests:
  - id: unit
    runner: twister
    args: ["-T", tests/unit]
    variants:
      host: { provider: native_sim, target: native_sim/native/64 }
```

Twister builds the tests itself, so a `build:` on a Twister test only orders it after that
build. Twister tests run on `native_sim` on the host, not on boards and not in a container. For
hardware tests, use pytest, which gives you HIL Lab's diagnoses, measurements and retries on
another station; see [writing a hardware test](writing-tests.md).

## Zephyr on macOS

Building Zephyr on a Mac works with the Zephyr SDK and a west workspace. QEMU comes from
Homebrew, and `native_sim` and BabbleSim run in a Linux container. See [macOS](macos.md).

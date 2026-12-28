---
description: Compare how HIL Lab builds, flashes and boots Zephyr, ESP-IDF and Yocto-based embedded Linux targets.
title: Supported platforms for hardware-in-the-loop testing
---

# Platforms

HIL Lab supports three target ecosystems: Zephyr, ESP-IDF and Yocto-based embedded Linux. They
share one plan format, one test API, one record format and one report, so a team that ships an
MCU and a Linux gateway can test both in the same lab and read the results in the same place.
The platform pages cover what differs: how each one is built, flashed and booted.

<div class="grid cards" markdown>

-   **[Zephyr](zephyr.md)**

    Apps built with `west` for any Zephyr board. Tested on boards, in QEMU, as `native_sim`
    Linux programs, and on BabbleSim's simulated radio.

-   **[ESP-IDF](esp-idf.md)**

    Projects built with `idf.py` for the ESP32 family. Tested on boards and in Espressif's QEMU
    with pytest, including Unity test apps.

-   **[Yocto and embedded Linux](linux-boards.md)**

    Images built with kas. Tested in QEMU and on Linux boards with Yocto's `ptest` and `oeqa`,
    and with pytest over a shell.

-   **[Simulation and multi-node tests](simulation.md)**

    Zephyr apps on `native_sim` and BabbleSim, several nodes to a test, on simulated IP
    networks and a simulated BLE radio.

</div>

## At a glance

| | Zephyr | ESP-IDF | Yocto |
| --- | --- | --- | --- |
| Build system | `west build` | `idf.py build` | `kas build`, in the kas container |
| Plan `system` | `zephyr` (the default) | `esp-idf` | `yocto` |
| `targets` are | Boards, such as `nrf52840dk/nrf52840` | Chips, such as `esp32c3` | Machines, such as `qemuarm64` |
| Scaffold with `hil init` (`hil` is an alias for `hillab`) | Yes | Yes | No: start from the example |
| Flashing | `west flash` (nrfutil, J-Link, pyOCD, OpenOCD), pyOCD, probe-rs | esptool | `recovery`: boots a recovery Linux and writes the image over the board's USB network link; `fastboot`: writes through U-Boot ([experimental](platform-support.md#drivers)) |
| Emulation and simulation | QEMU, `native_sim`, BabbleSim | QEMU (ESP32, ESP32-C3, ESP32-S3) | QEMU |
| Test runners | pytest, the test kit, Twister | pytest, with Unity test apps | pytest, `ptest`, `oeqa` |
| Size tracking | ROM and RAM per target | Flash and RAM per chip | No (build time only) |
| Pinned framework | `zephyr:` version or west manifest, Zephyr SDK | `esp-idf:` release | The kas lock and each layer's commit |
| Tested boards | [Zephyr boards](platform-support.md#boards) | [ESP32 boards](platform-support.md#boards) | [Linux boards](platform-support.md#boards) |
| Example | [zephyr-hil-demo](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo) | [esp-idf-demo](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo) | [yocto-qemu](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu) |

## What's the same everywhere

- **The plan.** Builds, tests, variants, gates and events are written the same way. Only a
  build's `system`, its `targets` and a few build-system options differ. See
  [plan format](plan-format.md).
- **Tests.** A pytest test gets the same fixtures on every platform: `dut` with its `power`,
  `flash` and `console`, plus `measure`, `monitor`, `subtest` and the rest. A Linux node adds
  a `shell`. See [writing a hardware test](writing-tests.md).
- **Telling your code from the lab.** A failed flash, a board that drops off USB or a boot that
  stalls is `broken` and retried on another station, whichever ecosystem it is. See
  [how HIL Lab works](concepts.md#your-code-or-the-lab).
- **Stations.** One lab can hold boards of every kind. A station's drivers decide how it's
  powered, flashed and read, and a test asks for hardware by label, never by port.
- **Results.** Records, history, flaky-test tracking, the report, the dashboard and the API
  work the same for every platform.

## Mixing platforms in one project

One plan can build for more than one ecosystem, for example a Zephyr sensor and the Yocto
gateway it talks to. Each build names its own `system`, each test names the build it uses, and
a single run, gate and report cover all of them.

A single test can't drive boards from two ecosystems at once, because the nodes of a topology
must share a target. Test each side on its own, or against a simulated peer.

## Host operating systems

Linux is the reference platform for every part of HIL Lab. A Mac can run the coordinator and
serve as a bench host; see [macOS](macos.md). A Windows PC can test its own boards with `hil run`,
be a bench host and run the client commands, but it can't be the coordinator; see
[Windows](windows.md). [Platform support](platform-support.md#host-systems) has the full table.

## Another ecosystem

If your build system isn't one of these, a build can run a command of your own
(`command:` in the plan) and point HIL Lab at its artifacts, and a test can use the `command`
runner or pytest. To make it a `system:` that plans name, with its own default artifacts, size
measurement, settings and pinned versions, add it from a Python package: see
[writing build systems](writing-build-systems.md). Flash tools, power switches and instruments
HIL Lab doesn't know can come from your own [drivers](writing-drivers.md). Tell us what you'd
like supported on [GitHub](https://github.com/hillab-dev/hillab/issues).
[Extending HIL Lab](extending.md) lists everything a package can add.

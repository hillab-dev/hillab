---
description: Which platforms, boards, drivers, host systems and tool versions HIL Lab supports, and the status of each.
---

# Platform support

What HIL Lab supports in this release. The tables come from
[`support.yaml`](https://github.com/hillab-dev/hillab/blob/main/support.yaml) in the repository. To
see what an earlier release supports, open that file at the release's tag.

| Status | Meaning |
| --- | --- |
| Tested | A CI job or a recorded run exercises it |
| Untested | It should work, but nobody has recorded a run |
| Not supported | It refuses to run, or can't work on that system |

## Host systems {#host-systems}

Where each part of HIL Lab runs (`hil` is an alias for `hillab`). Linux is the reference platform. [macOS](macos.md) and
[Windows](windows.md) have pages of their own.

<!-- support:roles -->

| Role | Linux | macOS | Windows 11 |
| --- | --- | --- | --- |
| Run tests on this machine (`hil run`) | Tested | Tested | Tested |
| Client of a coordinator (`hil login`, `submit`, `history`) | Tested | Tested | Tested. Needs `--url` |
| Boards from your desk (`hil lab flash`, `forward`, `console`) | Tested | Untested | Tested |
| Bench host (`hil agent`) | Tested | Tested | Tested |
| Coordinator (`hil daemon`) | Tested | Tested | Not supported |
| Worker for builds and tests (`hil worker`) | Tested | Untested | Not supported |
| Sandboxes for untrusted code | Tested | Untested | Not supported |
| USB power per hub port | Tested | Tested | Not supported. Use a network power plug |
| GPIO lines and the INA219 meter | Tested | Not supported | Not supported |
| Switching a board's boot mode or SD card | Not supported | Not supported | Not supported |

<!-- /support:roles -->

Windows 10 and Windows on ARM aren't supported: `hil agent` logs a warning
there and runs all the same.

## Builds and emulation {#builds-and-emulation}

<!-- support:targets -->

| Builds and emulation | Linux | macOS | Windows 11 |
| --- | --- | --- | --- |
| Build Zephyr | Tested | Tested | Tested |
| Build ESP-IDF | Tested | Untested | Tested |
| Build Yocto | Tested | Not supported | Not supported |
| Zephyr in QEMU (`qemu_cortex_m3`) | Tested | Tested | Tested. With QEMU from winget |
| ESP32 and ESP32-C3 in QEMU | Tested | Untested | Tested |
| ESP32-S3 in QEMU | Tested. Some apps [hang](esp-idf.md#run-without-a-board) | Untested | Untested |
| Yocto in QEMU | Tested | Not supported | Not supported |
| `native_sim`, BabbleSim and simulated networks | Tested. BabbleSim needs x86-64 | Not supported. Use a Linux container | Not supported |

<!-- /support:targets -->

## Boards {#boards}

These boards have been flashed and have run a test. Yours doesn't have to be on the list: HIL Lab
works with any board that one of its [drivers](#drivers) can flash and whose console it can read.

<!-- support:boards -->

| Board | Platform | Flash drivers | Bench host |
| --- | --- | --- | --- |
| nRF52840 DK | Zephyr | `west`, `probe-rs` | Linux |
| nRF5340 DK | Zephyr | `west`, `probe-rs` | Linux |
| nRF54L15 DK | Zephyr | `west` | Linux, Windows |
| nRF9160 DK | Zephyr | `west`, `pyocd` | macOS |
| FRDM-MCXA153 | Zephyr | `pyocd`, `probe-rs` | Linux |
| ESP32-C3 DevKit | ESP-IDF | `esptool` | Linux |
| ESP32-C6-DevKitC | ESP-IDF | `esptool` | Linux, Windows |
| ESP32-S3 DevKitC | ESP32 family | `esptool` | macOS |
| FRDM-IMX93 | Embedded Linux | `recovery` | Linux |

<!-- /support:boards -->

## Drivers {#drivers}

An experimental driver has never run on real hardware. `hil lab show` and `hil lab check` name the
ones a station uses. `hil lab drivers` lists every driver installed on a host, those from other
packages included, as `proven` (tested) or `experimental`.

<!-- support:drivers -->

| Capability | Driver | For | Status |
| --- | --- | --- | --- |
| power | [`uhubctl`](inventory-format.md#uhubctl) | USB hubs that switch each port | Tested |
| flash | [`west`](inventory-format.md#west) | Boards `west flash` supports | Tested |
| flash | [`pyocd`](inventory-format.md#pyocd) | CMSIS-DAP and J-Link probes | Tested |
| flash | [`probe-rs`](inventory-format.md#probe-rs) | J-Link, CMSIS-DAP and ST-Link probes | Tested. ST-Link is untested |
| flash | [`esptool`](inventory-format.md#esptool) | ESP32 chips | Tested |
| flash | [`recovery`](inventory-format.md#recovery) | Linux boards that boot a recovery image | Tested. barebox is untested |
| flash | [`fastboot`](inventory-format.md#fastboot) | Linux boards whose U-Boot speaks fastboot | Experimental |
| console | [`serial`](inventory-format.md#serial) | USB and network serial ports | Tested |
| console | [`rtt`](inventory-format.md#rtt) | SEGGER RTT through the debug probe | Tested |
| gpio | [`gpiod`](inventory-format.md#gpiod) | GPIO lines of a Linux bench host | Tested |
| meter | [`ina219`](inventory-format.md#ina219) | An INA219 current sensor on a Linux bench host | Tested |
| meter | [`ppk2`](inventory-format.md#ppk2) | Nordic Power Profiler Kit II | Experimental |

<!-- /support:drivers -->

## Tool versions {#tool-versions}

Other versions may work. A plan can [pin](plan-format.md#environments) the ones your project uses.

<!-- support:toolchains -->

| Tool | Tested with | Needs |
| --- | --- | --- |
| Python | 3.11, 3.12, 3.13 | 3.11 or newer; 3.12 or newer for Zephyr and on Windows |
| Zephyr | 4.5.0 | - |
| Zephyr SDK | 1.0.1 | - |
| ESP-IDF | 6.1.1 | 6.1 |
| kas container | 5.5 | Docker or Podman, on Linux |

<!-- /support:toolchains -->

## Untested setups {#untested}

If you run one of these, [tell us](https://github.com/hillab-dev/hillab/issues) how it went.

<!-- support:untested -->

| Area | Untested |
| --- | --- |
| Bench hosts | Raspberry Pi 5, Mac mini and Windows mini PC; WSL2; an agent in a container |
| macOS | A board's power cut mid-test; an agent through a long idle stretch, or with the application firewall on |
| Debug probes and bridges | ST-Link on any system; CMSIS-DAP, probe-rs and CH34x bridges on Windows |
| ESP-IDF | ESP-IDF installed with `eim` on Linux and macOS |
| Linux boards | barebox; the NetworkManager and ifupdown settings for a board's USB link |
| Shared equipment | A hub replugged on a Mac, or a Shelly plug that lost its power, coming back by itself |
| Login | Google when it doesn't give all of a person's groups, or they decline to share them; Microsoft Entra ID with `allow.domains`, and with accounts made in the tenant instead of invited from outside |
| CI | GitLab CI on GitLab itself (the job's command was tested in the same image) |
| Tailscale | Agents through `tailscale serve`; a CI job that joins the tailnet; a Funnel for `/hooks` only; the example access rules |
| Cloud workers | The commands that create the VM at providers other than Hetzner; Yocto builds and tests on boards on a worker made from it |
| Host management | The Ansible playbooks with real boards, on Debian or on a Raspberry Pi; Balena; NetBird |
| Storage | Record mirrors on S3 servers other than RustFS; PostgreSQL versions other than 16 |

<!-- /support:untested -->

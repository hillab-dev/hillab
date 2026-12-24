# Platform support

What runs where. The table is by role and host operating system. Each cell is one status:

| Status | Meaning |
| --- | --- |
| **Verified** | A test, a CI job or a recorded run on real hardware exercises it |
| **Implemented** | The code exists and nothing exercises it, so it may not work |
| **In progress** | Being built |
| **Not supported** | It refuses to run, or can't work on that system |
| **Unknown** | Nobody has tried it |

[Instruments](instruments.md) uses its own words: Proven means Verified, Experimental means Implemented.

Statuses are words, not colours, and nothing here is a test result for your machine.
[Linux](#linux), [macOS](#macos) and [Windows](#windows) have the details.

## Roles by operating system

| Role | Linux | macOS | Windows 11 |
| --- | --- | --- | --- |
| Dev machine, against a coordinator: `login`, `submit`, `history` (these take `--url`) | Verified | Verified | Verified. Needs `--url`: there is no local daemon socket on Windows |
| Dev machine, local home: `status`, `logs` (no `--url`; they read this machine's home) | Verified | Verified | Unknown |
| Dev machine: `lab flash`, `lab forward`, `lab console` | Verified | Implemented | Verified |
| Dev machine: `lab lease`, `lab power` | Verified | Unknown | Unknown |
| Local run: `hil run` (`hil` is an alias for `hillab`) | Verified | Verified for the test suite and Zephyr builds. The emulated run: Implemented | Verified on one laptop for host tests, boards, and the emulated run with Zephyr and ESP-IDF |
| Coordinator: `hil daemon` | Verified | Verified | Not supported. Run it on Linux or macOS. WSL2: Unknown |
| Agent, stations only | Verified | Implemented | Verified |
| Bench host with boards | Verified | Implemented | Verified on one laptop |
| Worker: `--builds`, `--runs`, `--sandbox` | Verified | Implemented | Not supported |
| Builds | Verified for Zephyr, ESP-IDF and Yocto | Verified for Zephyr. ESP-IDF and kas: Unknown | Verified for Zephyr and ESP-IDF on one laptop, and for your own command. kas: Not supported |
| Sandboxes | Verified | Unknown | Not supported |
| Simulation | Verified (network namespaces, `native_sim`, BabbleSim on x86-64) | Not supported natively. In a container on Apple silicon: Verified | Not supported. QEMU: Verified on one laptop |
| Instrumented bench: meter, GPIO | Verified (INA219 and gpiod on a Raspberry Pi) | Not supported for gpiod and INA219. PPK2: Unknown. Shelly plug: Implemented | Not supported for gpiod and INA219. PPK2: Unknown. Shelly plug: Verified |

### Verified on

| Role | What it was verified on |
| --- | --- |
| Linux, everything | Raspberry Pi 4 on Debian 13, Orange Pi 5, and an x86 Beelink mini PC as bench hosts; CI on Linux with Python 3.11 and 3.13 |
| Linux, Zephyr run with no hardware | A fresh Ubuntu 24.04 container (4 CPUs, 8 GB) on an x86 host, Zephyr 4.5.0, SDK 1.0.1, west 1.5.0, hillab 0.18.1, on 2026-12-20: from nothing to a second green `hil run --only emulated` in about 13 minutes (times in [Try it, no hardware](quickstart.md#how-long-it-takes)) |
| Linux, ESP-IDF build-only run | The same kind of container, ESP-IDF v6.1.1, the demo project, `hil init --chip esp32c3` and `hil run --builds-only`, on 2026-12-20: both builds passed, in about 11 and a half minutes from nothing to a second run |
| Linux, ESP-IDF run with no hardware | The `espressif/idf` v6.1.1 image on an x86 server, with QEMU `esp_develop_9.2.2_20260417`, on 2026-12-22: `hil init --emulated` and `hil run` on the demo project, for the ESP32 and ESP32-C3 |
| macOS, coordinator and client | A MacBook on macOS 27 (Apple silicon) as coordinator, with a Raspberry Pi 4 running `hil agent`; the test suite in CI on macOS |
| macOS, esptool flashing | An ESP32-S3 DevKitC (CP2102N) on a MacBook on macOS 27 (Apple silicon), `power: { driver: none }`, on 2026-12-23: `hil init`, `hil lab check` with a canary, and three flash, boot and console checks in a row |
| macOS, J-Link and pyOCD flashing | An nRF9160 DK, through its own J-Link, on the same MacBook and day, `power: { driver: none }`: the smoke test `hil init` writes, with `west` and `runner: jlink`, and with the `pyocd` driver |
| macOS, cable pulled mid-test | The same board and MacBook, on 2026-12-23: the job was `broken` after `device_gone`, the station went `suspect`, and it was `ready` again about 9 s after the cable went back in |
| macOS, Zephyr builds | An nRF52840 DK blinky builds in about 8 s with Zephyr SDK 1.0.1 and Zephyr 4.5 |
| macOS, USB hub power switching | uhubctl 2.6.0 on an Intel MacBook Pro on macOS 13, with a VIA VL817 hub |
| Windows 11, `hil run` | The same laptop, on 2026-12-24, Python 3.12: a host test, a smoke test on each board from images built on Linux, and a test that hung, stopped at its timeout with its teardown run |
| Windows 11, Zephyr | The same laptop and day, Zephyr 4.5.0, SDK 1.0.1: `hil init`, then `hil run` on `hello_world`, built there, on an nRF54L15 DK and on `qemu_cortex_m3` with QEMU 11.2.0 from winget. The SDK was unpacked by hand, not with `west sdk install` |
| Windows 11, ESP-IDF | The same laptop and day, ESP-IDF 6.1.1 and QEMU `esp_develop_9.2.2_20260417`, both from `eim` 0.23.4: `hil init`, then `hil run` on the demo project, built there. Smoke and Unity tests on an ESP32-C6-DevKitC, and emulated as an ESP32 and an ESP32-C3 |
| Windows 11, cable pulled mid-test | The nRF54L15 DK on the same laptop and day, with no second board: `broken` after two retries, exit code `3` |
| Windows 11, driving a lab's boards | The same laptop and day, against a Linux coordinator: `lab lease --hold`, `flash`, `reset` and `console` on an nRF54L15 DK, and `power`, `console` and `forward` (SSH) on an FRDM-IMX93 running Linux |
| Windows 11, agent and client | Windows 11 Pro 25H2 on a Lenovo laptop, with an nRF54L15 DK and an ESP32-C6, against a Linux coordinator; a CI job runs a set of test files on Windows |

The hosts that run as bench hosts are listed above. Raspberry Pi 5, a Mac mini and a Windows
mini PC as bench hosts are Unknown. The only Windows bench host tried is a laptop.

## Targets by operating system

| Target | Without hardware | Linux | macOS | Windows 11 |
| --- | --- | --- | --- | --- |
| Zephyr | `qemu_cortex_m3` | Verified | Implemented (`brew install qemu`) | Verified on one laptop (QEMU from winget) |
| ESP-IDF | Espressif's QEMU: ESP32, ESP32-C3; ESP32-S3 with [limits](esp-idf.md#run-without-a-board) | Verified | Unknown | Verified on one laptop for the ESP32 and ESP32-C3. ESP32-S3: Unknown |
| Yocto | QEMU | Verified for the build and `ptest`. `oeqa`: Verified; in a git repository, from 0.19.0 | Not supported: the run needs Linux with Docker or Podman | Not supported |

## Python

HIL Lab needs Python 3.11 or newer. Zephyr 4.5 needs 3.12, and CI on macOS and Windows uses
3.12, with local runs on Windows also tested on 3.13. On Windows, use Python 3.12 or 3.13 from uv,
not the Microsoft Store's. Windows 10 and Windows on ARM
aren't supported: `hil agent` logs a warning there and runs all the same.

## Rows each guide depends on {#guide-rows}

Each guide links to the anchor for its section here. A row is only as good as its status:
where it says Implemented or Unknown, follow the guide's warning.

### Try it, no hardware {#try-it-no-hardware}

[Try it, no hardware](quickstart.md) depends on:

- **Local run** and **Simulation**, in [Roles by operating system](#roles-by-operating-system).
- **Zephyr**, **ESP-IDF** and **Yocto** in [Targets by operating system](#targets-by-operating-system).

On Windows, WSL2 is Unknown.

### Add your first board {#add-your-first-board}

[Add your first board](first-board.md) depends on:

- **Local run**, and the bench-host and agent rows.
- Board tools and drivers: see [Linux](#linux), [macOS](#macos) and [Windows](#windows).
- `hil init` fills the inventory in from the boards it finds, on all three systems. If it finds
  none, it writes a template with `CHANGE-ME` values.

### A bench on your desk {#a-bench-on-your-desk}

[A bench on your desk](desk-bench.md) depends on:

- **Bench host with boards**, **Agent, stations only** and **Dev machine** (`lab lease`,
  `lab flash`, `lab forward`, `lab console`).
- Per-port USB power: Linux with uhubctl is Verified; macOS is Verified on one hub and
  laptop; Windows is Not supported, so use `power: { driver: none }` or the Shelly plug.
- A service that keeps the agent running: a systemd unit on Linux, a launchd user agent on macOS
  (it starts when you log in, not at boot), a scheduled task on Windows.

### Your bench in CI {#your-bench-in-ci}

[Your bench in CI](bench-in-ci.md) depends on:

- **Coordinator**: Linux or macOS.
- **Dev machine**: `submit`, `status`, `logs`, which are Verified on all three systems.

### A team or multi-site lab {#a-team-or-multi-site-lab}

[A team or multi-site lab](team-lab.md) depends on:

- **Coordinator**, **Worker** and **Sandboxes**. Sandboxes in practice need Linux with
  Podman or rootless Docker; rootful Docker is refused.
- **Instrumented bench**, for labs with meters.

## Details by system

### Linux {#linux}

The reference platform. Everything in the table above is Verified here. Per-port power uses uhubctl.

### macOS {#macos}

See [macOS](macos.md) for the tested setup. Board detection in `hil init` is Verified with an
ESP32-S3 DevKitC behind a VIA VL817 hub, including its hub port. Flashing with esptool is
Verified on an ESP32-S3 DevKitC plugged into a Mac, as is recovery from a cable pulled mid-test.
J-Link and pyOCD are Verified there on an nRF9160 DK. ST-Link is Unknown, and `lab console`,
`lab flash` and `lab forward` from a Mac are Implemented. There is no documented service for an
agent.

### Windows {#windows}

See [Windows](windows.md). A Windows PC can test its own boards with `hil run`, and be an agent
and a client of a coordinator on Linux or macOS. Verified there: `nrfutil` and J-Link on an nRF54L15 DK, and esptool through a
CP2102N, and board detection in `hil init` with both. Implemented: CMSIS-DAP, probe-rs and CH34x. Unknown: ST-Link on any system.

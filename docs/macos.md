---
description: Use a Mac as a HIL Lab coordinator, bench host or client, and what works differently there from Linux.
---

# HIL Lab on macOS

A Mac can run the coordinator (`hil daemon`; `hil` is an alias for `hillab`), serve its boards as a
bench host and run client commands. Linux is the reference platform, and
[building a bench](bench-guide.md) targets a Raspberry Pi. `native_sim` and BabbleSim need a
container runtime on a Mac, and Yocto images build only on Linux.
[Platform support](platform-support.md) says what has been tested on macOS.

## A Mac as a coordinator

macOS limits a Unix socket's path to 104 bytes. With a long `--home`, HIL Lab puts the daemon's
socket under `/tmp` instead.

If the application firewall is on, allow incoming connections for the Python that runs the daemon
when it listens on the network. An agent dials out to the coordinator and needs no rule.

## Building firmware

Zephyr builds need the Zephyr SDK and a west workspace ([versions](platform-support.md#tool-versions)).
Install the SDK with `west sdk install -t arm-zephyr-eabi`, which gives you the minimal bundle plus
the ARM toolchain. The SDK has no macOS host tools.

For emulated tests, install QEMU with `brew install qemu`. The Zephyr SDK ships QEMU for Linux
only. HIL Lab finds `qemu-system-*` on `PATH`. ESP-IDF tests need
[Espressif's QEMU](esp-idf.md#run-without-a-board) instead.

## Probes and flash tools

SEGGER J-Link and `nrfutil` have macOS (arm64) builds. `nrfjprog`, which Nordic has deprecated,
doesn't; use `nrfutil`. `esptool` and `pyocd` are Python and work on macOS.

To flash with J-Link and no `nrfutil`, use `{ driver: west, runner: jlink, device: nRF9160_xxAA }`,
with J-Link's name for your chip as the [`device`](inventory-format.md#west). SEGGER's software may
update the firmware of an older on-board J-Link the first time it connects.

## A Mac as a bench host

### Console ports

macOS has no `/dev/serial/by-id`. Name console ports with `port: usb:<serial number>` instead,
which resolves through pyserial on macOS and Linux.

`hil init` finds the boards plugged in and writes these names for you, with the hub port of a board
behind a hub that `uhubctl` can switch. A device with no serial number of its own is named by its
`/dev/cu.*` path instead, which can change when you plug it in elsewhere. To list the serial
numbers yourself, run `uvx --from pyserial pyserial-ports -v`.

### USB hub power

`uhubctl` works on macOS. Install it with `brew install uhubctl`; it needs no root.

- Hubs are named from macOS's location IDs (`20-1.3`, not Linux's `1-1.3`). Read the names
  from `uhubctl`.
- Power really goes off, but macOS keeps the device (and its `/dev/cu.*`) while the port is off,
  and replaces it when power returns. HIL Lab tells the new device from the old one by its
  IORegistry id. The console reattaches to the new device after a power cycle, and
  `hil lab check --wiring` passes when the device is replaced.
- There is no equivalent of the Linux sysfs fallback for a port stuck in enumeration.

### Keep the agent running

An agent or a worker runs as a launchd user agent, which starts when you log in, not at boot.
[A bench on your desk](desk-bench.md#keep-it-running) has the files, and
[how to keep the Mac awake](desk-bench.md#keep-it-awake): an agent on a sleeping Mac drops its
link, and the coordinator counts it as lost.

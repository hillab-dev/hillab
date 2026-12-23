# HIL Lab on macOS

A Mac works well as a coordinator and can serve as a bench host, with the gaps listed below.
Linux is the reference platform, and [building a bench](bench-guide.md) targets a Raspberry Pi.
CI runs the whole test suite on macOS nightly (when main changed), on every release, and on
dependency changes or PRs labelled `macos`; it doesn't gate merges. Simulation needs a container
runtime on a Mac. Not yet verified: sandboxes on macOS. See [platform support](platform-support.md)
and the [guides](guides.md) for what has been verified.

## What has been tested

On an Apple-silicon MacBook (macOS 27), with a Raspberry Pi 4 running `hil agent` (`hil` is an alias
for `hillab`):

- `hil daemon` with the TCP API, and an agent on the Pi registering over the LAN.
- Leasing a Pi board from the Mac: power cycle, flash, boot banner, console send and expect,
  reset, and reading the device id. A reset-to-banner round trip takes about 1.8 s.
- Canaries and requalification through the agent, and freezing the agent mid-test (see
  [when the network fails](remote-agent.md#when-the-network-fails)).
- Building firmware on the Mac and testing it on the Pi's boards, over a 20-run soak.
- The Unix socket. macOS limits its path to 104 bytes, so with a long `--home` HIL Lab puts the
  socket under `/tmp`.

## Building firmware

Zephyr builds work with Zephyr SDK 1.0.1 and a Zephyr 4.5 west workspace. Install the SDK with
`west sdk install -t arm-zephyr-eabi`, which gives you the minimal bundle plus the ARM
toolchain. The SDK has no macOS host tools. A blinky for the nRF52840 DK builds in about
8 s.

With Homebrew's CMake 4, Zephyr 4.2 fails unless `ZEPHYR_TOOLCHAIN_VARIANT` is set. When it's
unset, HIL Lab sets it to `zephyr` for west builds.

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
which resolves through pyserial on macOS and Linux. It has been tested on Linux with J-Links and
on a Mac with an ESP32-S3 DevKitC.

`hil init` finds the boards plugged in and writes these names for you, with the hub port of a board
behind a hub that `uhubctl` can switch. A device with no serial number of its own is named by its
`/dev/cu.*` path instead, which can change when you plug it in elsewhere. To list the serial
numbers yourself, run `python -m serial.tools.list_ports -v`.

### USB hub power

`uhubctl` works on macOS. It was tested with uhubctl 2.6.0 on an Intel MacBook Pro running
macOS 13, with a VIA VL817 hub. Install it with `brew install uhubctl`; it needs no root.

- Hubs are named from macOS's location IDs (`20-1.3`, not Linux's `1-1.3`). Read the names
  from `uhubctl`.
- Power really goes off, but macOS keeps the device (and its `/dev/cu.*`) while the port is off,
  and replaces it when power returns. HIL Lab tells the new device from the old one by its
  IORegistry id. The console reattaches to the new device after a power cycle, and
  `hil lab check --wiring` passes when the device is replaced.
- There is no equivalent of the Linux sysfs fallback for a port stuck in enumeration.

### Application firewall

The firewall was off on the reference Mac. If yours is on, allow incoming connections for the
Python that runs the daemon or agent.

## Known gaps

- Cutting a board's power mid-test hasn't been tried on a macOS bench host. Pulling its USB cable
  has: the station went `suspect`, then `ready` again by itself once the cable was back.
- [Building a bench](bench-guide.md#run-the-daemon-as-a-service) covers running as a service
  with systemd only. On a Mac you'd need a launchd agent (`~/Library/LaunchAgents`;
  [A bench on your desk](desk-bench.md) has one that has been loaded once), plus `caffeinate` or
  `pmset` so the Mac doesn't sleep: an agent on a sleeping Mac drops its link, and the
  coordinator counts it as lost.
- Permission hints are only partly platform-specific. The console's hint is right for macOS,
  but uhubctl's still mentions udev.

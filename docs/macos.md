# HIL Lab on macOS

A Mac works well as a coordinator and can serve as a bench host, with the gaps listed below.
Linux is the reference platform, and the [bench guide](bench-guide.md) targets a Raspberry Pi.
CI runs the whole test suite on macOS.

## What has been tested

On an Apple-silicon MacBook (macOS 27), with a Raspberry Pi 4 running `hillab agent`:

- `hillab daemon` with the TCP API, and an agent on the Pi registering over the LAN.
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
toolchain. The SDK has no macOS host tools yet. A blinky for the nRF52840 DK builds in about
8 s.

With Homebrew's CMake 4, Zephyr 4.2 fails unless `ZEPHYR_TOOLCHAIN_VARIANT` is set. When it's
unset, HIL Lab sets it to `zephyr` for west builds.

For emulated tests, install QEMU with `brew install qemu`. The Zephyr SDK ships QEMU for Linux
only. HIL Lab finds `qemu-system-*` on `PATH`.

## Probes and flash tools

SEGGER J-Link and `nrfutil` have macOS (arm64) builds. `nrfjprog` does not, since Nordic has
deprecated it; use `nrfutil`. `esptool` and `pyocd` are Python and work on macOS.

## A Mac as a bench host

### Console ports

macOS has no `/dev/serial/by-id`. Name console ports with `port: usb:<serial number>` instead,
which resolves through pyserial on macOS and Linux. This has been tested with the Pi's J-Links,
but not yet on a Mac with a board attached.

`hillab init` can't detect boards on a Mac, because its detection reads Linux sysfs. On a Mac it
writes a template that names ports `usb:CHANGE-ME` and tells you to fill in each board's USB
serial number. List them with `python -m serial.tools.list_ports -v`. Detection through
pyserial's port list (VID, PID, serial number) is planned.

### USB hub power

`uhubctl` works on macOS. It was tested with uhubctl 2.6.0 on an Intel MacBook Pro running
macOS 13, with a VIA VL817 hub. Install it with `brew install uhubctl`; it needs no root.

- Hubs are named from macOS's location IDs (`20-1.3`, not Linux's `1-1.3`). Read the names
  from `uhubctl`.
- Power really goes off, but macOS keeps the device (and its `/dev/cu.*`) while the port is off,
  and replaces it when power returns. HIL Lab tells the new device from the old one by its
  IORegistry id. The console reattaches to the new device after a power cycle, and
  `hillab lab check --wiring` passes when the device is replaced.
- There is no equivalent of the Linux sysfs fallback for a port stuck in enumeration.

### Application firewall

The firewall was off on the reference Mac. If yours is on, allow incoming connections for the
Python that runs the daemon or agent.

## Known gaps

- No power or cable drill has been run on a macOS bench host yet.
- The bench guide covers running as a service with systemd only. On a Mac you'd need a launchd
  agent (`~/Library/LaunchAgents`), plus `caffeinate` or `pmset` so the Mac doesn't sleep: an
  agent on a sleeping Mac drops its link, and the coordinator counts it as lost.
- Permission hints are only partly platform-specific. The console's hint is right for macOS,
  but uhubctl's still mentions udev.

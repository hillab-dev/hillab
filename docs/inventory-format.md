---
description: Every key of the inventory, which describes a lab's stations and boards and how to power, flash and talk to each one.
---

# Inventory format

The inventory describes a lab's hardware: its stations, the boards on them, and how HIL Lab
powers, flashes and talks to each board. It belongs to whoever runs the bench. Plans never refer
to it, so a project's tests don't change when boards are added, moved or replaced. The JSON Schema
is
[`schemas/inventory.schema.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/inventory.schema.json).

## An example

One station with an nRF52840 DK, powered through a USB hub port, flashed with `west`, with a
serial console and a PPK2 current meter:

```yaml
lab: oakland-bench
stations:
  - id: nrf52-a
    host: bench-pi-1
    labels: { board: nrf52840dk, rev: "B", radio: ble }
    canary: { image: canaries/nrf52840dk.hex, expect: "Hello World", timeout: 20s }
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        serial: "000683123456"          # probe serial; passed to flash drivers
        flash: { driver: west, runner: nrfutil }
        console: { driver: serial, port: /dev/serial/by-id/usb-SEGGER_J-Link_000683123456-if00, baud: 115200 }
        power: { driver: uhubctl, hub: "1-1", port: 3 }
    instruments:
      - { id: ppk2-a, kind: meter, driver: ppk2, wired_to: dut }
```

A fuller example with three boards is
[`examples/zephyr-hil-demo/lab/stations.yaml`](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/stations.yaml).

## Where HIL Lab finds it

HIL Lab looks for the inventory in this order:

1. The `--inventory` option.
2. `inventory:` in `config.yaml` (a relative path is relative to the home).
3. A `lab/` directory next to the plan.

It loads every `*.yaml` and `*.yml` file in the directory. A coordinator also adds the stations
of every agent registered with it.

## Stations and devices

The top level of a file has `lab`, the lab's name (required), `stations`, and optionally
`schema_version`, which is `"1"`. The coordinator may also write
an `agent` entry into files it keeps for a registered agent; you don't write that yourself.

A station's id is qualified by its lab, so `nrf52-a` above is `oakland-bench/nrf52-a`.

| Station key | Meaning |
| --- | --- |
| `id` | The station's id (required) |
| `host` | The bench host it's wired to |
| `labels` | Labels that plans select on, such as `board`, `rev` or `radio` |
| `canary` | `image`, `expect` and `timeout` (default `30s`): a known-good image and the console text that shows it booted. `image` is relative to the inventory file |
| `devices` | One or more devices (required) |
| `instruments` | Bench instruments, such as meters (see [Instruments](#instruments)) |

| Device key | Meaning |
| --- | --- |
| `role` | The device's role on the station, default `dut`. Roles must be unique within a station |
| `target` | The build target it runs, such as `nrf52840dk/nrf52840` (required) |
| `serial` | The probe's serial number, passed to flash drivers |
| `probe` | The serial number of a separate debug probe, such as a J-Link on the board's debug connector. The flash driver and `rtt` consoles use it instead of `serial`, unless their own settings name a probe |
| `labels` | Labels of its own, merged over the station's |
| `power`, `flash`, `console`, `gpio` | Each names a driver and its settings (see [Drivers](#drivers)). A device without `power` or `flash` gets the `none` driver for it |
| `consoles` | Several consoles by name, instead of `console` (see [Several consoles](#several-consoles)) |
| `boot` | How a Linux board boots, if it isn't the usual U-Boot way (see [Boot settings](#boot-settings)) |
| `port_timeout` | How long the console's USB port may take to come back after the board's power is switched on, such as `45s`. Default 15 s, and 30 s in the wiring check of `hil lab check` (`hil` is an alias for `hillab`) |
| `allow_protection_writes` | Let images write debug-lock, option-byte or eFuse settings |
| `forward` | TCP ports a lease holder may reach (see [Forwarding ports](#forwarding-ports)) |

### Labels a device gets automatically

A plan's selector is matched against a device's labels merged over its station's. On top of the
labels you write, every device also has:

- `target`, its build target;
- `lab`, the station's lab;
- the lab's `labels` from the coordinator's `labs:` config;
- `chip`, for a device flashed with `esptool`, taken from the driver's `chip` setting unless
  it is `auto`. ESP-IDF builds find their boards by this label;
- `console`, its console driver's name (`serial`, `rtt`), so a test of firmware whose console
  is RTT can ask for `console: rtt`, and tests of firmware on a UART for `console: serial`;
- `console.<name>`, the driver of each of its [named consoles](#several-consoles), so a test that
  reads the `m7` console can ask for `console.m7: serial`. `console` is then the default one's;
- `gpio: "true"` if it has `gpio` lines;
- one label per instrument wired to it, named for the instrument's kind, with the instrument's id
  as its value (`meter: ppk2-a`).

### Which port is the console

A debug probe or a USB-serial chip can have several ports, and their names don't say which one the
firmware prints on. To find out:

```sh
hil lab identify nrf54l15dk-a
```

It leases the station, opens each of the board's serial ports, resets the board, and shows what each
port printed in the next 5 seconds (`--seconds` changes that). Then it suggests the `console` line, or
the `consoles` lines if several ports printed. It flashes nothing, sends nothing to the ports and
doesn't change the inventory. The board's firmware has to print something after a reset.

The board's ports are those of the USB device that its entry names, by `serial`, the flash tool's port
or serial number, or the present console. If the entry names none that is connected, the command tries
the ports that no station in the same inventory uses. It never opens another station's port, since that
can reset an ESP32.

A lease opens the console in the inventory first, and fails if that port doesn't exist. Leave `console`
out until you know it.

### Several consoles

Some boards have a console per core, or one on RTT beside the UART. Name them in `consoles`, and mark
one as the default:

```yaml
        consoles:
          linux: { driver: serial, port: "usb:5B6D004166#0", default: true }
          m7:    { driver: serial, port: "usb:5B6D004166#1" }
```

The canary, the bootloader and the Linux shell use the default one, and a test reaches it as
`dut.console`. The others are `dut.consoles["m7"]` in a test and `hil lab console <station> --name m7`
on the command line. All of them open with the station, and each has its own log: the default's is
`console-dut.log`, and the others' are like `console-dut.m7.log`.

A name has up to 32 lower-case letters, digits, `-` and `_`. Besides its driver's settings, each
console takes:

| Setting | Meaning |
| --- | --- |
| `default` | `true` on exactly one |
| `board_powered` | Default true. Set it to false for a console on an adapter that keeps its power while the board is off. HIL Lab then reads it through a power cycle |

Two consoles can't share a serial port. `rtt` consoles can share a debug probe if each has its own
`channel` and they have the same `target` and `frequency`. An `rtt` console and the same probe's serial
ports work together.

A coordinator or a client of a release without `consoles` still uses the station, with its default
console only.

### Identifying the board

A record's `dut_id` is read from the board itself when the flash driver can do that: the nRF
FICR through `nrfutil` or `nrfjprog` (with the `west` driver's `nrfutil`, `jlink` or
`nrfjprog` runner), or an ESP32's eFuse MAC. Otherwise it is the probe serial.

### Protection writes

The flash guardrails refuse images that would write debug-lock, option-byte or eFuse settings
([security](security.md)). A device can set `allow_protection_writes: true` to allow them. Only
do this for boards you are willing to lose.

### Boot settings

A Linux board flashed with [`recovery`](#recovery) or [`fastboot`](#fastboot) boots through its
bootloader, and HIL Lab follows it on the console ([how a board boots](linux-boards.md#how-a-board-boots)).
Without a `boot` entry it expects U-Boot with its usual messages. Set only what differs on your
board:

```yaml
    boot:
      prompt: 'ACME> $'
      login_timeout: 10m
```

| Setting | Meaning | U-Boot's default | barebox's default |
| --- | --- | --- | --- |
| `bootloader` | `u-boot` or `barebox` | | |
| `banner` | Its first line | `U-Boot 2025.04`, SPL's too | `barebox 2026.12` |
| `autoboot` | Its countdown | `Hit any key to stop autoboot` | `Hit ... to stop autoboot` |
| `interrupt` | What to send to stop the countdown | a newline | Ctrl-C (`"\x03"`) |
| `prompt` | Its command prompt | `=> ` | `barebox:` or `barebox@<board>:/ ` |
| `command` | Boots the installed image from the prompt | `boot` | `boot` |
| `login` | The image's login prompt | `login: ` | `login: ` |
| `bootloader_timeout` | How long the banner and the countdown may each take | 30 s | 30 s |
| `prompt_timeout` | From stopping the countdown to the command prompt | 30 s | 30 s |
| `kernel_timeout` | From the bootloader to the kernel's first line | 60 s | 60 s |
| `login_timeout` | From the kernel to the login prompt | 5 min | 5 min |
| `shell_timeout` | How long each step of logging in may take: a fresh login prompt, then `root`'s shell, then its first command | 30 s | 30 s |

`banner`, `autoboot`, `prompt` and `login` are regular expressions. Put them in single quotes, so
YAML leaves backslashes alone; `interrupt` needs double quotes for an escape such as `"\x03"`.
End a `prompt` with `$`, so it doesn't match in the middle of a line.

barebox needs the `recovery` driver with a `recovery_command`, since the `fastboot` driver's
commands are U-Boot's. Its default texts come from barebox's source and are
[untested](platform-support.md#untested), so compare them with your board's console.

### Forwarding ports

A device can set `forward` to let the person holding a lease reach some of its TCP ports from
their own machine with `hil lab forward`:

```yaml
devices:
  - role: dut
    target: imx93-11x11-lpddr4x-frdm
    forward: { ports: [22] }                       # at the board's address on the agent's link
  - role: gateway
    target: ...
    forward: { address: 192.168.50.2, ports: [22, 80] }   # an address the agent can reach
```

`address` is either `link` or an IP address. `link`, the default, is the board's address on the
agent's own link to it, as for Linux boards. Only the listed ports are forwarded, and a device
without `forward` refuses every forward. When a lease that forwarded ports ends, its station runs
its canary.

## Drivers

Each capability names its driver and settings, as in `{ driver: west, runner: nrfutil }`. These
drivers come with HIL Lab:

| Capability | Driver | Use it for |
| --- | --- | --- |
| power | [`uhubctl`](#uhubctl) | Switching a USB hub port |
| power | [`none`](#none) | No power control |
| flash | [`west`](#west) | Anything `west flash` supports |
| flash | [`esptool`](#esptool) | ESP32 chips |
| flash | [`pyocd`](#pyocd) | CMSIS-DAP probes, without west |
| flash | [`probe-rs`](#probe-rs) | J-Link, CMSIS-DAP and ST-Link probes |
| flash | [`fastboot`](#fastboot) | Linux boards whose U-Boot speaks fastboot. [Experimental](platform-support.md#drivers) |
| flash | [`recovery`](#recovery) | Linux boards whose U-Boot has no USB |
| flash | [`none`](#none) | No flashing |
| console | [`serial`](#serial) | A UART over USB, or a console on the network |
| console | [`rtt`](#rtt) | SEGGER RTT through the debug probe |
| gpio | [`gpiod`](#gpiod) | Bench-host GPIO lines on Linux |
| meter | [`ppk2`](#ppk2) | A Nordic Power Profiler Kit II. [Experimental](platform-support.md#drivers) |
| meter | [`ina219`](#ina219) | An INA219 current sensor on I2C |
| any | [`fake`](#fake) | Tests of HIL Lab itself |

Other packages can add more (see [writing drivers](writing-drivers.md)), and
`hil lab drivers` lists every driver installed on a host. A driver kept in a lab's own
repository can be named by its `module:Class` path until it is packaged.

HIL Lab checks settings when the inventory loads, for the drivers installed on that host. A bad
value or a missing setting stops the inventory from loading, and the error names the station,
the driver and the setting. A setting the driver doesn't have is ignored with a warning in the
agent's log and in `hil lab check`. That lets you keep notes such as a hub port's `label`,
and still catch typos. A driver that takes `serial` gets the device's `serial` unless it sets
its own.

An experimental driver has never run on real hardware. `hil lab show` and `hil lab check` name any
that a station uses, and every attempt that opens one records it.

### `uhubctl` {#uhubctl}

Switches power on one port of a USB hub with [uhubctl](https://github.com/mvp/uhubctl). See
[USB hub power switching](bench-guide.md#usb-hub-power-switching).

| Setting | Meaning |
| --- | --- |
| `hub` | The hub's location, as uhubctl names it (`-l`), such as `1-1`. Required |
| `port` | The port on that hub (`-p`). Required |
| `sudo` | Run uhubctl through `sudo -n`. Default false |
| `off_time` | Seconds a port stays off before power returns, default 5. It applies within one power cycle and between one job's off and the next job's on. Shorter can leave on-board probes, such as the nRF DK's J-Link, booting in the wrong mode |
| `powers_console` | Default true. Set it to false when the console's USB-serial bridge has its own power, like the FRDM-IMX93's debug port. The console then keeps reading through a power cycle, so the first lines of the boot aren't missed |

### `none` {#none}

As a power driver, `none` means no power control: station teardown resets the board instead. As
a flash driver, it refuses any attempt to flash or erase as not supported. A device without
`power` or `flash` gets `none` for it. It takes no settings.

### `west` {#west}

Flashes with `west flash` from the build directory. Without west on the bench host, or for a
canary image, it runs the runner's own tool on the `.hex` file instead.

| Setting | Meaning |
| --- | --- |
| `runner` | `nrfutil` (the default), `jlink`, `nrfjprog`, `pyocd` or `openocd` |
| `device` | For `jlink`: J-Link's name for the chip, such as `nRF9160_xxAA` or `RW612`. HIL Lab then resets, erases and writes canary images with SEGGER's `JLinkExe`. Without it, those need `nrfjprog`, which knows only Nordic's chips |
| `extra_args` | More arguments for `west flash` |
| `serial` | The probe to use. Default: the device's `serial` |
| `timeout` | How long a write or an erase may take, in seconds or as a duration such as `10m`. Default 180 |

Set `timeout` well above what a write normally takes. A write that's stopped partway can leave a
chip protected, such as an nRF54L15, and nothing flashes until you unlock it with
`nrfutil device recover`, which erases the whole chip.

### `esptool` {#esptool}

Writes an ESP-IDF build's images at their offsets with esptool, using the build's flash mode,
size and frequency, then resets the chip.

| Setting | Meaning |
| --- | --- |
| `port` | The serial port (see [Serial ports](#serial-ports)). Required |
| `chip` | The chip, such as `esp32c3`, or `auto` (the default). Unless it is `auto`, it becomes the device's `chip` label, which ESP-IDF builds match on |
| `baud` | Default 921600 |
| `offset` | Where a single image goes, default `0x0` |
| `timeout` | How long a write or an erase may take, in seconds or as a duration such as `10m`. Default 180 |

### `pyocd` {#pyocd}

Flashes through [pyOCD](https://pyocd.io), for CMSIS-DAP probes such as NXP's MCU-Link and
DAPLink, without west on the bench host.

| Setting | Meaning |
| --- | --- |
| `target` | pyOCD's name for the chip, such as `mcxa153` |
| `serial` | The probe's unique id. Default: the device's `serial` |
| `timeout` | How long a write or an erase may take, in seconds or as a duration such as `10m`. Default 180 |

### `probe-rs` {#probe-rs}

Flashes J-Link, CMSIS-DAP (MCU-Link, DAPLink) and ST-Link probes through the
[probe-rs](https://probe.rs) CLI. It flashes an ELF, HEX or BIN, verifies it and resets. Needs
`probe-rs` on the bench host.

| Setting | Meaning |
| --- | --- |
| `chip` | probe-rs's name for the chip, from `probe-rs chip list`, such as `nRF52840_xxAA`, `nRF5340_xxAA` or `MCXA153`. Required |
| `probe` | The probe, as `VID:PID:serial`. Default: the device's `serial`, found in `probe-rs list` |
| `protocol` | `swd` (the default) or `jtag` |
| `speed` | The probe's clock in kHz |
| `connect_under_reset` | Default false |
| `base_address` | Where a BIN goes. A BIN needs it |
| `allow_erase_all` | Default false. Lets probe-rs unlock a protected chip by erasing all of it. An nRF5340 DK needs it, since it locks itself again on every reset |
| `timeout` | How long a write or an erase may take, in seconds or as a duration such as `10m`. Default 180 |

An image too big for the chip's memory is `bad_image`, the code's fault.

### `fastboot` {#fastboot}

For Linux boards whose U-Boot speaks fastboot, such as NXP's i.MX boards. The driver is
[experimental](platform-support.md#drivers), and it overwrites the board's eMMC. It stops U-Boot's
autoboot on the station's console, runs `fastboot <gadget>` and writes the eMMC with NXP's `uuu`.
Needs `uuu` and its udev rule (`uuu -udev`).

| Setting | Meaning |
| --- | --- |
| `usb` | uuu's USB path for the board, from `uuu -lsusb` |
| `gadget` | U-Boot's USB controller, default 0 |
| `mmc` | Default 0 |
| `bootloader` | Default false. Also write `imx-boot` to the eMMC's `boot0` and boot from it. A broken U-Boot then needs serial download by hand |
| `timeout` | How long writing an image may take, in seconds or as a duration such as `30m`. Default 900 |
| `device_timeout` | How long to wait for the board's fastboot device, default 30 seconds |
| `uuu` | The tool's path, default `uuu` |

### `recovery` {#recovery}

For Linux boards whose bootloader has no USB. It stops the bootloader on the station's console, starts the
recovery Linux (`hillab-recovery`, see `examples/yocto-qemu`) from the eMMC's last blocks,
writes the disk image over SSH on its USB network link, then checks the ranges in the image's
`.bmap`. Needs `ssh`. [Yocto and embedded Linux](linux-boards.md#writing-the-image) explains
the setup.

| Setting | Meaning |
| --- | --- |
| `usb` | The bench host's USB path of the board's device port, such as `1-1.2`. Required |
| `recovery_block` | The first 512-byte block of the recovery FIT on the eMMC. Images that would reach it are refused, with or without a `.bmap`. Required |
| `recovery_blocks` | The blocks U-Boot reads, default `0x30000` |
| `mmc` | Default 0 |
| `load_address` | Where in memory U-Boot reads the recovery FIT to, default `0x90000000`. It must be free RAM above the kernel's own address |
| `recovery_command` | What to run at the bootloader's prompt to start the recovery Linux, instead of U-Boot's `mmc read` and `bootm`. Replaces `mmc`, `recovery_blocks` and `load_address`. Required for barebox |
| `device` | The eMMC in the recovery Linux, default `/dev/mmcblk0` |
| `timeout` | How long writing an image may take, in seconds or as a duration such as `30m`. Checking it afterwards may take as long again. Default 900 |
| `start_timeout` | How long the recovery Linux may take to start, default 90 seconds |
| `link_timeout` | How long its USB network link may then take to come up on the bench host, default 30 seconds |

### `serial` {#serial}

| Setting | Meaning |
| --- | --- |
| `port` | The port (see [Serial ports](#serial-ports)). Required |
| `baud` | Default 115200 |
| `dtr`, `rts` | The levels those lines are set to when the port opens. Set both to false to keep an ESP32 board's auto-reset circuit quiet |

### `rtt` {#rtt}

Reads SEGGER RTT through the board's debug probe, using pyOCD, for firmware whose console is RTT.
In Zephyr that takes `CONFIG_USE_SEGGER_RTT=y`, `CONFIG_RTT_CONSOLE=y` and
`CONFIG_UART_CONSOLE=n`, plus `CONFIG_SHELL_BACKEND_RTT=y` and `CONFIG_SHELL_BACKEND_SERIAL=n`
for a shell. The `rtt-console` snippet sets only the first two, so the shell stays on the UART.

| Setting | Meaning |
| --- | --- |
| `target` | pyOCD's name for the chip, such as `nrf52840`, `mcxa153` or `nrf5340_xxaa`. Required. A chip pyOCD doesn't build in comes from its vendor's pack: `pyocd pack install nrf5340_xxaa` on the bench host |
| `probe` | pyOCD's unique id for the probe. Default: the device's `probe`, else its `serial`, without leading zeros for a J-Link |
| `channel` | The RTT channel, default 0 |
| `frequency` | The SWD clock in Hz |

It finds the control block by scanning RAM, every RAM region of the chip's memory map in turn,
and attaches again after every flash, reset and power cycle. Output written before it attaches
stays in the channel's buffer. It lets go of the probe while the board is off and while a flash
driver on the same probe runs. A probe that disappears mid-test (pulled, or its USB died) is
`device_gone`, a station fault: the attempt is `broken`, and the station is suspect until its
canary passes.

Only images built with an RTT console can talk on this station. HIL Lab reads the image's ELF
before placing a job: when it has symbols and no `_SEGGER_RTT` (the RTT control block), the job
isn't placed on stations whose console is `rtt`, and if no other station matches it's
`unschedulable`, saying why. An image it can't read that way (no ELF, or a stripped one) is placed
anyway. If its console then never finds a control block, the attempt is `no_rtt_block`: the job is
retried on another station, and it doesn't count against this one's health (the station is
`suspect` until its canary passes, as after any station fault).

J-Link probes need SEGGER's J-Link software, which pyOCD reaches through `pylink-square` (pyOCD
installs it). J-Link software V10 or later needs pyOCD 0.47 or later, which `hillab[hardware]`
installs. An older pyOCD refuses to open the probe ("Version 5.02 required").

### `gpiod` {#gpiod}

Linux only, through libgpiod v2; `hillab[hardware]` installs the bindings. The user needs
access to `/dev/gpiochip*`, which on Raspberry Pi OS means the `gpio` group.

| Setting | Meaning |
| --- | --- |
| `chip` | Default `gpiochip0` |
| `lines` | The named lines (see [GPIO](#gpio)). Required |

### `ppk2` {#ppk2}

A meter instrument (see [Meters](#meters)), [experimental](platform-support.md#drivers). Needs `ppk2-api` (`hillab[hardware]`).

| Setting | Meaning |
| --- | --- |
| `port` | Default: the first PPK2 found. `usb:<serial>` works |
| `mode` | `ampere` (the default), in series with the board's supply, or `source`, where the PPK2 powers the board |
| `voltage` | The source voltage, and the VDD level in ampere mode, default `3.0V` |

### `ina219` {#ina219}

A meter instrument (see [Meters](#meters)). Linux only; needs `smbus2` (`hillab[hardware]`).

| Setting | Meaning |
| --- | --- |
| `shunt` | The shunt resistor in ohms, default 0.1. That's the module's own, and too coarse for sleep currents (see the [bench guide](bench-guide.md)) |
| `bus` | The I2C bus number, default 1 |
| `address` | Default `0x40` |
| `range` | The range across the shunt: `40mV` (the default), `80mV`, `160mV` or `320mV` |
| `average` | Conversions per reading: 1 (the default), 2, 4 and so on up to 128. At 1 it reads at most about 1.9 kHz |
| `offset` | A current subtracted from every reading, such as `3uA`: the chip's zero error, read with the board unpowered |

### `fake` {#fake}

A scriptable fake for HIL Lab's own tests, for every capability (see
`src/hillab/station/drivers/fake.py`). Its board's state is kept in files, so a test can
unplug the board or fail a flash.

| Setting | Meaning |
| --- | --- |
| `board`, `state_dir` | Which fake board, and where its state is kept |
| `lines`, `echo`, `echo_delay` | gpio only. `echo` (`{out_line: in_line}`) makes the "firmware" copy one line to the other, after `echo_delay` (default `2ms`) |
| `noise` | meter only. The relative spread of readings, default 0.05. A fake meter reads the board state's `current` (or `currents`, keyed by a substring of the image), and 0 while the board is off |

## Serial ports

A `port` for a serial console or `esptool` can take any of these forms:

| Form | Example | Notes |
| --- | --- | --- |
| `usb:<serial number>` | `usb:000683612121` | Works on any OS. The USB device's serial number (a J-Link's is printed on it and shown by `nrfutil device list`). It is resolved to the current device name every time the port is opened, so it survives re-enumeration |
| `usb:<serial number>#<n>` | `usb:001050012345#1` | For a device with several serial ports, such as the three on an nRF5340 DK's J-Link: the `n`th, counting from 0, in interface order |
| A path | `/dev/serial/by-id/usb-SEGGER_J-Link_000683612121-if00` | Linux by-id names are stable too. macOS has no `/dev/serial/by-id`, and its `/dev/cu.usbmodem...` names depend on the USB port |
| A pyserial URL | `socket://bench:4000`, `rfc2217://bench:4000` | A console on the network |

Because `usb:` works the same on Linux and macOS, one inventory can move between hosts.
`hil lab check` shows what each port resolved to.

## GPIO

GPIO lines are bench-host pins wired to a device, each given a name that tests use:

```yaml
    devices:
      - target: nrf52840dk/nrf52840
        gpio:
          driver: gpiod
          chip: gpiochip0
          lines:
            button: { line: 17, direction: out }                 # drives a board input
            led:    { line: 27, direction: in, bias: pull_down } # reads a board output
            nreset: { line: 22, direction: out, active_low: true, initial: 0 }
```

| Line setting | Values |
| --- | --- |
| `line` | The line number on the chip |
| `direction` | `in` or `out` |
| `bias` | Inputs only: `pull_up`, `pull_down` or `disabled` |
| `initial` | An output's value when the station opens |
| `drive` | Outputs only: `push_pull` (the default), `open_drain` or `open_source` |
| `active_low` | Invert the line's logic |

An open-drain line only pulls low. Use it to press a board button whose pin has a pull-up, and to
stay clear of a board running below the host's 3.3 V.

Lines are requested for the length of a job and released afterwards. A device with `gpio`
matches `requires: { gpio: true }`.

Tests call `dut.gpio.set(name, value)`, `get(name)` and
`wait_edge(name, "rising" | "falling" | "both", timeout)`. In the test kit it's `t.dut.gpio`.
`set` returns the time it started driving the line, and `wait_edge` returns the kernel's
timestamp of the edge. Both are on the bench host's clock, so `wait_edge(...) - set(...)` is the
board's response time, even through a remote agent. `wait_edge` also sees an edge that happened
before it was called, as long as it came after the last `set` or the last edge it returned. A
missing edge is `edge_timeout`, the code's fault.

## Instruments

A station's `instruments:` are its bench instruments. Each one is wired to one device
(`wired_to`, the `dut` by default). `kind` is either `meter` or `instrument`. `instrument` covers
anything else on the bench that has no fixed interface, such as a temperature probe or a relay
board. A test reaches each instrument by id from its device, as `dut.instruments["temp"]`, and
calls whatever its driver offers. Other packages can provide instrument drivers (see
[Writing drivers](writing-drivers.md)).

### Meters

A meter measures the device named by `wired_to`:

```yaml
    instruments:
      - id: ppk2-a
        kind: meter
        driver: ppk2
        wired_to: dut
        mode: source
        voltage: 3.0V
```

The instrument's kind becomes a label on the devices it measures (`meter: ppk2-a`). A test can
require `{ meter: ppk2-a }`, or `meter: true` for any meter, or any label of your own on the
station.

Tests call `t.meter.sample(rate, duration)`, which attaches the samples to the test as
`meter-<n>.csv` and returns a `Series` with `mean()`, `p99()`, `max()`, `min()` and `charge()`.
For monitors there is `t.meter.read(duration)`, the mean of a short sample. The PPK2 samples at
100 kHz and averages down to the rate you ask for. The INA219 reads at the rate you ask for, up
to its conversion rate.

A meter takes one acquisition at a time, so a monitor reading it waits while the phase samples
it. A test that needs a meter and has none gets `no_meter` (kind `test`). A meter error is
`meter_failed` (kind `station`).

## Shared equipment {#equipment}

HIL Lab learns what each station sits behind from its drivers: a `uhubctl` port, its hub and
every hub above it. Name those pieces, or add ones no driver can see, in an `equipment:` list
beside `stations:`:

```yaml
equipment:
  - id: hub:1-1.2                       # the uhubctl driver declares it; this gives it a name
    name: VL817 7-port hub, shelf 2
    label: H2                           # what's written on the hub
  - id: strip:shelf-2                   # a power strip no driver can see
    name: Shelf 2 power strip
    stations: [nrf52-a, esp32-a]        # stations plugged into it
    check: { ping: 192.168.8.40 }       # how to tell whether it works
  - id: hub:passive-1                   # a hub without power switching
    behind: strip:shelf-2
    check: { usb: "1-1.4" }
stations:
  - id: nrf52-b
    equipment: [hub:passive-1]          # behind it too
```

| Key | | |
| --- | --- | --- |
| `id` | required | `<kind>:<address>`. The `uhubctl` driver's pieces are `hub:<location>` and `hub-port:<location>#<port>`; the Shelly example's are `plug:<host>`. Your own pieces may use any kind of lower-case letters, digits and `-`, starting with a letter |
| `name`, `label` | none | Shown with the piece |
| `behind` | none | The piece this one depends on |
| `stations` | `[]` | Stations behind it, beyond those its drivers report |
| `check` | none | How to tell whether it works: see [below](#equipment-check) |

#### A check of its own {#equipment-check}

Without a `check:`, HIL Lab can't tell whether a piece only you know about works, and once it's
quarantined it stays so until you requalify it. A check names one of these:

| Key | The piece works when |
| --- | --- |
| `usb: "1-1.4"` | A USB device is at that location, such as a hub that can't switch power (Linux and macOS). `uhubctl` and `lsusb -t` show locations |
| `ping: 192.168.8.40` | The host answers a ping |
| `tcp: "192.168.8.40:80"` | The port accepts connections |
| `command: [./check-strip.sh, shelf-2]` | The command exits with status 0 within 10 seconds. There's no shell. A path that starts with `./` starts at the inventory file's folder |

It must not switch anything. HIL Lab runs it every 30 seconds (`every: 2m` changes that, 5
seconds at least), when you requalify the piece, and in `hil lab check` without a station.

Two failures in a row count as one fault, `equipment_gone`: the piece becomes `suspect`, and holds
nothing yet. A second fault quarantines it, with its stations on hold. When the check passes again,
HIL Lab requalifies the piece by itself.

The check runs on the host that has the piece, from that host's own inventory. The coordinator can
ask for it but not change it, and the dashboard and the API show its kind and result. When a
command fails, the last line it printed is shown too, so don't print secrets.

A station's own `equipment:` list adds pieces it sits behind. Ids are local to the host. Across
the lab, `hil lab equipment` shows them prefixed with the agent that serves them, such as
`bench-pi/hub:1-1.2` (`local/` for stations wired to the coordinator).
[Shared equipment](concepts.md#shared-equipment) says how faults are charged to a piece.
`hil lab check` (without a station) warns when two or more stations of one `board` all sit
behind one piece, since one fault there takes that board type out. It sees the stations the
host it runs on serves, so run it on each bench host.

## Station states

A station moves from `ready` to `leased` when a job or a person leases it, then through
`resetting` back to `ready` when the lease ends.

| State | Meaning |
| --- | --- |
| `ready` | Available for jobs |
| `leased` | Running a job, or leased by a person |
| `resetting` | Being returned to a known state after a lease ends |
| `suspect` | Failed with a station diagnosis or a failed reset; waiting for its canary |
| `quarantined` | Out of scheduling until someone requalifies it |
| `drained` | Taken out of scheduling on purpose, for maintenance |

The [station timeline](history.md#the-station-timeline) also shows two bands that aren't
states: `held`, while a station is kept for its run's next job ([lease
reuse](linux-boards.md#sharing-a-board-between-tests)), and `restoring`, while its known-good
image is written back.

When something goes wrong:

- A station diagnosis or a failed reset makes it `suspect`.
- A suspect station runs its canary as soon as it's free. If the canary passes, the station goes
  back to `ready`. If it fails, the station is `quarantined`. A station without a canary goes back
  unchecked.
- Two failed canaries in a row, or a station-diagnosis rate above
  `health.quarantine_threshold`, also quarantine it.
- A fault charged to [shared equipment](#equipment) doesn't count against the station. While
  that equipment is quarantined or drained, the station keeps its state but gets no jobs.

A canary that can't find the board, because its USB cable is out or its port is gone, doesn't
count either. The station stays `suspect`, gets no jobs, and runs its canary again every 30
seconds until the board is back.

Only the station's own faults count toward that rate: diagnoses whose scope is `board` (the
device) or `bench` (power, hub, cable, tools). A `link` fault, where the station's agent is
unreachable or stopping, counts against the agent instead, so a dropped network can't
quarantine a healthy board.

`hil lab requalify <station>` runs `health.requalify_cycles` canary cycles. All of them must
pass to return the station to `ready`.

After every job and lease, a station with a canary gets its known-good image written back
(`health.reflash_after_job`). A failed write makes the station `suspect`.

You can also take a station out of service by hand:

- `hil lab drain <station>` takes it out of scheduling (`drained`). A busy station finishes
  its job or lease first. `hil lab undrain` returns it. When several people have drained a
  station, `hil status` shows each request, and `undrain` or `requalify` ends them all. To end
  only your own, run `hil lab requalify <station> --drained-for "<reason>"` with the reason you
  gave: if somebody else's request remains, the station stays drained.
- `hil lab forget <lab>/<station>` forgets a station you've taken out of its station file,
  or whose agent no longer offers it. It leaves the station list and the report; its history
  and results stay. A station that's still in the inventory is refused.
- `hil lab lease` leases a station to a person (`leased`) until they exit, their `--for` time
  runs out, or their shell stops sending heartbeats. With `--hold`, the lease stays open for
  other commands, such as `hil lab console`, to use (see
  [working from your laptop](remote-access.md)).

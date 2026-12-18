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
| `labels` | Labels of its own, merged over the station's |
| `power`, `flash`, `console`, `gpio` | Each names a driver and its settings (see [Drivers](#drivers)). A device without `power` or `flash` gets the `none` driver for it |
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
- `gpio: "true"` if it has `gpio` lines;
- one label per instrument wired to it, named for the instrument's kind, with the instrument's id
  as its value (`meter: ppk2-a`).

### Identifying the board

A record's `dut_id` is read from the board itself when the flash driver can do that: the nRF
FICR through `nrfutil` or `nrfjprog` (with the `west` driver's `nrfutil`, `jlink` or
`nrfjprog` runner), or an ESP32's eFuse MAC. Otherwise it is the probe serial.

### Protection writes

The flash guardrails refuse images that would write debug-lock, option-byte or eFuse settings
([security](security.md)). A device can set `allow_protection_writes: true` to allow them. Only
do this for boards you are willing to lose.

### Forwarding ports

A device can set `forward` to let the person holding a lease reach some of its TCP ports from
their own machine with `hillab lab forward`:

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

Each capability names its driver and settings, as in `{ driver: west, runner: nrfutil }`. The
table lists the drivers that come with HIL Lab. Other packages can add more (see
[Writing drivers](writing-drivers.md)), and `hillab lab drivers` lists every driver installed on
a host. A driver kept in a lab's own repository can be named by its `module:Class` path until it
is packaged.

HIL Lab checks settings when the inventory loads, for the drivers installed on that host. A bad
value or a missing setting stops the inventory from loading, and the error names the station,
the driver and the setting. A setting the driver doesn't have is ignored with a warning in the
agent's log and in `hillab lab check`. That lets you keep notes such as a hub port's `label`,
and still catch typos.

| Capability | Driver | Settings |
| --- | --- | --- |
| power | `uhubctl` | `hub`, `port`, `sudo` (bool). `off_time`: seconds a port stays off before power returns, default 5. It applies within one power cycle and between one job's off and the next job's on. Shorter can leave on-board probes, such as the nRF DK's J-Link, booting in the wrong mode. `powers_console`: default true. Set it to false when the console's USB-serial bridge has its own power, like the FRDM-IMX93's debug port. The console then keeps reading through a power cycle, so the first lines of the boot aren't missed |
| power | `none` | No power control. Station teardown resets the board instead |
| flash | `west` | `runner` (`nrfutil`, `jlink`, `nrfjprog`, `pyocd`, `openocd`), `extra_args`. `serial` comes from the device |
| flash | `esptool` | `port` (see [Serial ports](#serial-ports)), `chip` (default `auto`), `baud`, `offset` (default `0x0`) |
| flash | `pyocd` | `target`. `serial` comes from the device |
| flash | `probe-rs` | Experimental: not yet run on the reference bench. Flashes J-Link, CMSIS-DAP (MCU-Link, DAPLink) and ST-Link probes through the [probe-rs](https://probe.rs) CLI. It flashes an ELF, HEX or BIN (a BIN needs `base_address`), verifies it and resets. Settings: `chip`, probe-rs's name for it from `probe-rs chip list` (`nRF52840_xxAA`, `nRF5340_xxAA`, `MCXA153`); `probe`, as `VID:PID:serial` (default: the device's `serial`, found in `probe-rs list`); `protocol`, `swd` (default) or `jtag`; `speed` in kHz; `connect_under_reset`; `base_address`; `allow_erase_all`, default false, which lets probe-rs unlock a protected chip by erasing all of it. An nRF5340 DK needs `allow_erase_all`, since it locks itself again on every reset. An image too big for the chip's memory is `bad_image`, the code's fault. Needs `probe-rs` on the bench host |
| flash | `fastboot` | Experimental: never run on a board. For Linux boards whose U-Boot speaks fastboot, such as NXP i.MX. It stops U-Boot's autoboot on the station's console, runs `fastboot <gadget>` and writes the eMMC with NXP's `uuu`. Settings: `usb`, uuu's USB path from `uuu -lsusb`, to pick the board; `gadget`, U-Boot's USB controller (default 0); `mmc` (default 0); `bootloader` (default false), which also writes `imx-boot` to the eMMC's `boot0` and boots from it, and a broken U-Boot then needs serial download by hand; `timeout` (default 900); `device_timeout` (default 30); `uuu`, the tool's path (default `uuu`). Needs `uuu` and its udev rule (`uuu -udev`) |
| flash | `recovery` | For Linux boards whose U-Boot has no USB. It stops U-Boot on the station's console, starts the recovery Linux (`hillab-recovery`, see `examples/yocto-qemu`) from the eMMC's last blocks, writes the disk image over SSH on its USB network link, then checks the `.bmap`'s ranges. Settings: `usb`, the bench host's USB path of the board's device port, such as `1-1.2`; `recovery_block`, the first 512-byte block of the recovery FIT on the eMMC (images that would reach it are refused); `recovery_blocks`, the blocks U-Boot reads (default `0x30000`); `mmc` (default 0); `device` (default `/dev/mmcblk0`); `timeout` (default 900). Needs `ssh` |
| flash | `none` | No flashing. Any attempt to flash or erase is refused as not supported |
| console | `serial` | `port` (see [Serial ports](#serial-ports)), `baud` (default 115200), `dtr` and `rts` (bool: the levels those lines are set to when the port opens; set both to false to keep an ESP32 board's auto-reset circuit quiet) |
| console | `rtt` | Experimental: run on the reference bench's nRF52840 DK only. SEGGER RTT through the board's debug probe, using pyOCD, for firmware whose console is RTT (in Zephyr, `-S rtt-console` with `CONFIG_UART_CONSOLE=n`). Settings: `target`, pyOCD's name for it (`nrf52840`, `mcxa153`); `probe`, pyOCD's unique id (default: the device's `serial`, without leading zeros for a J-Link); `channel` (default 0); `frequency`, the SWD clock in Hz. It finds the control block by scanning RAM and attaches again after every flash, reset and power cycle. Output written before it attaches stays in the channel's buffer. It lets go of the probe while the board is off and while a flash driver on the same probe runs. J-Link probes need SEGGER's J-Link software, which pyOCD reaches through `pylink-square` (pyOCD installs it) |
| gpio | `gpiod` | `chip` (default `gpiochip0`), `lines` (see [GPIO](#gpio)). Linux only, libgpiod v2; `hillab[hardware]` installs the bindings. The user needs access to `/dev/gpiochip*`, which on Raspberry Pi OS means the `gpio` group |
| meter (instrument) | `ppk2` | Experimental: never run on a PPK2. `port` (default: the first PPK2; `usb:<serial>` works). `mode`: `ampere` (default), in series with the board's supply, or `source`, where the PPK2 powers the board. `voltage`: the source voltage, and the VDD level in ampere mode (default `3.0V`). Needs `ppk2-api` (`hillab[hardware]`) |
| meter (instrument) | `ina219` | `shunt` in ohms, default 0.1, which is the module's own and too coarse for sleep currents (see the [bench guide](bench-guide.md)). `bus`, the I2C bus number (default 1). `address` (default `0x40`). `range` across the shunt: `40mV`, `80mV`, `160mV` or `320mV` (default `40mV`). `average`, conversions per reading, 1 to 128 (default 1, at most about 1.9 kHz). `offset`, a current subtracted from every reading, such as `3uA`: the chip's zero error, read with the board unpowered. Linux only; needs `smbus2` (`hillab[hardware]`) |
| any | `fake` | A scriptable fake for tests (see `station/drivers/fake.py`): `board`, `state_dir`. For gpio, `lines`, `echo` (`{out_line: in_line}`, where the "firmware" copies one line to the other) and `echo_delay`. For a meter, it reads the board state's `current` (or `currents`, keyed by a substring of the image), 0 while the board is off, plus `noise` |

`hillab lab show` and `hillab lab check` name any experimental driver a station uses, and every
attempt that opens one records it.

## Serial ports

A `port` for a serial console or `esptool` can take any of these forms:

| Form | Example | Notes |
| --- | --- | --- |
| `usb:<serial number>` | `usb:000683612121` | Works on any OS. The USB device's serial number (a J-Link's is printed on it and shown by `nrfutil device list`). It is resolved to the current device name every time the port is opened, so it survives re-enumeration |
| `usb:<serial number>#<n>` | `usb:001050012345#1` | For a device with several serial ports, such as the three on an nRF5340 DK's J-Link: the `n`th, counting from 0, in interface order |
| A path | `/dev/serial/by-id/usb-SEGGER_J-Link_000683612121-if00` | Linux by-id names are stable too. macOS has no `/dev/serial/by-id`, and its `/dev/cu.usbmodem...` names depend on the USB port |
| A pyserial URL | `socket://bench:4000`, `rfc2217://bench:4000` | A console on the network |

Because `usb:` works the same on Linux and macOS, one inventory can move between hosts.
`hillab lab check` shows what each port resolved to.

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

## Station states

A station moves through `ready`, `leased`, `resetting` and back to `ready` as it runs jobs.

When something goes wrong:

- A station diagnosis or a failed reset makes it `suspect`.
- A suspect station runs its canary as soon as it's free. If the canary passes, the station goes
  back to `ready`. If it fails, the station is `quarantined`.
- Two failed canaries in a row, or a station-diagnosis rate above
  `health.quarantine_threshold`, also quarantine it.

Only the station's own faults count toward that rate: diagnoses whose scope is `board` (the
device) or `bench` (power, hub, cable, tools). A `link` fault, where the station's agent is
unreachable or stopping, counts against the agent instead, so a dropped network can't
quarantine a healthy board.

`hillab lab requalify <station>` runs `health.requalify_cycles` canary cycles. All of them must
pass to return the station to `ready`.

After every job and lease, a station with a canary is reflashed with it
(`health.reflash_after_job`). A failed reflash makes the station `suspect`.

You can also take a station out of service by hand:

- `hillab lab drain <station>` takes it out of scheduling (`drained`). A busy station finishes
  its job or lease first. `hillab lab undrain` returns it.
- `hillab lab lease` holds a station for a person (`leased`) until they exit, their `--for` time
  runs out, or their shell stops sending heartbeats.

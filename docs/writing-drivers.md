---
description: Write a driver that lets HIL Lab use another bench device, such as a power switch, debug probe, console or meter.
---

# Writing drivers

A driver lets HIL Lab use one capability of a bench device: power, a console, flashing, GPIO
lines, a meter, or some other instrument. HIL Lab's own drivers are found the same way as other
packages' drivers, so you can add one for your bench without changing HIL Lab.

A complete, packaged example is
[`examples/driver-shelly`](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly),
which drives a Shelly smart plug as a power switch and a meter.

## Before you write one

Check the [drivers that come with HIL Lab](inventory-format.md#drivers) first. `hil lab drivers`
(`hil` is an alias for `hillab`) lists every driver installed on a host.

A test can also talk to an instrument itself, from its own Python code. Write a driver when the
station should own the device: then `hil lab check` checks it, its failures carry a diagnosis
that blames the lab, and a test on a remote station reaches it through the agent.

## An example: a relay that switches power

This driver turns a board's power on and off through a relay:

```python
from hillab.placement import Requirement
from hillab.station.drivers.base import ActionLog, DriverError


class RelayPower:
    slot = "power"
    name = "relay"
    maturity = "experimental"  # "proven" once it has run on your bench
    experimental_because = "not yet run on a relay board"
    diagnoses = {"relay_unreachable": ("power_failed", "station")}

    def __init__(
        self, port: str, channel: int, off_time: float = 2.0, actions: ActionLog | None = None
    ):
        self.port, self.channel, self.off_time = port, channel, off_time
        self.actions = actions or ActionLog()

    @classmethod
    def requires(cls, settings: dict) -> list[Requirement]:
        return [Requirement("access", "serial", by="relay")]

    def on(self) -> None:
        with self.actions.track(self.name, "on", f"channel {self.channel}"):
            ...  # raise DriverError("...", code="relay_unreachable") when it doesn't answer

    def off(self) -> None: ...
    def cycle(self) -> None: ...

    def self_check(self) -> list[tuple[bool, str]]:
        return [(True, f"relay on {self.port}, channel {self.channel}")]
```

Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."hillab.drivers"]
"power.relay" = "my_bench_drivers:RelayPower"
```

Then name it in the inventory under its slot, with its settings:

```yaml
power: { driver: relay, port: /dev/ttyACM0, channel: 3 }
```

The rest of this page explains each part.

## The driver class

HIL Lab reads these attributes from the class:

| Attribute | What it says |
| --- | --- |
| `slot` | Which kind of capability it is: `power`, `flash`, `console`, `gpio`, `meter` or `instrument` (see [Slots](#slots)) |
| `name` | The name the inventory uses under the slot, as in `power: { driver: relay, ... }`. With `slot`, the same as its entry point's name |
| `maturity` | `proven` or `experimental` (the default), with the reason in `experimental_because` (see [Maturity](#maturity)) |
| `diagnoses` | Optional. Whose fault each of its error codes is (see [Errors and blame](#errors-and-blame)) |
| `Settings` | Optional. A pydantic model of its settings, instead of its constructor's arguments (see [Settings](#settings)) |
| `api` | Optional. The driver API version the class was written for, 1 if it doesn't say (see [the API version](extending.md#the-api-version)) |
| `usb_ids` | Optional. The USB devices it recognizes, for `hil init` (see [USB devices](#usb-devices)) |
| `remote` | Optional, for an `instrument`. The methods a coordinator may call through an agent (see [Drivers behind an agent](#drivers-behind-an-agent)) |

A class registered under a name that doesn't match its `slot` and `name`, one that asks for an
API version this HIL Lab doesn't support, or one that gives one of HIL Lab's own error codes a
different meaning doesn't load. The log and `hil extensions` say why.

HIL Lab makes an instance for each device that names the driver, passing the device's settings
to the constructor.

### Arguments HIL Lab passes

Besides the settings, HIL Lab passes these arguments, but only to a constructor that names them:

| Argument | What it is |
| --- | --- |
| `actions` | The action log every attempt keeps. Track each operation in it |
| `exec_` | Runs a tool and returns its output. Tests replace it |
| `log_path` | A console's log file |
| `serial` | The device's serial number |

### Maturity

`maturity` is `proven` or `experimental`, and the default is `experimental`. Give the reason in
`experimental_because`. `hil lab show` and `hil lab check` name experimental drivers, and
every attempt that opens one records it. Mark a driver `proven` once it has run on real hardware.

### Optional methods

- `requires(settings)`, a classmethod, says what the host must have: a tool on `PATH`, device
  access (`serial`, `usb`, `probe`, `gpio`), or an OS. The scheduler uses it to place jobs, and
  `hil lab check` reports anything missing.
- `self_check()` runs in `hil lab check`. It returns a list of `(ok, message)` pairs.
- A flash driver can have a classmethod `files(files)` that returns the image files it reads,
  so a remote flash uploads only those.
- A console driver can have `describe()`, which returns one line for `hil lab console` to show when
  it opens, such as the driver and its port. The default is the driver's `name`. Anyone who may
  lease the station sees it, so leave out passwords.
- A console driver can have a classmethod `candidates(device, local)` for `hil lab identify`. It
  returns the settings of each console the driver could open for the board, as a list of dicts.
  `device` is the board's inventory entry, and `local` lists the serial ports the board may have.
  Opening one must send nothing to the board.
- A flash or console driver can have `shell_transport()`, which returns its own way to a Linux
  board's shell for `dut.shell`, such as adb or telnet. The object needs a `via` name and three
  methods: `run(command, timeout_s)` returning `hillab.station.linux.Result(rc, output)`,
  `put(local, remote, timeout_s)` and `get(remote, timeout_s)` returning bytes. Raise
  `hillab.station.linux.ShellError` when the link stops answering. Return `None` when the
  board has no such link, and HIL Lab falls back to SSH or the console. The flash driver's
  transport comes before the console driver's.

### USB devices

`usb_ids` lists the USB devices the driver recognizes, so `hil init` can find them. Each
entry is `(vendor, product, family)`, with the IDs as four hex digits:

```python
class MyProbeFlash:
    slot = "flash"
    name = "myprobe"
    usb_ids = (
        ("1fc9", "0143", None),  # one product: NXP's MCU-Link
        ("1fc9", None, None),  # any other product of this vendor
    )
```

- `product` is `None` to match any product of the vendor. An entry with the product wins over
  one without.
- `family` is the board family `hil init` writes a station for, `nrf` or `esp32`. Use
  `None` for any other device.
- Each entry that names a product also goes into the udev rule `hil init` prints, so the
  `dialout` group can open the device. An entry for a whole vendor doesn't, because that would
  open too much.

Leave `usb_ids` out for a device that isn't on USB. The Shelly plug, for example, is on the
network, so its drivers have none.

## Slots

Each driver fills one slot. The slot decides which methods HIL Lab calls on the driver, where it
goes in the inventory, and how a test reaches it. The slots are defined in
`hillab.station.drivers.slots`.

| Slot | Methods | Inventory | Reached in a test as |
| --- | --- | --- | --- |
| `power` | `on()`, `off()`, `cycle()` | a device's `power:` | `dut.power` |
| `flash` | `flash(image)`, `erase()`, `reset()`, `device_id()` | a device's `flash:` | `dut.flash(...)`, `dut.reset()` |
| `console` | a `Console` subclass: `_open()`, `_close()`, `_write(data)`, and `_feed(bytes)` for what arrives | a device's `console:` | `dut.console` |
| `gpio` | `set(name, value) -> time`, `get(name)`, `wait_edge(name, edge, timeout, after) -> time` | a device's `gpio:` | `dut.gpio` |
| `meter` | `read(duration) -> amperes`, `sample(rate, duration) -> Series` | an instrument, `kind: meter` | `dut.meter`, `dut.instruments["id"]` |
| `instrument` | whatever it offers | an instrument, `kind: instrument` | `dut.instruments["id"]` |

`instrument` is for anything else on a bench, such as a temperature probe, a relay board or a
signal generator. It has no fixed methods. A test calls whatever methods the driver has.

The slots are fixed: a package can't add one. A device that fits none of the others is an
`instrument`.

## Settings

A driver's settings are its constructor's keyword arguments. They come from the inventory, not
the plan. When an inventory loads, HIL Lab checks its settings against them:

- A bad value or a missing setting stops the inventory from loading, and the error names the
  station, the driver and the setting.
- A setting the driver doesn't have is ignored with a warning.

For a richer schema, give the class a `Settings` pydantic model instead. Give that model
`model_config = ConfigDict(extra="forbid")` to keep the warning for unknown settings. Without it,
an unknown setting reaches the constructor and the driver fails to open with `bad_config`.

## Errors and blame

When something goes wrong, raise `DriverError(message, code=...)` with a stable code. The code
decides whose fault the failure is:

- `station` means the lab's fault. The job is retried on a sibling board, and the failure
  doesn't turn the run red.
- `code` means the firmware under test is at fault, and the attempt is `failed`.
- `test` means the test or its setup is wrong. Like `station`, it makes the attempt `broken`.
- `info` is a note. It doesn't change the attempt's status.

HIL Lab's own codes, such as `device_gone`, `power_failed` and `flash_failed`, keep their
meaning. A code of your own counts as the station's fault unless the class's `diagnoses` says
otherwise:

```python
diagnoses = {
    "relay_unreachable": ("power_failed", "station"),  # retry elsewhere
    "relay_wrong_channel": ("bad_config", "test"),  # the inventory is wrong
}
```

A driver that gives one of HIL Lab's own codes a different meaning doesn't load.

## Shared equipment

If your driver goes through something other stations share, such as a networked relay board, a
power strip or a USB hub, it can say so, and then HIL Lab can blame that equipment instead of
the board (see [shared equipment](concepts.md#shared-equipment)). All three hooks are optional
static methods that receive the station's settings for the driver:

```python
from hillab.station.drivers.base import DriverError, EquipmentRef


class RelayPower:
    @staticmethod
    def equipment(settings):
        """What this station sits behind; `behind` links them into a chain."""
        return [EquipmentRef("relay", settings["host"], name="Relay board")]

    @staticmethod
    def equipment_check(piece_id, settings):
        """Is the piece working? Must not switch anything. Returns (ok, message)."""
        return _ping(settings["host"]), "answers on port 80"

    @staticmethod
    def equipment_seen(piece_id, settings):
        """A value that changes when the piece restarts or is replugged, None when it's gone,
        or "" when the driver can't tell. A change returns a quarantined piece by itself."""
        return _started_at(settings["host"])  # from the uptime it reports

    def cycle(self):
        try:
            self._switch(...)
        except TimeoutError as e:
            raise DriverError(
                "the relay board didn't answer", code="power_failed", equipment=f"relay:{self.host}"
            ) from e
```

`EquipmentRef(kind, address, behind=None, name=None)` has the id `kind:address`; `behind` is
the id of the piece it depends on. Passing `equipment=` to a `DriverError` names the piece at
fault, using the same id.

HIL Lab calls `equipment_seen` in the background, every 15 seconds, for everything but hubs, so
it may take a few seconds to answer. The piece counts as gone when two calls in a row return
`None`. That's a fault (`equipment_gone`), so return `None` only when the piece really didn't
answer, and `""` for anything else, such as a refused password.

Return a value that stays the same until the piece restarts. A USB hub gets a new bus address when
it's replugged, but a network device keeps its host name and serial number. For one that reports its
uptime, use the time it started, and allow for the few seconds that varies between answers. With a
value that never changes, HIL Lab notices only a restart long enough for the piece to count as gone.

Leave `equipment=` out when you can't tell the piece from the board: HIL Lab
still charges a piece when stations behind it fail the same way at about the same time.

### Is the board switched on?

A power driver can also say whether the board's power is on right now, without switching
anything. HIL Lab's idle board check uses it: while a station is idle, a board that should be
on USB and isn't makes the station `suspect`. Without this hook, a station whose power driver
lacks it isn't checked at all, since a board HIL Lab switched off after a job is meant to be off
USB:

```python
class RelayPower:
    @staticmethod
    def powered(settings):
        """True when the board is powered, False when it's off, None when you can't tell."""
        return _read_relay(settings["host"], settings["channel"])
```

Read the state cheaply: it's called every few seconds for each idle station. `uhubctl` reads the
port's `disable` file in sysfs rather than asking the hub.

## Drivers behind an agent

For a remote station, the agent opens the driver next to the board, and the coordinator calls
it through one generic call. Arguments and results cross the network as JSON, so keep them to
numbers, strings, lists and dicts. A meter's `sample()` returns a `Series`, which has its own
encoding.

For a plain `instrument`, the methods a coordinator may call are listed in its `remote`
attribute. Without one, its public methods are callable.

```python
class Thermometer:
    slot = "instrument"
    name = "thermometer"
    remote = ("read",)  # what a coordinator may call; anything else is refused

    def read(self) -> float: ...
```

An error keeps its code and its diagnosis on the way back, even when the coordinator doesn't
have the driver installed.

## Packaging

Register each driver in the `hillab.drivers` entry-point group as `<slot>.<name>`:

```toml
[project.entry-points."hillab.drivers"]
"power.relay" = "my_bench_drivers:RelayPower"
"instrument.thermometer" = "my_bench_drivers:Thermometer"
```

Install the package into HIL Lab's own environment wherever the station is served, as
[install](install.md#packages-your-tests-and-extensions-use) describes. For a remote station
that is the agent's host, and the coordinator doesn't need it. For a station the coordinator
serves itself, install it on the coordinator. Then check it:

```sh
hil extensions            # lists it, with its package, version and API version
hil lab check             # opens it on every station that uses it
```

Restart the agent after installing, so it reports the new drivers. A station that names a
driver its agent doesn't have isn't given jobs, and the reason names the driver.

Before you package a driver, a lab's own repository can refer to it by its path:
`power: { driver: "my_lab.relay:RelayPower", port: ... }`.

## Testing a driver

Where you can, test against a simulated device. The Shelly package, for example, runs a small
HTTP server that answers like the plug, and its tests switch it and read it through the drivers.

A driver's tests can use these from HIL Lab:

- `hillab.station.drivers.registry.lookup(slot, name)` returns your class once the package is
  installed, so a test can check that it registers.
- `hillab.testkit.diagnosers.diagnose_exception(error, "setup", "setup", False)` turns a
  `DriverError` into the diagnosis HIL Lab would record, so you can check whose fault each code
  is.
- `hillab.station.inventory.Inventory.load(path)` and `hillab.station.handle.open_station()`
  open a station from a test inventory the way an attempt does. Call the driver through the
  handle (`h.dut.power.cycle()`) and close it afterwards.

On a remote station, arguments and results cross the network as JSON, so check that what your
methods take and return survives `json.dumps` (a meter's `Series` has its own encoding). To try
the whole path through an agent, serve a test inventory with `hil agent` (see
[remote stations and workers](remote-agent.md)) and run `hil lab check` on the coordinator.
It opens each station through its agent and runs your `self_check()`.

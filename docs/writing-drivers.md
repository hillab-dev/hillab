# Writing drivers

A driver gives Jigworks one capability of a bench device: power, a console, flashing, GPIO
lines, a meter, or any other instrument. Jigworks's own drivers and other packages' are found
the same way, so you can add one for your bench without changing Jigworks
([decision 0021](decisions/0021-open-drivers.md)). The worked example is
[`examples/driver-shelly`](https://github.com/jigworks-dev/jigworks/tree/main/examples/driver-shelly),
a smart plug's power and meter in a package of their own.

## Slots

Each driver fills one **slot**. The slot says what Jigworks calls on it
(`jigworks.station.drivers.slots`):

| Slot | Methods | Inventory | Reached in a test as |
| --- | --- | --- | --- |
| `power` | `on()`, `off()`, `cycle()` | a device's `power:` | `dut.power` |
| `flash` | `flash(image)`, `erase()`, `reset()`, `device_id()` | a device's `flash:` | `dut.flash(...)`, `dut.reset()` |
| `console` | a `Console` subclass: `_open()`, `_close()`, `_write(data)`, and `_feed(bytes)` for what arrives | a device's `console:` | `dut.console` |
| `gpio` | `set(name, value) -> time`, `get(name)`, `wait_edge(name, edge, timeout, after) -> time` | a device's `gpio:` | `dut.gpio` |
| `meter` | `read(duration) -> amperes`, `sample(rate, duration) -> Series` | an instrument, `kind: meter` | `dut.meter`, `dut.instruments["id"]` |
| `instrument` | whatever it offers | an instrument, `kind: instrument` | `dut.instruments["id"]` |

`instrument` is anything else on a bench (a temperature probe, a relay board, a signal
generator): it has no fixed methods, and a test calls what its driver has.

## A driver class

```python
from jigworks.placement import Requirement
from jigworks.station.drivers.base import ActionLog, DriverError


class RelayPower:
    slot = "power"
    name = "relay"
    maturity = "experimental"  # "proven" once it has run on your bench
    experimental_because = "not yet run on a relay board"
    diagnoses = {"relay_unreachable": ("power_failed", "station")}

    def __init__(self, port: str, channel: int, off_time: float = 2.0, actions: ActionLog = None):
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

* **`slot` and `name`** say what it is. The inventory names it by `name` under the slot:
  `power: { driver: relay, port: /dev/ttyACM0, channel: 3 }`.
* **Settings are the constructor's keyword arguments.** Jigworks checks an inventory's settings
  against them when it loads: a bad value or a missing setting stops it loading, with the
  station, driver and setting named; a setting the driver doesn't have is ignored with a
  warning. For a richer schema, give the class a `Settings` pydantic model instead; give it
  `model_config = ConfigDict(extra="forbid")` to keep that warning, or an unknown setting
  reaches the constructor and the driver fails to open (`bad_config`).
* **What Jigworks passes besides settings:** `actions` (the action log every attempt keeps;
  track each operation in it), `exec_` (runs a tool and returns its output; tests replace it),
  `log_path` (a console's log file) and `serial` (the device's serial number), each only if the
  constructor names it.
* **`maturity`** is `proven` or `experimental` (the default). An experimental driver is named in
  `lab show` and `lab check`, and every attempt that opens one records it.
* **`requires(settings)`** (optional) says what the host must have: a tool on `PATH`, device
  access (`serial`, `usb`, `probe`, `gpio`), an OS. Scheduling uses it to place jobs, and
  `lab check` reports what's missing.
* **`self_check()`** (optional) runs in `jigworks lab check`.
* A flash driver may have a classmethod **`files(files)`** returning the image files it reads,
  so a remote flash uploads only those.

## Errors and diagnoses

Raise `DriverError(message, code=...)` with a stable code. The code decides whether a failure is
the lab's (`station`: the job is retried on a sibling board and the run doesn't turn red), the
code's, or the test's. Jigworks's own codes (`device_gone`, `power_failed`, `flash_failed`, ...)
mean what they mean; a code of your own is the station's fault unless `diagnoses` says
otherwise:

```python
diagnoses = {
    "relay_unreachable": ("power_failed", "station"),  # retry elsewhere
    "relay_wrong_channel": ("bad_config", "test"),  # the inventory is wrong
}
```

The kind is `station`, `code`, `test` or `info`. A driver that gives one of Jigworks's own codes
another meaning doesn't load.

## Packaging

Register each driver in the `jigworks.drivers` entry-point group as `<slot>.<name>`:

```toml
[project.entry-points."jigworks.drivers"]
"power.relay" = "my_bench_drivers:RelayPower"
"instrument.thermometer" = "my_bench_drivers:Thermometer"
```

Install the package where the station is served: on the agent's host for a remote station
(the coordinator doesn't need it), or on the coordinator for a station it serves itself. Then:

```sh
jigworks lab drivers        # lists it, with its package and version
jigworks lab check          # opens it on every station that uses it
```

Restart the agent after installing, so it reports the new drivers. A station naming a driver
its agent doesn't have isn't given jobs, and the reason names the driver.

Before packaging, a driver in your lab's repository can be named by its path:
`power: { driver: "my_lab.relay:RelayPower", port: ... }`.

## Through an agent

For a remote station, the agent opens the driver beside the board and the coordinator calls it
through one generic call. Arguments and results cross as JSON, so keep them to numbers, strings,
lists and dicts. A meter's `sample()` returns a `Series`, which crosses in its own form. A plain
`instrument`'s callable methods are its `remote` attribute, if it has one, or else its public
methods:

```python
class Thermometer:
    slot = "instrument"
    name = "thermometer"
    remote = ("read",)  # what a coordinator may call; anything else is refused

    def read(self) -> float: ...
```

An error keeps its code and its diagnosis on the way back, even when the coordinator doesn't
have the driver installed.

## Testing

Test against a simulated device where you can: the Shelly package runs a small HTTP server
that answers like the plug. To check a station end to end, give the station your driver in a
test inventory and open it with `jigworks.station.handle.open_station`. Jigworks's own test
helper `tests.helpers.agent.loopback_agent` runs an agent in the test's process, so the same
test can go through the generic call. The Shelly package's tests do all three.

# Instruments and measurement

A bench can measure a board as well as run it. A current meter in series with the board's supply
gives its idle current. GPIO lines from the bench host to the board let a test press a button
and time the LED that answers. Below: which instrument fits which job, what each needs from the
bench host, how to wire and declare it, how a test reads it and how far to trust the numbers.

## Which instrument for which job

The State column says Proven where a run on real hardware exists and Experimental where it
doesn't. [Platform support](platform-support.md) calls these Verified and Implemented.

| Job | Instrument | State |
| --- | --- | --- |
| Idle and sleep current, down to a few microamps | INA219 module on the bench host's I2C bus, `driver: ina219`, with its shunt swapped for 10 ohm | Proven on a Raspberry Pi |
| Current at up to 100 kHz | Nordic PPK2, `driver: ppk2` | Experimental. It has never run on a PPK2 |
| Whether a board draws power at all, and what a power cycle does | A Shelly smart plug, `meter.shelly` from the `driver-shelly` example package | Proven on a Shelly Plug US Gen4. Mains level: it can't see sleep currents |
| Pressing a button, reading an LED or another board output, timing the response | Bench-host GPIO lines, `driver: gpiod` | Proven on a Raspberry Pi |
| Trying a test with no hardware | `driver: fake`, for meters and GPIO | For HIL Lab's own tests and for trying plans |

For sleep currents on a budget, use the INA219. Until someone runs the PPK2 driver on a real
PPK2, its numbers are unchecked.

The Shelly plug measures the current the plug's socket delivers at mains voltage, and updates
about twice a second. A board's USB supply draws little there, so use it to learn that a board is
drawing power and whether a power cycle took effect, not to gate a sleep current. The same
package also switches the plug as the board's power. See
[Writing drivers](writing-drivers.md) and
[`examples/driver-shelly`](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly).

Other instruments, such as a temperature probe or a relay board, are `kind: instrument` and
come from driver packages ([Writing drivers](writing-drivers.md)).

## Which host can run them

An instrument sits on a bench host, and its driver runs there: on the agent, if the station is
remote. The coordinator and the worker don't need it.

| Driver | Linux | macOS | Windows |
| --- | --- | --- | --- |
| `gpiod` (GPIO) | Yes, through libgpiod v2. Proven on a Raspberry Pi | No. The `gpiod` package installs on Linux only | No. Same reason |
| `ina219` (I2C) | Yes, through `smbus2`. Proven on a Raspberry Pi | No. `smbus2` installs on Linux only | No. Same reason |
| `ppk2` | Not run on a PPK2 yet | Unknown | Unknown |
| Shelly plug | Pure Python, needs only the network | Same | Same |
| `fake` | Yes | Yes | Yes |

`hillab[hardware]` brings esptool, pyOCD and `ppk2-api` on every OS, and `gpiod` and `smbus2` on
Linux only. A bench host that needs GPIO lines or an INA219 is a Linux host: a Raspberry Pi, or
any machine with a GPIO chip or an I2C bus.

Not yet verified: nobody has run a PPK2 from macOS or Windows, and `ppk2-api` has no platform marker.

The Shelly plug's drivers are pure Python. The [Windows page](windows.md) lists switching a
board's power and reading its current through the plug among the things tested on a Windows
agent. The driver package still labels itself experimental, so treat it as such everywhere.

## Wiring

The wiring below is for a Raspberry Pi bench host and an nRF52840 DK, the combination the
reference bench runs. Other boards need their own documentation.

### A current meter

Idle-current tests, such as the demo's `tests/hil/test_power.py`, need a meter in series with
the board's supply. A Nordic PPK2 (`driver: ppk2`) is experimental; set it up as the
[inventory format](inventory-format.md#ppk2) describes. An INA219 module on the bench host's I2C
bus is the cheap alternative (`driver: ina219`), but it needs two changes.

First, swap the shunt. The INA219 measures the voltage across its shunt resistor in 10 µV steps.
Modules ship with a 0.1 Ω shunt (marked `R100`), which gives 100 µA steps and can't see sleep
currents. Replace it with 10 Ω, which gives 1 µA steps up to 4 mA on the 40 mV range, and set
`shunt: 10` in the inventory. When the board draws more (boot, radio), the reading clips at the
top of the range and the shunt drops more voltage (150 mV at 15 mA). The nRF52840 tolerates
this.

Second, enable I2C on the host. On Raspberry Pi OS, run `sudo raspi-config nonint do_i2c 0` and
check that `/dev/i2c-1` exists. The user running HIL Lab must be in the `i2c` group.

#### Wire it to an nRF52840 DK

Check the "Current measurement" section of the DK user guide for your board revision.

1. Cut SB40, the solder bridge that shorts P22. P22 is the nRF `VDD` current-measurement header
   (P23 is `VDDH`). With the board unplugged, score the thin track between the bridge's pads.
   Check the cut from P22's pins, not the pads. Powered, with nothing on P22, you should read
   about 3 V across them, and the nRF won't boot. If you read 0 V, the track still conducts.
2. Find the supply side. Measure each P22 pin to ground. The one at about 3 V goes to `VIN+`,
   the other to `VIN-`. Getting it backwards does no harm; the meter just reads negative.
3. Wire the chip side. `VCC`, `GND`, `SDA` and `SCL` go to the Pi's pins 1 (3.3 V), 6,
   3 (GPIO2) and 5 (GPIO3). These modules print labels above and below alternate pins, so SDA
   and SCL are easy to swap. If `i2cdetect -y 1` (from `i2c-tools`) shows nothing at `40`,
   check that first. The DK and the module already share ground through the DK's USB cable.
4. Set the switches: SW9 (nRF power source) on `VDD`, SW10 off, SW6 on `DEFAULT`. `nRF ONLY`
   gives the lowest readings, but it switches off the on-board debugger, so nothing can flash
   the board or read its console.

With SB40 cut, the nRF gets no power unless something bridges P22: the meter or a jumper.

#### Zero the meter

The INA219's zero error is up to 100 µV across the shunt, which is 10 µA at 10 Ω. That's a lot
against a sleep-current limit. Read the meter with the board's hub port off, where it should
read 0, and put that reading in `offset`. HIL Lab subtracts it from every sample.

```yaml
    instruments:
      - { id: ina-a, kind: meter, driver: ina219, wired_to: dut, shunt: 10, offset: 3uA }
```

`hil lab check` (`hil` is an alias for `hillab`) reads the chip back and reports its resolution,
range and offset.

### A button and an LED

The demo's `response` test (`tests/hil/test_response.py`) presses a board's button from the
bench host and times its LED. It needs two wires from the host's GPIO header. On an nRF52840 DK
and a Raspberry Pi:

| Pi | DK | |
| --- | --- | --- |
| pin 11 (GPIO17) | P0.11 (button 1) | open-drain: the Pi pulls it low, the nRF's pull-up raises it |
| pin 13 (GPIO27) | P0.13 (LED 1) | the nRF drives it, low when lit |

The DK's USB cable already joins the grounds. Add the lines to the station's device:

```yaml
        gpio:
          driver: gpiod
          chip: gpiochip0
          lines:
            button: { line: 17, direction: out, active_low: true, drive: open_drain }
            led:    { line: 27, direction: in, active_low: true }
```

The user running HIL Lab must be in the `gpio` group. While a job holds the lines, `gpioinfo`
(from `gpiod`) shows them as `hillab`.

The DK's headers also carry P1.11 and P1.13, which are easy to mistake for P0.11 and P0.13.
Wires on those pins, or one row off on the Pi, make the test fail with `no both edge on led`.

To check the wiring, run `button_echo on` on the board's console, then read both Pi lines with
the Pi's pull-down: `gpioget -b pull-down -c gpiochip0 17 27` (libgpiod 2). Both lines read
`active` when the wiring is right, because the nRF's pull-up holds the button line high and the
nRF drives the LED line high while LED 1 is off. A line that reads `inactive` isn't on that pin.
If the two wires are swapped, swap the two `line:` numbers rather than the wires.

## Declare them in the inventory

Meters are station `instruments:`, each wired to one device. GPIO lines belong to a device. The
[inventory format](inventory-format.md#instruments) has every setting.

```yaml
stations:
  - id: bench-a
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        gpio:
          driver: gpiod
          chip: gpiochip0
          lines:
            button: { line: 17, direction: out, active_low: true, drive: open_drain }
            led:    { line: 27, direction: in, active_low: true }
    instruments:
      - { id: ina-a, kind: meter, driver: ina219, wired_to: dut, shunt: 10, offset: 3uA }
```

* `wired_to` names the device the instrument measures. The default is the `dut`.
* An instrument's kind becomes a label on the device it measures (`meter: ina-a`), and a device
  with `gpio` lines gets `gpio: "true"`. Plans select on those labels.
* `ina219` takes `shunt`, `bus`, `address`, `range`, `average` and `offset`. `ppk2` takes `port`,
  `mode` (`ampere`, in series with the board's supply, or `source`, where the PPK2 powers the
  board) and `voltage`. A GPIO line takes `line`, `direction`, `bias`, `initial`, `drive` and
  `active_low`. The [inventory format](inventory-format.md#drivers) says what each means.
* `hil lab check` self-checks each instrument. For an INA219 it reports the shunt, the step
  size, the full-scale current and the offset, and it notes when steps are too coarse for sleep
  currents.
* GPIO lines are requested for the length of a job and released afterwards.

## Require them in the plan

A test that needs a meter or GPIO lines says so in its variant's `requires`, like any other
hardware ([selectors](plan-format.md#selectors)). The demo's plan carries these two tests as
comments, to enable on a bench that has the instruments:

```yaml
tests:
  - id: power
    build: app
    runner: pytest
    entry: tests/hil/test_power.py
    timeout: 3m
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk, meter: true } }
    limits:
      idle_current: { max: 30uA, marginal_max: 22uA }

  - id: response
    build: app
    runner: pytest
    entry: tests/hil/test_response.py
    timeout: 3m
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk, gpio: true } }
    limits:
      button_to_led_max: { max: 10ms, marginal_max: 1ms }
```

`meter: true` matches any meter, and `meter: ina-a` requires that one. `limits` in the plan
override the limits a test sets in code, so review sees them in one place
([tests](plan-format.md#tests)). A test that needs a meter and has none gets `no_meter`.

## Read them in a test

The test kit reaches the meter as `hillab.meter` (`t.meter`) and GPIO as `dut.gpio`
(`t.dut.gpio`). Both run next to the board, on the agent if the station is remote, so the
network doesn't blur the numbers.

```python
def test_idle_current(booted, hillab, measure):
    booted.console.send(b"idle 4\r\n")
    booted.console.expect("idle 4s", timeout="2s")
    hillab.sleep(0.5)  # let the console go quiet
    series = hillab.meter.sample(rate="1kHz", duration="2s")  # attached as meter-1.csv
    measure("idle_current", series.mean(), "uA")
    measure("idle_p99", series.p99(), "uA")
```

`meter.sample(rate, duration)` returns a `Series` of currents in amperes, with `mean()`, `p99()`,
`max()`, `min()`, `percentile(q)` and `charge()`. Each call attaches its samples to the test as
`meter-<n>.csv`, and the record's
[`series_started_at`](record-format.md#phases) says when the series began, so you can set it beside
the logs after the run. On a remote station, `agent-actions.log` is on the same clock. Console lines can arrive
late, so match those only roughly. `meter.read(duration)` returns the mean of a short sample, for monitors. A meter
does one acquisition at a time, so a monitor that reads it waits while a phase samples it:
monitor the meter in a phase that doesn't sample it. A sample may hold at most 10 million
readings, and its rate is capped by the meter: 100 kHz for a PPK2, about 1.9 kHz for an INA219
with `average: 1`, and 2 Hz for the Shelly plug.

GPIO:

```python
def test_button_to_led(booted, measure):
    pressed = booted.gpio.set("button", 1)  # when the line moved
    seen = booted.gpio.wait_edge("led", "rising", timeout="100ms")
    measure("button_to_led", seen - pressed, "ms")
```

* `gpio.set(name, value)` drives an output and returns the time it started driving the line.
* `gpio.get(name)` reads a line.
* `gpio.wait_edge(name, "rising" | "falling" | "both", timeout)` returns the kernel's timestamp
  of the edge. It also sees an edge that happened before the call, as long as it came after the
  last `set` or the last edge it returned.

Both times are on the bench host's clock, so their difference is the board's response time, even
through a remote agent. A time from another bench host is on another clock, and mixing the two
raises `ClockMismatch` ([times from two boards](writing-tests.md#times-from-two-boards)). A missing edge is
`edge_timeout`, the code's fault. A meter error is `meter_failed`, the lab's.

## Use a measurement as a gate

`measure(name, value, unit, ...)` records the value and judges it against the limits. A value
outside `min` or `max` makes the test `failed`. A value outside `marginal_min` or `marginal_max`
but inside the limits passes and is recorded as `marginal` ([record format](record-format.md)).

A fixed limit catches a broken board. It misses an idle current that creeps up from 12 µA to
28 µA over a month, all inside a 30 µA limit. Two gates cover both:

```yaml
gates:
  - id: power
    tests: [power]
    rule: passed
  - id: idle-drift
    measurement: idle_current
    test: power
    rule: "delta_pct <= 10"

events:
  push:
    branches: [main]
    run: [unit, smoke, power]
```

* The `power` gate, with `rule: passed`, fails the run when the test fails, which means a limit
  was broken. A `broken` job makes it `unknown`, not `failed`.
* The `idle-drift` gate compares the measurement with the baseline run's job for the same
  variant and target. The baseline is the last completed run on the same branch unless the gate
  sets `baseline`. The gate fails when idle current grows by more than 10%, even while it is
  still inside the limit. A job with no value makes the gate `unknown`. If the baseline ran on
  another station, the gate says so. See [gates](plan-format.md#gates).

[`examples/zephyr-hil-demo`](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo)
carries both tests and this pair of gates as comments in its `hillab.yaml`, with
`tests/hil/test_power.py` and `tests/hil/test_response.py` beside it.

## How far to trust the numbers

* **INA219 resolution.** The chip reads 10 µV across the shunt. With the module's 0.1 Ω shunt
  that is 100 µA a step, so sleep currents read as zero. With 10 Ω it is 1 µA a step, up to
  4 mA on the 40 mV range. Beyond the range the reading clips at its maximum.
* **INA219 zero error.** Up to 100 µV across the shunt, 10 µA at 10 Ω. Set `offset` from a
  reading with the board unpowered. `hil lab check` shows the offset in use.
* **INA219 burden.** The shunt drops voltage off the board's supply: 150 mV at 15 mA with 10 Ω.
  The nRF52840 tolerates that. Check your board.
* **INA219 timing.** The host paces the readings; the chip doesn't clock them. If the I2C bus
  falls behind, the series' rate says what it really got. Averaging (`average`, up to 128) cuts
  noise and the top rate together.
* **PPK2.** It samples at 100 kHz and averages down to the rate you ask for. None of this has
  run on a PPK2.
* **Shelly plug.** Mains level, about two readings a second. It shows whether a board draws power
  at all.
* **GPIO.** `set` is stamped just before the write, and `wait_edge` returns the kernel's
  timestamp of the edge, so the difference includes the host's write time and nothing from the
  network. On an nRF52840 DK and a Pi 4 the demo measures about 60 µs from press to LED.
* **The board's own leakage.** An nRF52840 DK in its default power mode reads 13 to 19 µA asleep,
  because the on-board debugger leaks into the nRF (the demo's note on its limits). Set limits
  from what your board reads, not from the chip's datasheet.

## Limitations

* GPIO and the INA219 need a Linux bench host.
* The PPK2 driver is experimental: it has never run on a PPK2.
* A meter measures the one device named by `wired_to` and takes one acquisition at a time.
* Moving a cable without updating `wired_to` or the line numbers gives readings from the wrong
  board. Check the wiring again after you recable the bench.

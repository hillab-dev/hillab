---
description: Write a pytest test that flashes a board, reads its console, uses instruments and records measurements.
---

# Writing a hardware test

Hardware tests in HIL Lab are ordinary pytest tests. HIL Lab leases a station for the test,
hands you its boards and instruments through fixtures, and records each test as a phase of
the result, with its console log, measurements and any diagnosis.

## A first test

Every hardware test starts the same way: get the board into a known state, flash the build's
artifact, and wait for it to boot. What "booted" looks like differs by platform. A
module-scoped fixture does it once for all the tests in a file:

=== "Zephyr"

    ```python
    import pytest


    @pytest.fixture(scope="module")
    def booted(dut, hillab):
        dut.power.cycle()
        dut.flash(hillab.artifact)
        dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")
        yield dut
        dut.power.off()
    ```

=== "ESP-IDF"

    ```python
    import pytest


    @pytest.fixture(scope="module")
    def booted(dut, hillab):
        dut.flash(hillab.artifact)  # every image in flasher_args.json; esptool resets the chip after
        dut.console.expect(r"ESP-ROM:esp32\w*", timeout="10s")  # the ROM bootloader's banner
        dut.console.expect(r"demo \S+ ready", timeout="5s")  # your app's own banner
        yield dut
        dut.power.off()
    ```

=== "Yocto"

    ```python
    import pytest


    @pytest.fixture(scope="module")
    def booted(dut, hillab, measure):
        dut.flash(hillab.artifact)  # writes the image to the board's storage
        measure("boot_to_shell", dut.boot_to_shell(), "s", max=120)  # U-Boot, kernel, login
        yield dut
        dut.power.off()
    ```

    A Linux node also has a shell; see [Linux boards](#linux-boards) below.

The tests then talk to the booted board. This one sends a console command and measures how long
the reply takes:

```python
def test_pair(booted, measure):
    con = booted.console
    con.send(b"ble pair\n")
    con.expect("Connected", timeout="10s")
    # from the send to the reply's arrival, both stamped next to the board (seconds, SI)
    measure("pair_time", con.matched_at - con.sent_at, "s", max="2s")
```

The plan points at the test and says what hardware it needs:

```yaml
tests:
  - id: ble
    build: app
    runner: pytest
    entry: tests/hil/test_ble.py      # a file, a directory or a node id; args: ["-k", ...]
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk } }
    limits:
      pair_time: { max: 1500ms }      # the plan's limits replace the test's

events:
  push: { branches: [main] }          # without this, a push doesn't start a run
```

Run it with `hil run --test ble` (`hil` is an alias for `hillab`). The [plan format](plan-format.md)
covers variants, selectors and limits in full.

A coordinator that watches the repository runs the plan only for the
[events](plan-format.md#events) it lists. `hil run` and `hil submit` don't need any.

## Fixtures

These fixtures exist when the test runs under `hil run` (`runner: pytest` in the plan).
Plain `pytest` reports them as not found.

| Fixture | What it gives you |
| --- | --- |
| `dut` | The device under test: `power`, `flash()`, `console`, `consoles["name"]` on a board with [several](inventory-format.md#several-consoles), `gpio`, `meter` and `instruments`, plus `shell` and `boot_to_shell()` on a [Linux board](#linux-boards) |
| `node` | `node(role)`: another node of a [multi-node topology](simulation.md), with the same parts as `dut`, and its build's image as `node(role).image` |
| `station` | The station itself |
| `measure(name, value, unit="", *, min=, max=, marginal_min=, marginal_max=, equals=, matches=, dims=)` | Records a measurement on the current test and judges it against its limits |
| `attach(name, data, mime=None)` | Attaches a file (a path, bytes or text) to the current test |
| `monitor(name, sample, every="100ms", unit="", **limits)` | Samples `sample()` while a `with` block runs |
| `subtest(name)` | Reports part of a test on its own, inside a `with` block |
| `params` | The plan's `params:`, with the variant's taking precedence over the test's |
| `hillab` | The test kit's `t`: everything above (`hillab.measure`, `hillab.node(role)`, ...), and `artifact`, `clock()`, `sleep()`, `meter`, `network`, `variant`, `target` and `seed` |

The fixtures last the whole pytest session, and the station stays leased for all of it.

## Measurements and limits

A bare number is in SI base units (seconds, amperes). The unit argument says how to display the
value and which unit the limits are written in. These two calls record the same thing:

```python
measure("boot", 0.012, "ms")
measure("boot", "12ms", "ms")
```

If the plan sets limits for a measurement, they replace the ones in the test. That lets one
test serve boards with different budgets.

### Units

`measure()`, monitors and the plan's limits take these units, written exactly like this:

| Unit | What it is |
| --- | --- |
| `A` | ampere |
| `V` | volt |
| `W` | watt |
| `J` | joule |
| `Ohm` | ohm |
| `F` | farad |
| `s` | second |
| `min` | minute |
| `h` | hour |
| `Hz` | hertz |
| `B` | byte |
| `bit` | bit |
| `%` | percent |
| `dB` | decibel |
| `dBm` | decibel-milliwatt |
| `C` | degree Celsius (not `degC` or `°C`) |

All but `min`, `h`, `%`, `dB`, `dBm` and `C` take a prefix: `p`, `n`, `u` (or `µ`), `m`, `k`, `M` or
`G`, as in `uA` and `kHz`. `B` and `bit` also take `Ki`, `Mi` and `Gi`, as in `KiB`. For a plain
number, such as a count, leave the unit out.

### Timing console output

To time one piece of output against another, use the moment the matched text arrived, not the
moment `expect()` returned: the line may already have been waiting in the buffer.
`console.matched_at` is on the same clock as `hillab.clock()`, and so is `console.sent_at`,
the time the last `send()` went out. Both are stamped on the bench host, so when the station
is remote the network between it and the coordinator doesn't distort the result.

### Times from two boards

HIL Lab doesn't synchronize bench hosts' clocks. Times from boards on one bench host can be
compared, whether they come from a console, a GPIO line or a meter. Times from two hosts can't:
subtracting or comparing them raises `ClockMismatch`, and so does comparing a remote host's GPIO
or meter time with `hillab.clock()`. To time one board against another, set
[`same_host: true`](plan-format.md#topologies) on the topology, which leases all its stations
from one host.

A shared clock doesn't make console lines precise: it says when a line reached the bench host, not
when the firmware reached that point. With Zephyr's deferred logging, a line can wait up to a
second before it's sent, so two boards' lines can even arrive in the wrong order.
`CONFIG_LOG_PROCESS_TRIGGER_THRESHOLD=1` sends each one sooner, but a busy console still lags. For
precise timing, have the firmware toggle a pin and time it with `gpio.wait_edge()`.

Only the times HIL Lab hands out are checked: `matched_at`, `sent_at`, `gpio.set()`,
`gpio.wait_edge()`, a meter series' `started_at` and `hillab.clock()`. A `time.monotonic()` of
your own, or a time converted with `float()`, is a plain number and isn't.

### Measurements with dimensions

A measurement can take one value per point, such as per radio channel. Each point is judged by
the limits, and the report shows them as a table:

```python
def test_rssi(booted, measure):
    for ch in (11, 18, 26):
        measure("rssi", read_rssi(booted, ch), "dBm", min=-90, dims={"channel": ch})
```

### Monitors

A monitor samples a value for as long as a block runs. Its limits apply to every sample, and
the whole series is attached as a CSV file. The sampling function runs on its own thread, so
it should read something the test isn't using at the same moment, such as a meter, a GPIO line
or a sysfs file, and not the console:

```python
def test_soak(booted, monitor, hillab):
    with monitor("vbus", read_vbus, every="500ms", unit="V", min=4.75, max=5.25):
        hillab.sleep(60)
```

The record's [`series_started_at`](record-format.md#phases) says when the monitor started, by the
clock of the host the test ran on. Each sample's `t_s` is when the sampling function returned, so
a slow read shows up late.

## Subtests

A subtest reports part of a test as its own case. A failure inside one fails that subtest and
the test, and the test carries on with the next subtest:

```python
def test_radios(booted, subtest, measure):
    with subtest("wifi"):
        booted.console.send(b"wifi connect\n")
        booted.console.expect("connected", timeout="15s")
    with subtest("ble"):
        booted.console.send(b"ble adv\n")
        booted.console.expect("advertising", timeout="5s")
```

## Current and GPIO timing

On a station with a [meter](platform-support.md#drivers) or GPIO lines wired to the board, tests
can measure current and response times. Both are read next to the board, on the bench host's agent
if the station is remote, so the network doesn't blur them:

```python
def test_idle(booted, hillab, measure):
    series = hillab.meter.sample(rate="10kHz", duration="5s")  # attached as meter-1.csv
    measure("idle_current", series.mean(), "uA", max="20uA")  # also p99(), max(), charge()


def test_response(booted, measure):
    t0 = booted.gpio.set("button", 1)  # lines are named in the inventory
    t1 = booted.gpio.wait_edge("led", "rising", timeout="100ms")
    measure("button_to_led", t1 - t0, "ms", max="10ms")  # times on the bench host's clock
```

The [bench guide](bench-guide.md) shows how to wire a meter, a button and an LED.

## Linux boards

A Linux node has a shell. HIL Lab uses SSH when the station has a network link to the board,
and the serial console otherwise. A driver can bring its own way in, such as adb, and then it
is used first. `dut.shell.via` says which one a test got.

`dut.boot_to_shell()` powers the board on, boots it to a root shell (through U-Boot on a board,
straight into the kernel under QEMU) and returns how many seconds that took. If the boot stops,
it raises an error that names the step: `bootloader_timeout`, `kernel_panic`, `login_timeout`
and so on.

```python
@pytest.fixture(scope="module")
def booted(dut, hillab, measure):
    dut.flash(hillab.artifact)  # writes the image to the board's storage
    measure("boot_to_shell", dut.boot_to_shell(), "s", max=120)
    yield dut
    dut.power.off()


def test_service(booted):
    rc, out = booted.shell.run("systemctl is-active app")
    assert rc == 0, out
    booted.shell.put("fixtures/config.json", "/etc/app/config.json")
    log = booted.shell.get("/var/log/app.log")
```

[Yocto images and Linux boards](linux-boards.md) covers building images and running Yocto's
own `ptest` and `oeqa` suites.

## When a test fails: `failed` or `broken`

HIL Lab decides who is at fault from where the error came from:

- A failed `assert`, or a measurement outside its limits, is the code's fault. The result is
  `failed`.
- A driver error becomes a diagnosis such as `flash_failed`, `device_gone` or
  `console_silent`. The result is `broken`, the test is retried on a sibling station, and the
  station is sent to run its canary.
- An error in a fixture or in the test's own code is the test's fault, and is also `broken`.

A board that drops off USB in the middle of your test therefore doesn't turn your run red. See
[how HIL Lab works](concepts.md#your-code-or-the-lab) for the full picture, and
[troubleshooting](troubleshooting.md) for what each code means and what to try. A test written with
the test kit can also add [diagnosers](#diagnosers) of its own.

## The test kit, without pytest

If you'd rather not use pytest, the same building blocks are available as a library
(`runner: hillab`, `entry: path.py:name`). It models a test as phases with a kind, declared
measurements and OpenHTF-style phase results. The `smoke-kit` test in
`examples/zephyr-hil-demo` uses it:

```python
from hillab import Measurement, measures, phase, subtest, test, units


@phase(kind="setup")
def flash_and_boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")


@phase(timeout="30s")
@measures(Measurement("pair_time").with_unit(units.SECOND).in_range(maximum="2s"))
def pair(t):
    con = t.dut.console
    con.send(b"ble pair\n")
    con.expect("Connected", timeout="10s")
    t.measure("pair_time", con.matched_at - con.sent_at)


@phase(kind="teardown")
def power_off(t):
    t.dut.power.off()


ble = test("ble", phases=[flash_and_boot, subtest("radio", [pair]), power_off])
```

A phase returns a `PhaseResult`:

| Result | What happens |
| --- | --- |
| `CONTINUE`, or nothing | The next phase runs |
| `FAIL_AND_CONTINUE` | The phase failed; the next phase still runs |
| `REPEAT` | The phase runs again, up to its `repeat_limit` |
| `SKIP` | The phase is skipped |
| `STOP` | The test ends, and fails |
| `FAIL` | The phase failed and the rest of its scope is skipped, as after an exception or a measurement out of limits |

Teardown phases run whenever setup completed, even after failures and timeouts. The kit also
has `t.params`, `@monitors(...)`, `checkpoint()`, and measurements with dimensions through
`Measurement(...).with_dimensions(...)` and `t.measure(name, value, channel=11)`.

### Diagnosers

HIL Lab's own diagnosers turn driver errors and timeouts into diagnoses. A test kit test can add
its own, to recognize a failure that only your firmware explains, such as a crash dump on the
console. A diagnoser is a function `fn(t, phase, error)` that returns a `Diagnosis`, a list of
them, or `None`:

```python
from hillab import Diagnosis, diagnoses, phase


def bt_assert(t, phase, error):
    """A Bluetooth controller assert on the console is the firmware's bug."""
    tail = getattr(error, "tail", "")  # an expect timeout carries the console's last output
    if "ASSERTION FAIL" in tail:
        return Diagnosis("bt_assert", "code", "the BLE controller asserted")
    return None


@phase(timeout="30s")
@diagnoses(bt_assert)
def pair(t):
    t.dut.console.send(b"ble pair\n")
    t.dut.console.expect("Connected", timeout="10s")
```

`Diagnosis(code, kind, message="")` takes the same kinds as HIL Lab's own: `station`, `code`,
`test` or `info`.

- A phase's diagnosers (`@diagnoses(...)`) run after the phase, whether it passed or not. `phase`
  is the phase's record, and `error` is the exception it raised, or `None`.
- A test's diagnosers (`test(..., diagnosers=[...])`) run after every phase that raises. If
  nothing in the test failed, they run once more at the end, with `phase` and `error` both
  `None`.
- Their diagnoses are added to HIL Lab's own; they don't replace them. A `station` or `test`
  diagnosis makes the attempt `broken`, and otherwise a `code` diagnosis makes it `failed`. An
  `info` diagnosis is context only.
- A diagnoser that raises adds `diagnoser_error`, a `test` diagnosis, so the attempt is `broken`.

A diagnoser can also clear the code. The
[link-quality](https://github.com/hillab-dev/hillab/tree/main/examples/link-quality) example
measures radio interference along with packet reception, and returns a `station` diagnosis when
the interference explains the frames that were lost.

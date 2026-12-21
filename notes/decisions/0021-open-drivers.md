# 0021 · Open drivers

Status: accepted by the maintainer (Dec 15 2026), with section 8's answers: the external
driver targets a Shelly plug; only slots with a driver get a Protocol; the agent protocol has
a hard cutover. Settles D52 and D53 of the [Phase 4 plan](../plans/phase4_plan.md) for milestone M2,
on the plug-in mechanism of [decision 0020](0020-core-and-plugins.md).

## 1. What the code looks like today

At `325752f`:

* **Closed factories.** `station/drivers/__init__.py` has one `make_*` function per capability
  (power, flash, gpio, meter, console), each an `if cfg.driver ==` chain over the built-in
  drivers. A name it doesn't know raises `unknown_driver`. Settings are keyword arguments, so a
  misspelled setting is a `TypeError` when the station opens, not an error from `lab check`.
* **Facts about drivers live in tables beside them.** `EXPERIMENTAL` (maturity),
  `_REQUIRES` (which class declares the host's requirements), `flash_files` (which files a
  remote flash driver reads) and `STATION_CODES` in `testkit/diagnosers.py` (error code to
  diagnosis and blame). A new driver means editing all four.
* **One instrument kind.** `Instrument.kind` is free text but only `meter` is built, and a test
  reaches it as `dut.meter`. Nothing else on a station is reachable from a test.
* **Per-operation remote calls.** The agent serves `POST /leases/{id}/nodes/{role}/{op}` for 14
  fixed operations (`remote/agent.py:node_op`), and the coordinator has a class per capability
  (`_RemotePower`, `_RemoteGpio`, `_RemoteMeter`, `RemoteNode.flash`/`erase`/`reset`/...) in
  `remote/client.py`. The console is a WebSocket per node. A new capability means changing both
  ends and the worker's proxy.

## 2. Slots and their Protocols (D52)

A **slot** is one thing a device can do. Each has a small Protocol in `station/drivers/slots.py`:

| Slot | Protocol | Built-in drivers |
| --- | --- | --- |
| `power` | `on()`, `off()`, `cycle()` | `none`, `uhubctl`, `fake` |
| `console` | the `Console` engine (`expect`, `send`, ...); a driver supplies `_open`, `_close`, `_write` and feeds bytes | `serial`, `fake` |
| `flash` | `flash(image)`, `erase()`, `reset()`, `device_id()`; optional `files(files)`: what it reads of an image | `west`, `esptool`, `pyocd`, `recovery`, `fastboot`, `none`, `fake` |
| `gpio` | `set(line, value)`, `get(line)`, `wait_edge(line, edge, timeout, after)` | `gpiod`, `fake` |
| `meter` | `read(duration)`, `sample(rate, duration) -> Samples` | `ppk2`, `ina219`, `fake` |

`storage` (SD mux, USB mass storage) and `bootmode` get their Protocol with their first driver,
not before, as D61 removed other unbuilt values.

**Instruments.** A station's `instruments:` entries keep `id`, `kind` and `driver`. Their kind
is a slot (`meter` today) or `instrument`: anything else a bench has, with no Protocol of its own
(a temperature probe, a relay board, a signal generator). A test reaches every instrument by id
as `dut.instruments["id"]`, and `dut.meter` stays as a shorthand for the meter wired to it.

## 3. A driver declares itself

A driver is a class with these attributes, read without opening anything:

```python
class ShellyPower:
    slot = "power"
    name = "shelly"
    maturity = "experimental"  # or "proven": it has run on the reference bench
    Settings = ShellySettings  # a pydantic model: the inventory's settings for it
    diagnoses = {"plug_unreachable": ("power_failed", "station")}  # its codes -> diagnosis

    @classmethod
    def requires(cls, settings) -> list[Requirement]: ...  # tools, device access (0009)

    def __init__(self, host: str, off_time: float = 5.0, actions: ActionLog = ...): ...
```

It is opened with its settings as keyword arguments, plus whichever of `actions` (the action
log), `exec_` (runs tools; tests replace it), `log_path` (a console's log) and `serial` (the
device's serial number) its constructor names. A missing or unknown setting is `bad_config`. A
driver may implement `self_check()`.

* **Settings** are checked when the inventory loads (so `lab check` and the agent see them):
  a bad value or a missing setting stops it loading, naming the field, before any job leases
  the station. A setting the driver doesn't have is ignored with a warning (section 9).
* **Maturity** replaces `EXPERIMENTAL`. An external driver says what it is; the warning and the
  action-log line stay as M0 built them.
* **Diagnoses** add to `STATION_CODES`. A driver may not redefine a core code: the registry
  refuses it when it loads, naming both.
* **`files()`** replaces `flash_files`: a remote flash uploads only what the driver reads.

## 4. The registry

Drivers register in the entry-point group `jigworks.drivers`, named `<slot>.<name>`
(`power.uhubctl`, `meter.ppk2`). The built-in drivers register in Jigworks's own
`pyproject.toml` in the same way, so nothing is special. An inventory's `driver:` may also be a
`module:Class` path, for a driver kept in a lab's own repository before it is packaged.

* `station/drivers/registry.py` loads the group once (lazily, as `plugins.installed`), checks
  each class's `slot` and `name` against its entry name, and offers `driver(slot, name)`,
  `drivers()` and one `make(slot, cfg, ctx)`. The five `make_*` functions, `_REQUIRES`,
  `EXPERIMENTAL` and `flash_files` go.
* `JIGWORKS_PLUGINS` does not limit drivers: a driver is part of a bench, not of the service.
  One that fails to import is logged and left out; an inventory naming it gets `unknown_driver`
  with the import error as detail.
* `jigworks lab drivers` lists the installed drivers: slot, name, maturity, and the package and
  version that provide them, then any that did not load and why.

## 5. Remote calls (D53)

The agent loads the same registry and opens the same drivers; the coordinator stops knowing
which operations exist.

* **One call route.** `POST /leases/{id}/nodes/{role}/call` with `{"slot", "op", "args",
  "kwargs"}`, and `POST /leases/{id}/instruments/{inst}/call` with `{"op", "args", "kwargs"}`. The agent calls the method
  on the opened driver if the slot's Protocol (or, for a plain `instrument`, the driver class)
  lists it as remote-callable, and returns its result as JSON. A `DriverError` comes back with
  its code, as now.
* **Node operations stay.** `oeqa` (Yocto's exported tests, run beside the board) and
  `self_check` are about the node, not one driver: they keep their own routes.
* **Wire types.** Arguments and results are JSON. The two that aren't, a flash image and meter
  samples, keep their codecs: images are uploaded by digest first (as now), and `Samples`
  crosses as float32 (as now). A driver whose method returns anything else declares a codec,
  or it can't be called remotely; the registry says so in `lab drivers`.
* **One proxy.** On the coordinator, `RemoteSlot(lease, role, slot)` forwards any Protocol
  method to the call route; `RemoteNode` and `dut.instruments` build one per slot or
  instrument. `_RemotePower`, `_RemoteGpio` and `_RemoteMeter` go.
* **Streams.** The console WebSocket becomes `/leases/{id}/streams/{kind}/{name}`, with `console`
  as its first kind. M3 adds TCP forwarding as a second kind over the same route.
* **Unknown drivers.** The agent's host profile lists the drivers it has (`slot.name`, and the
  `module:Class` drivers its inventory names that load). Each station requires its drivers as
  it requires tools (decision 0009). The scheduler leases no station whose agent lacks one
  of its drivers: a job with no other station is `unschedulable` (the lab's fault), naming the
  driver, instead of failing on the agent as `unknown_driver` (the test's). `jigworks check`
  warns of it too (section 9).
* **Cutover.** `PROTOCOL_VERSION` goes to 2. The coordinator already refuses an agent of
  another version at registration, saying to run the same version on both; the worker's proxy
  follows the new routes.

## 6. The first external driver

`examples/driver-shelly/`: its own `pyproject.toml`, package `jigworks_shelly`, installed from
its directory. It talks to a Shelly Gen2+ plug's local RPC API (`Switch.Set`,
`Switch.GetStatus`; digest auth when the plug has a password), with no cloud account.

* `power.shelly`: on, off, and cycle with a configurable off time.
* `meter.shelly`: `read()` from the plug's `apower`, `voltage` and `current`, so a test can
  check what a board draws through `dut.instruments["plug"]`. `sample()` polls the plug and
  says it is slow (about 2 Hz), in the samples' metadata.
* Its tests run against a small simulated plug (an HTTP server in the test), in Jigworks's CI:
  locally, and through an agent running the registry, with the package installed into the
  agent's environment only.
* Marked `experimental` until it has run on the bench, then `proven`.

## 7. Order of work

Each step leaves the suite green and is its own commit, as in M1.

1. **The registry.** `registry.py`; the built-in drivers gain their attributes (slot, name,
   maturity, and `files()` for flash drivers) and register in `pyproject.toml`; `make()`
   replaces the factories, with no change in behaviour; the `module:Class` path; `lab drivers`.
   The `EXPERIMENTAL` and `_REQUIRES` tables go.
2. **Settings.** A `Settings` model for each built-in driver; `lab check` and the inventory
   loader validate them.
3. **Diagnoses** from the classes; `STATION_CODES` gains drivers' codes.
4. **Instruments.** `dut.instruments`; the `instrument` kind.
5. **Remote calls.** `slots.py` (the proxy needs each slot's methods); the call route and
   `RemoteSlot`; streams; drivers reported at registration; protocol 2. The per-operation
   routes and classes go.
6. **The Shelly package**, its simulated plug and its tests, local and through an agent.
7. **`docs/writing-drivers.md`**; the inventory, agents and concept-mapping docs updated.
8. **The bench.** Dev build on every machine; the demos as in M1; the Shelly plug on one
   station when it arrives (criterion 3).

**Done when** (plan): criterion 3 passes on the bench; the fake-driver suite passes through an
agent running the plug-in registry. Until the plug arrives, the first half is shown with the
simulated plug through a real agent on the bench, and recorded as such.

## 8. Questions for the maintainer (answered Dec 15 2026)

1. The external driver's device: **a Shelly plug** (local RPC, reports watts).
2. Slots with no driver (`storage`, `bootmode`): **not until their first driver.**
3. Older agents: **hard cutover**, refused at registration with the version message.

## 9. Decisions made during the work

* **Dec 15 2026: how a driver opens.** Section 3 first had `__init__(settings, ctx)` with a
  `DriverContext`. Built instead: settings as keyword arguments, plus whichever of `actions`,
  `exec_`, `log_path` and `serial` the constructor names. Every built-in driver already took
  that shape, so none changed, and a driver is a plain class with no Jigworks type to import.
  `lab drivers` does not check host requirements: most need a station's settings to say.
* **Dec 15 2026: the plug.** The maintainer is buying a Shelly Plug US Gen4 (Gen2+ RPC, a
  `switch:0` with a power meter). Until it arrives the package is tested against a simulated
  plug.
* **Dec 15 2026: settings models.** A driver's settings model is its `Settings` if it has one,
  otherwise one made from its constructor's parameters and annotations: one source of truth
  for the built-in drivers, which need no model written. The real drivers lose their `**_`
  catch-alls, so the model knows every setting; the fakes keep theirs and take anything.
  **An unknown setting is a warning, not an error.** The reference bench's inventory (and the
  v1 compatibility fixture copied from it, which must keep loading) gives `uhubctl` a
  `label`, a note for people naming the hub port. It is ignored, and `lab check` and the agent
  name it, so a typo is still seen.
* **Dec 15 2026: diagnoses across the tunnel.** A driver's table is read where the driver is.
  An agent's error carries the `(diagnosis, kind)` its driver gave the code, so a coordinator
  without that driver installed still diagnoses it right. A driver that gives a core code
  (`STATION_CODES`, and the codes the diagnoser gives meaning itself) another meaning, or one
  another driver already uses differently, doesn't load.
* **Dec 15 2026: unknown drivers through placement.** Section 5 first had the agent list
  such a station as not ready. Built instead: a station's drivers are requirements on the
  `driver` axis, and the agent's profile says which it has, so the placement checks that
  already explain a missing `uhubctl` explain a missing driver the same way. Those checks
  only warn, so the scheduler also filters on the driver axis alone, beside the lab's
  project check. A profile from an agent that sends no drivers is "not known", not refused.
* **Dec 15 2026: the bench (step 8).** Dev build 0.16.2.dev36 on the Lenovo coordinator, its
  workers and all five agents, cut over to protocol 2 together. The three nRF stations a canary
  had quarantined mid-cutover (the agents had restarted on protocol 2 before the coordinator)
  requalified through the generic call, and the Zephyr and ESP-IDF demos passed in both labs.
  The Shelly package, installed on the Pi only, served a station `my-bench/shelly-sim` against
  the simulated plug: `lab check`, and a lease from the coordinator that cycled the plug, read
  and sampled its meter and reached it by id; with the plug down, the lease failed with its
  `plug_unreachable`. **Found and fixed:** `lab check` ended in a traceback when a station's
  driver wouldn't open (now that station fails and the rest are checked); a station whose
  agent lacked its driver showed `ready` with no reason (`lab show` and `lab check` now name
  the missing drivers, from the same helper the scheduler uses); `lab requalify --cycles` was
  dropped when a daemon ran (older than M2). Criterion 3 waits for the real plug: the package
  stays `experimental` until it has run on one.
* **Dec 15 2026: reviewed.** The maintainer approved M2 for main. A code review found, and
  this fixed: a string setting written as a YAML number (`offset: 0x10000`) failed the
  settings check; a `module:Class` driver whose import raised anything but `ImportError`
  stopped the whole inventory loading; a meter was found by its class's `slot`, not the
  inventory's `kind`; and `actions` was passed to a driver that doesn't take it. Kept: a job
  whose only stations' agent lacks a driver is unschedulable at once, not held, since an agent
  sees a new package only after a restart, which sends its new profile. Positional and keyword arguments
  cross as given (`args`, `kwargs`), so the agent's driver sees the call the test made. A plain
  instrument's remote methods are its `remote` attribute, or else its public methods.

* **Dec 19–20 2026: criterion 3 on the real plug.** The Shelly Plug US Gen4 powers the
  FRDM-IMX93 on the Beelink (`power: shelly`, and the same plug as instrument `plug`). Locally,
  on the Windows host (PR #21): `lab drivers` listed `power.shelly` and `meter.shelly`, the
  self-check named the plug (S4PL-00116US, gen4, fw 2.2.0), and an off/on cycle read 0.0 A, then
  0.03 A. Through an agent: every job and canary on `frdm-imx93-a` switches the plug through the
  Beelink's agent, and on Dec 20 a lease from the coordinator (`lab lease -c`) switched it and
  read the meter as a remote slot: 0.000 A off, 0.031 A on. One bug found on the way: the switch
  read back its old state before the relay settled (#22). The package is still marked
  `experimental` ("tested against a simulated plug only"), which is now out of date.
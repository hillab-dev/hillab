# 0033 · One slot table, and detection from drivers

Status: proposed (Dec 18 2026). Items 4 and 8 of the
[extensibility audit](../audits/2026-12-18-extensibility.md)'s candidates for refactoring.
Keeps [decision 0021](0021-open-drivers.md)'s rule that a slot gets its Protocol with its first
driver.

## 1. What the code looked like

At `6065fbe`:

* **A slot was spread over five places.** `SLOTS` in `drivers/registry.py`, `PROTOCOLS` and
  `REMOTE` in `drivers/slots.py`, `INSTRUMENT_KINDS` in `inventory.py`, a hard-coded
  `{"power": ..., "gpio": ...}` lookup in the agent's `call`, and four copies of the device slot
  list (`("flash", "console", "power", "gpio")`, in two orders) in the inventory check, the
  station's requirements, the experimental-driver note and the lease view. The rule that an
  absent power or flash driver opens `none` was `_ABSENT_IS_NONE_DRIVER` in `drivers/__init__.py`.
* **Detection knew four vendors.** `FAMILY_BY_VENDOR` in `station/detect.py` mapped a USB
  vendor id to the board family `hillab init` writes a station for. A driver package had no way
  to add its probe.

## 2. The slot table

`drivers/slots.py` has one frozen `Slot` record per slot in `TABLE`:

| Field | What it says |
| --- | --- |
| `name` | `power`, `console`, `flash`, `gpio`, `meter`, `instrument` |
| `protocol` | its Protocol, or None (the console is a `Console` subclass; an instrument has none) |
| `remote` | the methods an agent runs for it through the generic call |
| `handle` | the node attribute a test reaches it by, or None (flash's methods are the node's own; an instrument is reached by id) |
| `device` | a device names its driver under this key in the inventory |
| `always` | an absent device slot opens the `none` driver (power, flash) |
| `instrument` | a station's instrument can be of this kind (meter, instrument) |

`NAMES` (the registry's `SLOTS`), `PROTOCOLS`, `REMOTE`, `DEVICE_SLOTS` and `INSTRUMENT_KINDS`
are derived from it, and the agent finds a slot's driver on the node through `handle`. Each
derived value equals what it replaced (a unit test says so), so the same inventories validate,
the same remote operations are allowed, and the wire is unchanged.

Adding a slot is now its Protocol and a row. A device slot also needs its field on
`inventory.Device` (a pydantic field, kept explicit) and its attribute on `Node` and
`RemoteNode`; a test checks the table against both. The table stays core-only: no entry point
for third-party slots. The gain is fewer edits, and a slot changes the inventory format and the
node's interface, which is core's to decide.

## 3. Detection from drivers

A driver class may have `usb_ids`, read without opening anything like its other attributes:
`(vendor, product, family)`, ids as four hex digits, `product` None for any of the vendor's,
`family` the board family `hillab init` writes a station for, or None. A plain tuple, so a
driver still imports nothing from HIL Lab. `registry.usb_ids()` collects them from every
installed driver; a malformed entry is logged and skipped, and doesn't stop the driver loading.

Chosen over a `detect()` classmethod: the old table was data, and a classmethod would open the
door to drivers probing hardware during `hillab init`, which nothing needs yet.

* **`detect()`** gives a port the family of the entry with its vendor and product, else of the
  entry for its vendor alone; the first driver's (by slot, then name) if several match.
  `DetectedPort` gains `product_id` and `driver`.
* **`udev_rule()`** adds a line letting `dialout` open each device a driver names by product.
  An entry for a whole vendor gets none: a rule for every Silicon Labs device is too broad.
* **Where the old entries went.** Each went to the driver `hillab init`'s template for that
  family flashes with: `10c4`, `1a86` and `303a` (ESP32 USB bridges) to `flash.esptool`, and
  `1366` (the nRF DK's J-Link) to `flash.west`. None was left for a core fallback, so
  `FAMILY_BY_VENDOR` is gone.
* **The Shelly example** has no `usb_ids`: the plug is on the network.

## 4. What changes on a bench

* `hillab init` on a bench with only the built-in drivers: the same families, and the same
  udev rule (the built-in entries name no product).
* The experimental-driver note, a station's requirements and the settings check now walk the
  device slots in the table's order (power, console, flash, gpio). Two of them used flash,
  console, power, gpio before, so their lines may come out in another order.
* `lab detect` doesn't exist; detection is `hillab init`'s.

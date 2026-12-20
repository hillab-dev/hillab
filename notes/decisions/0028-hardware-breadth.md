# 0028 · Hardware breadth: debug probes, RTT, SD mux and boot mode

Status: accepted by the maintainer (Dec 17 2026), with section 9's answers: RTT through
probe-rs; probe-rs installed from its release binaries on the bench hosts. Settles D66–D70 of the [Phase 4 plan](../plans/phase4_plan.md) for
milestone M7 and criterion 11. The maintainer chose M7 to follow M6 directly, before the demo to
potential users, and answered: all of M7's hardware is on hand or coming (SD mux, relay board,
ST-Link with an STM32 board, PPK2, a fastboot device); drivers whose hardware isn't wired yet are
built and marked experimental; probe-rs and RTT come first, on today's bench.

## 1. What the code does today

* **Flash drivers:** `west` (any Zephyr runner, J-Link through `nrfutil` or `jlink`), `esptool`,
  `pyocd` (CMSIS-DAP: the FRDM-MCXA153's MCU-Link), `recovery` (the FRDM-IMX93's eMMC over a USB
  network link), `fastboot` (experimental: never run on hardware).
* **Consoles are serial ports.** A board whose only output is RTT (no UART wired, or a UART
  taken by the application) has no console. When the flash tool and the console share a port
  (an ESP32's USB-UART), the handle pauses the console, lends the port, and resumes it
  (`_port_handover`).
* **Slots:** `power`, `flash`, `console`, `gpio`, instruments (`meter`). No slot for a board's
  storage (an SD card the host can write) or its boot mode (straps set before power-on).
* **PPK2** is a `meter` driver, experimental.

## 2. probe-rs: one flash driver for J-Link, CMSIS-DAP and ST-Link (D66)

A `probe-rs` flash driver runs the probe-rs CLI: `download` (ELF, HEX or BIN with an address),
`erase`, `reset`, and `device_id` (the probe's serial, or the chip's unique ID where probe-rs
reads one). Settings: `chip` (probe-rs's name, e.g. `nRF52840_xxAA`, `MCXA153`,
`STM32F446RETx`), `probe` (`VID:PID[:serial]`; the device's `serial` by default), `protocol`
(`swd` default), `speed`, `connect_under_reset`. It requires `probe-rs` on the bench host (an
`Requirement(tool)`, so `check` says where it's missing).

* Proven on the nRF52840 DK and nRF5340 DK (on-board J-Link), the FRDM-MCXA153 (MCU-Link,
  CMSIS-DAP) and an STM32 board (on-board ST-Link) when it arrives.
* `west` and `pyocd` stay: probe-rs is an option, not a replacement. No separate `jlink` or
  `stlink` flash drivers: `west` already reaches J-Link (`runner: jlink`) and STM32CubeProgrammer
  (`runner: stm32cubeprogrammer`); probe-rs covers the rest.
* **Diagnoses:** a probe that isn't there is `probe_not_found` (station); a chip that won't
  answer is `target_not_responding` (station); a probe-rs error about the image is `bad_image`
  (code); everything else `flash_failed` (station), as the other drivers.

## 3. An RTT console (D67)

A `rtt` console driver reads and writes SEGGER RTT through the probe (pyOCD, amendment 1; at
first proposed through probe-rs), so `expect`, `send`, the console log and the test kit work as
on a serial port.

* **Sharing the probe.** The console declares the probe it reads through; a flash driver on the
  same probe gets it the way a shared serial port does today (`_port_handover`): the console
  pauses, flashing runs, the console attaches again and finds the new control block.
* **After reset.** RTT exists only once the firmware has set up its control block: the console
  keeps trying to attach after every flash, reset and power cycle, and lets go of the probe while
  the board is off. Output written before it attaches stays in the channel's buffer (1 KiB in
  Zephyr) and is read then, so `expect` of a boot banner works.
* **Channels:** up channel 0 by default (`channel` setting); down channel 0 for `send`.
* A station's `console` is serial or RTT, not both, in M7.

### Amendment 1 (Dec 17 2026): RTT through pyOCD for now

On the bench, probe-rs 0.32's `attach` read RTT only with the flashed ELF (its RAM scan found
nothing) and printed it only to an interactive terminal, inside its prompt's escape codes;
writing a channel to a file left the file empty. SEGGER's `JLinkRTTLogger` read the same
firmware's output, so the firmware was right. pyOCD reads RTT in the Jigworks process: it scans
RAM for the control block and reads plain bytes. The maintainer chose pyOCD for the `rtt`
console (more common), with probe-rs RTT still wanted later. Flashing stays with probe-rs.

Found while benching it: a power cycle took the J-Link off USB while the console's reader was
opening it, and SEGGER's J-Link library crashed the agent (a segmentation fault). The console now
lets go of the probe before power goes off and takes it back once the probe has enumerated
again, as a serial console does with its port.

### Amendment 2 (Dec 20 2026): RTT as built, and proven

The done-when (section 7) passed on all three boards: `smoke-rtt` in hillab-demo, the smoke test
unchanged on the `hil` app built with its console and shell on RTT, sent and expected over RTT
after a power cycle and a probe-rs flash, on the nRF52840 DK, nRF5340 DK and FRDM-MCXA153 (run
`r_01MA9X8DNGNJQQKQ173FV0S9QC`). The two other boards were RTT stations for that trial only;
the nRF52840 DK `nrf52840dk-b` stays one. A pulled-probe drill (the probe's USB cable pulled by
hand during ten minutes of pings over RTT) ended `broken`, `device_gone` scoped to the station,
the station suspect and back to ready after its canary (run `r_01MAA68Y4ZP6R2GQ07Y3C0GZXE`).
Pulled during the flash instead, probe-rs said the same (run `r_01MAA4S3QPB4Q2XFYKHZSWAHCW`).

Found on the way:

* Zephyr's `rtt-console` snippet moves the console, not the shell: an RTT shell also needs
  `CONFIG_SHELL_BACKEND_RTT=y`, `CONFIG_SHELL_BACKEND_SERIAL=n` and `CONFIG_UART_CONSOLE=n`.
* pyOCD searches only the target's default RAM region for the control block. On the MCXA153
  that is SRAMX; Zephyr's block is in SRAM. The console searches every RAM region in turn.
* pyOCD 0.46 pins `pylink-square` 1.x, which compares the J-Link DLL's version as text: with
  J-Link V10.12 (the Beelink) every J-Link open failed. `hillab[hardware]` needs pyOCD 0.47.
* The nRF5340 has no pyOCD built-in target: Nordic's pack provides `nrf5340_xxaa`.
* A pulled probe first read as a silent console, charged to the board (`console_went_silent`;
  two quarantined it). The console now calls a probe that was attached and then disappears
  gone at once (one never seen since it started gets 10 s to enumerate), and the station proxy
  counts a console stream's `gone` as an error it saw, so a sandboxed test's `device_gone`
  stays the station's. A serial port lost mid-test had the same proxy gap.

`rtt` is `proven`. probe-rs reading RTT (amendment 1) is still wanted.

## 4. Storage: SD muxes (D68)

A new `storage` slot: a medium both the bench host and the board can reach, one at a time.
Methods: `to_host()`, `to_dut()`, `block_device()` (the host's block device while switched to
it). Drivers:

* `usbsdmux` (the Linux Automation USB-SD-Mux, through its `usbsdmux` CLI) and `sdwire` (the
  SDWire, through `sd-mux-ctrl`). Settings: the mux's serial; the block device found from it.
* A `storage` flash driver writes an image (`.wic`, `.img`, with `.bmap` when there is one) to
  the medium through the slot: power off, switch to host, write and verify, switch to the
  board. This is what an RPi-class board needs (M8); M7 proves the slot and the write.
* Writing a whole block device is guarded like `recovery`: only the device the mux names, never
  a disk the host booted from.

## 5. Boot mode: relays (D69)

A new `bootmode` slot: named modes set before power-on (`normal`, `recovery`, `usb`, ...),
each a set of relay or GPIO line states, from the inventory:

```yaml
bootmode:
  driver: usbrelay            # or gpiod (bench-host lines), or relay-hid
  modes:
    normal:   { 1: off, 2: off }
    recovery: { 1: on,  2: off }
```

* Methods: `set(mode)`, `get()`. The flash path may ask for a mode (`recovery` for `uuu` on i.MX)
  and returns the board to `normal` at teardown.
* A relay can also switch power: a `relay` power driver (one channel) beside `uhubctl` and the
  Shelly plug.
* Drivers: `usbrelay` (common USB HID relay boards, through the `usbrelay` CLI) and `gpiod`
  lines (existing). The exact relay board decides the first driver (question 3).

## 6. PPK2 and fastboot (D70)

Run on the hardware when it is wired: PPK2 as the `meter` on a board's supply (a current
profile over a test, its `charge` within 5 % of a known load); `fastboot` flashing its device.
Each becomes `proven` when it passes on hardware, or stays experimental with the reason.

## 7. Done when (criterion 11)

| Part | On the bench |
| --- | --- |
| probe-rs | Flashes the nRF52840 DK, nRF5340 DK and FRDM-MCXA153 (and the STM32 board) through a lab run, locally and through an agent; a pulled probe is `probe_not_found`, `broken` |
| RTT | A Zephyr app with only an RTT console: the smoke test's `expect` passes over RTT across a flash and a reset |
| Storage | An image written through the SD mux and the board boots from it (or, without that board, read back and checked) |
| Boot mode | A relay sets a mode before power-on and `get()` reads it back; teardown returns it to `normal` |
| PPK2, fastboot | Proven on hardware or left experimental with the reason |

Drivers whose hardware isn't wired by the milestone's end are built against their documented
behaviour and a simulated device, and ship experimental. Criterion 9's docs review closes it.

## 8. Not in M7

* Boot strategies per board, barebox, TFTP boot, RPi boards: M8.
* A debugger (GDB server) through the coordinator.
* defmt decoding of RTT output.

## 9. Questions

1. **RTT through probe-rs or pyOCD?** probe-rs (proposed): one tool for flashing and RTT on every
   probe. pyOCD is already a dependency and reads RTT in-process, but supports fewer chips.
2. **probe-rs on the bench hosts**: installed from its GitHub release binaries (the Pi is
   arm64, the Beelink x86_64), each version pinned in the bench guide. It's a download and an
   install on each host.
3. **Which models**: the SD mux (USB-SD-Mux or SDWire), the relay board (and how it's driven),
   the STM32 board, the fastboot device. Each decides a driver's first target.

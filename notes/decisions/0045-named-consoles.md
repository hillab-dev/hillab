# 0045 · Several consoles per device

Status: accepted by the maintainer (Jan 1 2027). Issue #283.

## 1. In the inventory

`consoles:` maps names to drivers, with `default: true` on exactly one. `console:` stays, for a board
with one; a device has one or the other. There's no guessing which is the default: a plan, a canary
and a person should all mean the same port.

A name is up to 32 lower-case letters, digits, `-` and `_`, because it's part of a file name, a label
and an address. Two consoles on one port are refused, and so are two RTT consoles on one probe, which
one program opens at a time.

## 2. What uses the default

`dut.console`, the canary, the bootloader, the Linux shell and the diagnosis of silence. Another
console being quiet says nothing about the board: a Cortex-M core may have no firmware.

`requires: { console: rtt }` matches the default's driver, as it did. Each named console adds a label,
`console.<name>`, whose value is its driver, so a test that needs one can say so.

## 3. Opening, flashing and power

Every console opens with the station, so each log has the whole boot. A named one has its own log,
`console-dut.m7.log`; the default's keeps its name, so what reads it needs no change.

A flash borrows only the consoles on its own port or probe. A power cycle lets go of every console
whose port goes with the board's power. `board_powered: false` on a console says that its adapter has
its own supply: it's read throughout. It's on the console because a device can have both kinds; the
power driver's `powers_console: false` still speaks for all its serial ports.

## 4. On the wire

The default's stream keeps its address, `/streams/console/{role}`, so old and new releases reach it.
A named one is `/streams/console/{role}/{name}`.

An earlier release refuses a key it doesn't know in a device. On the bench, a coordinator that got
`consoles` in a device answered 500 and lost every station of that agent. So the named consoles cross
beside the stations, in a field of their own that an earlier release passes over, and the device
itself carries its default as `console`. Agents, coordinators and clients can then be updated in any
order, and an old one works with the default console. The protocol version stays.

A lease's holder sees each console's driver and which is the default, not its settings.

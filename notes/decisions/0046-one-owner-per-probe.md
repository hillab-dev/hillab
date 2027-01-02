# 0046 · One owner for a debug probe

Status: accepted by the maintainer (Jan 1 2027). Issue #283.

## 1. Which probe

`probe:` on a device is the serial number of its debug probe, for a probe that isn't the board's own.
The flash driver and RTT consoles use it unless their own settings name another. Without it they use
`serial`, as before. It stays on the host the probe is attached to: an agent doesn't register it,
because a coordinator of an earlier release refuses a key it doesn't know.

## 2. Sharing

A probe takes one session at a time. `station/probes.py` holds it, one owner per probe in the process.
RTT consoles on several channels share the session and take turns. They need the same `target` and
`frequency`, since those belong to the session. The last one to leave closes it.

A flash tool is another program, so it needs the probe to itself. The node has every console on the
probe let go first, and take it back after (`Node._port_handover`). All are told before the first one
pauses. Otherwise the second opens the probe again in between, and the flash waits for that. A search
of RAM for the control block can take half a minute, so it gives way too.

Two processes aren't covered. The station's lock keeps a second one from opening the station.

## 3. A debugger (#163)

A GDB server would borrow the probe as a flash does, for as long as someone is attached, and the RTT
consoles would be silent until it ends. They'd say so with a note. Reading RTT during a debug session
needs both in one program, which is a reason to read RTT through probe-rs. Both stay in #163.

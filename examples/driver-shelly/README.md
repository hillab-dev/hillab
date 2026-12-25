# hillab-shelly: an outside driver package

HIL Lab drivers for a Shelly Gen2+ smart plug (Plus Plug US, Plug US Gen4, and other
plugs with a `switch:0` and a power meter), packaged on their own, as a lab's own drivers
would be ([decision 0021](../../notes/decisions/0021-open-drivers.md)). HIL Lab doesn't
import it. It registers two drivers in the `hillab.drivers` entry-point group:

* `power.shelly`: the plug's relay as a device's power: `on`, `off`, and `cycle`, with
  `off_time` seconds off.
* `meter.shelly`: the current the plug's socket delivers, in amperes. The plug measures
  at mains voltage and updates about twice a second, so this shows whether a board draws
  power at all, not its sleep current.

It talks to the plug's local RPC API over HTTP: no cloud account, no app.

## Install

On the host whose agent serves the station (the coordinator doesn't need it):

With uv, add it to HIL Lab's tool environment. `uv tool install` replaces that environment, so
give it the extras and every `--with` package you already had (see
[packages your tests and extensions use](https://hillab.run/docs/install/#packages-your-tests-and-extensions-use)):

```sh
uv tool install "hillab[hardware]" --with /path/to/examples/driver-shelly   # plus your other --with packages
hillab lab drivers                               # lists power.shelly and meter.shelly
```

With pipx:

```sh
pipx inject hillab /path/to/examples/driver-shelly
hillab lab drivers
```

Restart the agent so it reports the new drivers to the coordinator.

## Inventory

```yaml
devices:
  - role: dut
    target: nrf52840dk/nrf52840
    power: { driver: shelly, host: 192.168.4.50, off_time: 5 }
instruments:
  - { id: plug, kind: meter, driver: shelly, host: 192.168.4.50 }
```

Settings (both drivers): `host` (the plug's address), `password` (when the plug has one;
`env:NAME` reads it from the agent's environment), `switch` (default 0), `timeout`
(seconds per request, default 5). Power also takes `off_time` (seconds, default 5) and
`powers_console` (default true; false when the board's console is a USB-serial bridge powered
by the bench host, so its port stays while the plug is off, as with uhubctl).

Give the plug a fixed address (a DHCP reservation) and, on a shared network, a password.

## Diagnoses

| Code | Diagnosis | Means |
| --- | --- | --- |
| `plug_unreachable` | `power_failed` (station) | No answer from the plug: the job is retried on a sibling |
| `plug_error` | `power_failed` (station) | The plug answered with an error, or its relay didn't switch |
| `plug_auth_failed` | `plug_auth_failed` (test) | The plug wants a password, or refused the one given: the inventory's fault |

A plug that doesn't answer twice in a row is charged with `equipment_gone`, and a plug that's at
fault twice is quarantined with the boards behind it. It comes back by itself once it answers
again (see [shared equipment](https://hillab.run/docs/concepts/#shared-equipment)). Not yet
verified on a real plug.

## Tests

From the HIL Lab repository's root, with the package installed:

```sh
uv pip install -e examples/driver-shelly
uv run --no-sync pytest examples/driver-shelly/tests
```

They run against a simulated plug (`tests/simplug.py`), on their own, through a station,
and through an agent. Both drivers are `proven`: they have run on a Shelly Plug US Gen4 (Gen2+
RPC), locally and through an agent.

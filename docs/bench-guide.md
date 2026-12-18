# Building a bench

This guide takes one Linux host and a few boards to a working bench: the tools installed, the
boards found, USB power switching set up, and the HIL Lab daemon running as a service.

The reference bench is a Raspberry Pi 4 (Debian 13, aarch64) with two nRF52840 DKs, an
ESP32-C3, an ESP32-S3 and a VIA VL817 USB hub whose per-port power `uhubctl` can switch. Any
Linux host works, and x86 needs nothing different.

## What you need

| Item | Why |
| --- | --- |
| Linux host (Raspberry Pi 4/5 with 4 GB+, or any x86 mini PC) | Runs HIL Lab and the flash tools, and builds if you let it |
| Two of each board type (e.g. 2× nRF52840 DK, 2× ESP32-C3 DevKitC) | A lab failure is retried on the sibling |
| A USB hub that really switches per-port power (uhubctl "ppps") | Power-cycles boards without relays. Most hubs can't; see [USB hub power switching](#usb-hub-power-switching) |
| Short USB data cables, two jumper wires | The demo's GPIO loopback (P0.03↔P0.04 on the DK) |
| Optional: a current meter (Nordic PPK2, or an INA219 module with a 10 Ω shunt) | Idle-current tests and power gates; see [A current meter](#a-current-meter) |

## Set up the host

1. Install the framework your projects build with, and HIL Lab into the same Python
   environment. A bench host that only flashes and tests boards needs less; each tab says what.

    === "Zephyr"

        Follow Zephyr's
        [getting started guide](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
        (west workspace, Python venv, Zephyr SDK). [Install HIL Lab](install.md) and keep that venv
        activated, or install HIL Lab into it, so HIL Lab can find west.
        Note the SDK version, because `hillab init` pins it as `defaults.toolchain`. If your app
        lives outside the workspace, you also need `export ZEPHYR_BASE=<workspace>/zephyr`;
        `hillab check` tells you when that's the case. The `west` flash driver needs west on the
        bench host even when builds happen elsewhere.

        On an aarch64 host, use `native_sim/native/64` for host unit tests, as the example
        does. Zephyr's `native_sim` board is 32-bit by default.

    === "ESP-IDF"

        Install ESP-IDF v6.1 by following
        [Espressif's guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/),
        for example into `~/esp/esp-idf`. Only a machine that builds needs it: a bench host that
        only flashes gets the built images and uses esptool, which `hillab[hardware]` brings.

    === "Yocto"

        Yocto images build in the kas container, so a building machine needs Docker or Podman
        and plenty of disk, and ideally is not the bench host. A bench host for a Linux board
        needs `ssh` and the board's USB network link; see
        [the bench host](linux-boards.md#set-up-the-bench-host) on the Yocto page.

2. Install the packages HIL Lab uses: `sudo apt install uhubctl`, and `qemu-system-arm` if
   this machine runs Zephyr's emulated tests. Debian puts
   `uhubctl` in `/usr/sbin`, and HIL Lab looks there too.
3. Give yourself access to serial ports with `sudo usermod -aG dialout $USER`, then log out and
   back in. Install the udev rules that ship with your probes' tools as well,
   such as J-Link's and nrfutil's.
4. Stop ModemManager from grabbing new `ttyACM` ports (consoles such as the nRF DKs') for a few
   seconds after they appear. Either run `sudo systemctl disable --now ModemManager` or tell it to
   ignore your boards.

## Install the board tools

### nRF DKs

- Install [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util) and its
  device command: `nrfutil install device`.
- Install SEGGER J-Link. Download the `.deb` for your architecture from segger.com in a browser,
  because the download needs a license click. With `wget` you get an HTML page, which `apt`
  rejects with "Invalid archive signature". Then run `sudo apt install ./JLink_Linux_*.deb`.
- `nrfjprog` is optional. HIL Lab falls back to it to read the chip's FICR device ID when
  `nrfutil device` can't.

New nRF5340 DKs ship with AP-Protect on, and nothing flashes until you unlock the chip once
with `nrfutil device recover --serial-number <J-Link serial>`. This erases the chip. Until you
do it, a flash fails with a hint saying so. The nRF5340's application core console is the
J-Link's third serial port (`...-if04`), not the first.

### ESP32 DevKitC

Nothing beyond `hillab[hardware]`, which brings esptool. Flashing and the console share the
board's USB-UART, and HIL Lab hands the port between them. The console opens with DTR and RTS
released (`dtr: false, rts: false`, written by `hillab init`), so opening it doesn't reset the
chip.

### CMSIS-DAP probes with pyOCD (NXP MCU-Link, DAPLink, ...) { #cmsis-dap-probes-pyocd-nxp-mcu-link-daplink }

Install HIL Lab with the `pyocd` extra (`hardware` includes it):

=== "uv"

    ```sh
    uv tool install "hillab[pyocd]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[pyocd]"
    ```

Then install the device pack for your part, for example `pyocd pack install mcxa153`.
`pyocd list --targets` shows what's installed.

On Linux only root can open the probe until a udev rule allows it. This rule covers NXP's
MCU-Link (USB vendor `1fc9`) for the `plugdev` group:

```sh
sudo tee /etc/udev/rules.d/50-cmsis-dap.rules <<'EOF'
SUBSYSTEM=="usb", ATTR{idVendor}=="1fc9", MODE="0660", GROUP="plugdev"
KERNEL=="hidraw*", ATTRS{idVendor}=="1fc9", MODE="0660", GROUP="plugdev"
EOF
sudo udevadm control --reload && sudo udevadm trigger
```

pyOCD's own `udev/` rules cover many more vendors. Until the probe can be opened,
`hillab lab check` reports "probe ... not visible to pyocd".

### probe-rs (J-Link, CMSIS-DAP, ST-Link)

The `probe-rs` flash driver needs the [probe-rs](https://probe.rs/docs/getting-started/installation/)
CLI on the bench host. The reference bench runs 0.32.0, installed in `~/.local/bin` from its
GitHub release (`probe-rs-tools-<target>.tar.xz`, checked against its `.sha256`).

probe-rs opens probes through the same udev rules as the vendors' tools: J-Link's, and the
CMSIS-DAP rule above. `probe-rs list` shows the probes it can open. Until it can open yours,
`hillab lab check` reports "probe ... not visible to probe-rs".

### Linux boards

A Linux board such as the FRDM-IMX93 is written over its USB network link rather than through a
probe. The bench host needs `ssh`, and that link's interface set up as described in
[a Linux board's USB network link](#a-linux-boards-usb-network-link). The rest is on the
[Yocto and embedded Linux](linux-boards.md) page.

## USB hub power switching

With power switching, HIL Lab can power-cycle a board before each test, switch off a board
that misbehaves, and recover a wedged USB-serial chip. If you don't have a switching hub, set
`power: { driver: none }`.

### Choose a hub

The hub must switch each port separately. Look for "ppps" on
[uhubctl's list](https://github.com/mvp/uhubctl#compatible-usb-hubs), then test it by switching
a port off with `sudo uhubctl -l <hub> -p <port> -a off`. The board's LEDs must go dark. The VIA
VL817 (USB IDs `2109:2817` / `2109:0817`) works.

A Raspberry Pi 4's own USB ports switch only all together, so don't put switched boards on
them.

### Let HIL Lab switch ports without root

Linux powers a port straight back on unless the port's sysfs `disable` file is written too.
The hub's device and those files must therefore be writable by the user running HIL Lab.
`hillab init` prints the rule for your hub when one is needed. For the VL817 it is:

```
# /etc/udev/rules.d/52-hillab-uhubctl.rules
SUBSYSTEM=="usb", DRIVER=="usb", ATTR{idVendor}=="2109", ATTR{idProduct}=="2817|0817", MODE="0664", GROUP="dialout"
SUBSYSTEM=="usb", DRIVER=="hub", ATTRS{idVendor}=="2109", ATTRS{idProduct}=="2817|0817", RUN+="/bin/sh -c \"chown -f root:dialout $sys$devpath/*-port*/disable; chmod -f 660 $sys$devpath/*-port*/disable\""
```

Then run `sudo udevadm control --reload && sudo udevadm trigger` and replug the hub.

### Things to know about hubs

- A 7-port hub is often two 4-port chips, one behind the other (`1-1.2` and `1-1.2.4`). The port
  numbers printed on the case don't match the logical ports `uhubctl` uses.
  `tests/bench/unplug_guided.py --map-labels` maps them for you by switching each board off in
  turn.
- A port stays off for at least 5 s before power returns (`off_time`). This applies within a
  power cycle and between one job switching a port off and the next switching it on. If power
  comes back sooner, an nRF DK's J-Link sometimes enumerates as `1366:0101`, without its serial
  port.
- A port can stop enumerating anything (`dmesg` shows "device not accepting address, error
  -71"). Linux then retries forever and stalls requests to the whole hub. HIL Lab switches such
  a port off and reports `port_not_enumerating`. Move the board to another port.

## Find the boards { #find-the-identifiers }

`hillab init --board <board>` finds the identifiers of every board plugged in and writes
`lab/stations.yaml`. This works on Linux. Boards on switched-off hub ports aren't visible, so
`init` lists those ports. Switch them on with `uhubctl -a on -l <hub> -p <port>` and run `init`
again with `--force`.

`init` tells boards apart by their USB IDs, which the installed drivers supply. The esptool
driver knows the USB-serial bridges on ESP32 boards, and the west driver knows the J-Link on
nRF DKs. A driver package can add its own devices (see
[Writing drivers](writing-drivers.md#usb-devices)).

To find the identifiers by hand:

```sh
nrfutil device list                 # DK serial numbers
ls -l /dev/serial/by-id/            # stable console paths (ttyACM0 changes on replug)
uhubctl                             # hub locations (e.g. 1-1.2) and port numbers
```

The [inventory format](inventory-format.md) describes the file, and the demo has a
[complete example](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/stations.yaml).
Add canary images too, so HIL Lab can tell a bad board from bad code. The demo explains
[how to build them](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md).

## Check the bench

```sh
hillab lab check                  # self-checks; with canaries, power-cycle + canary per station
hillab run --only hardware
```

`hillab lab check` explains the usual problems: missing tools, port permissions, ModemManager,
or a hub uhubctl can't see. It also switches each board's power off and on to prove that the
hub port in the inventory powers that board. The board's console port must disappear and come
back. Run it after you move or recable the bench. Otherwise a swapped cable goes unnoticed
while every power cycle hits the wrong board. `--no-wiring` skips this check.

## Run the daemon as a service

A systemd user unit keeps the daemon running across logouts and reboots. Save this as
`~/.config/systemd/user/hillab.service`. It runs the `hillab` that `uv tool install` or
`pipx install` put in `~/.local/bin`. Keep the lines for the frameworks you use, and adjust
their paths:

```ini
[Unit]
Description=HIL Lab daemon
After=network-online.target

[Service]
Environment=ZEPHYR_BASE=%h/zephyrproject/zephyr
# Pin the SDK when several are installed (otherwise CMake's package registry picks one)
Environment=ZEPHYR_SDK_INSTALL_DIR=%h/zephyr-sdk-1.0.1
# ESP-IDF projects: where ESP-IDF is (the default is ~/esp/esp-idf); export.sh isn't needed
Environment=IDF_PATH=%h/esp/esp-idf
# Secrets referenced as env:NAME in config.yaml, one per line, mode 0600:
EnvironmentFile=-%h/.config/hillab/secrets.env
# west (your Zephyr venv's bin) and the tools it runs (nrfutil, JLink) must be on this PATH;
# the unit doesn't read your shell profile
Environment=PATH=%h/.local/bin:%h/zephyrproject/.venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/.local/bin/hillab daemon
Restart=on-failure
TimeoutStopSec=60

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now hillab
sudo loginctl enable-linger $USER      # start at boot, without a login
journalctl --user-unit hillab -f   # needs the adm or systemd-journal group
```

`systemctl --user stop hillab` sends SIGTERM, which the daemon handles like Ctrl-C.

A coordinator with no boards of its own, where stations are on agents and jobs run on workers,
can run as a hardened system unit or from the container image instead. See
[Deploying a coordinator](deploying.md).

## A current meter

Idle-current tests, such as the demo's `tests/hil/test_power.py`, need a meter in series with
the board's supply. A Nordic PPK2 works as it comes (`driver: ppk2`). An INA219 module on the
bench host's I2C bus is the cheap alternative (`driver: ina219`), but it needs two changes.

First, swap the shunt. The INA219 measures the voltage across its shunt resistor in 10 µV steps.
Modules ship with a 0.1 Ω shunt (marked `R100`), which gives 100 µA steps and can't see sleep
currents. Replace it with 10 Ω, which gives 1 µA steps up to 4 mA on the 40 mV range, and set
`shunt: 10` in the inventory. When the board draws more (boot, radio), the reading clips at the
top of the range and the shunt drops more voltage (150 mV at 15 mA). The nRF52840 tolerates
this.

Second, enable I2C on the host. On Raspberry Pi OS, run `sudo raspi-config nonint do_i2c 0` and
check that `/dev/i2c-1` exists. The user running HIL Lab must be in the `i2c` group.

### Wire it to an nRF52840 DK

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

### Zero the meter

The INA219's zero error is up to 100 µV across the shunt, which is 10 µA at 10 Ω. That's a lot
against a sleep-current limit. Read the meter with the board's hub port off, where it should
read 0, and put that reading in `offset`. HIL Lab subtracts it from every sample.

```yaml
    instruments:
      - { id: ina-a, kind: meter, driver: ina219, wired_to: dut, shunt: 10, offset: 3uA }
```

`hillab lab check` reads the chip back and reports its resolution, range and offset.

## Wiring a button and an LED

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

On an nRF52840 DK and a Pi 4, the test measures about 60 µs from press to LED.

## A Linux board's USB network link

HIL Lab reaches a Linux board written by the `recovery` driver, or tested with `oeqa`, over a
USB network link. Each time the board boots, its device port shows up on the bench host as a
network interface. For HIL Lab's images that's `enx024a57000001`, with the host-side MAC
`02:4a:57:00:00:01`. HIL Lab only needs the interface up with an IPv6 link-local address.

If the host's network is managed by `systemd-networkd` (as on Ubuntu Server), add the two files
below so networkd leaves the link alone. Without them, a catch-all `.network` file (Ubuntu's
`zzzz-dracut-default.network`) runs DHCP on the board's link. While configuring it, networkd
deletes routing rules it doesn't own, including Tailscale's. An agent that reaches its
coordinator over Tailscale then loses it for about 15 s on every board boot, and the
coordinator may mark the agent's stations unreachable in the middle of a job.

```sh
sudo mkdir -p /etc/systemd/networkd.conf.d
sudo tee /etc/systemd/networkd.conf.d/10-tailscale.conf >/dev/null <<'EOF'
[Network]
ManageForeignRoutingPolicyRules=no
EOF
sudo tee /etc/systemd/network/10-hillab-board-usbnet.network >/dev/null <<'EOF'
[Match]
MACAddress=02:4a:57:00:00:01

[Network]
DHCP=no
LinkLocalAddressing=ipv6
IPv6AcceptRA=no
EOF
sudo systemctl restart systemd-networkd   # the first file is read only at start
```

To check, boot the board once with `hillab lab requalify <station> --cycles 1`. `journalctl`
should show `enx024a57000001: Configuring with /etc/systemd/network/10-hillab-board-usbnet.network`,
and nothing from `tailscaled` about deleted ip rules.

## Stress-test the bench

Once the bench passes `hillab lab check`, check that it reports lab trouble as `broken`, not
`failed`. The scripts in the HIL Lab repository's `tests/bench/` are the ones used on the
reference bench. Run them from a checkout of the HIL Lab repository on the bench host (or on the
coordinator, for remote stations), with `uv run python tests/bench/<script>`, or with any Python
that has HIL Lab installed.

- `soak.sh <plan-dir> [N]` runs N consecutive hardware runs (100 by default) and writes every
  job that didn't pass to a TSV file. Check each `failed` row by hand: was it really the code?
- `power_drill.py` cuts the power of whichever station a hardware job landed on, once the test
  is past boot. It checks that the attempt is `broken` with a station diagnosis, that the job is
  retried on a sibling, that the station goes `suspect` or `quarantined`, and that teardown left
  the port off. It needs `uhubctl` power and a test that runs for a few seconds, such as the
  demo's `stability` test.
- `unplug_guided.py` walks you through real cable pulls. It tells you which cable to pull and
  when, notices the pull, tells you when to plug back in, and checks the same points.
- `net_drill_guided.py` does the same for a bench host's network cable, with a remote agent.

```sh
tests/bench/soak.sh examples/zephyr-hil-demo 100
python tests/bench/power_drill.py --plan examples/zephyr-hil-demo --inventory ~/bench/lab \
    --target nrf52840dk/nrf52840 --repeat 10 -- --test stability
python tests/bench/unplug_guided.py --plan examples/zephyr-hil-demo --inventory ~/bench/lab
```

[tests/bench/unplug_drill.md](https://github.com/hillab-dev/hillab/blob/main/tests/bench/unplug_drill.md)
covers the power and cable drills in more detail, and each script's `--help` lists its options.

### Check the boundary between labs

If one coordinator serves more than one lab, check that each lab's admin can't touch the other
lab's stations. `tests/bench/lab_boundary.py` does this with each lab's admin token, made with
`--lab` and no project ([labs and fair share](labs.md#who-may-use-a-lab)):

```sh
python tests/bench/lab_boundary.py --url http://127.0.0.1:8470 \
  --lab my-bench=$HOME/tokens/my-bench-admin --lab guest-bench=$HOME/tokens/guest-bench-admin
```

Each token tries to drain, requalify and lease a station of the other lab, and to read that
station's events and a job that ran on it (its record, attachments and console). Every try must
be refused (401, 403, 404 or 409), and the listings (`/stations`, `/leases`, `/status`) must show
nothing of the other lab. The same token must still read its own lab: its stations, a station's
events, a job and its console. If a change to the other lab goes through, the other lab's token
undoes it and the check fails. The refusals appear in the audit log as `refused`.

On each agent's host, `--listeners` reads the TCP listeners (`ss -ltnp`) and fails if a HIL Lab
process listens on anything but loopback. Run `ss` as root to see every process:

```sh
python tests/bench/lab_boundary.py --listeners --ss "sudo ss -ltnp"
```

Both modes write a JSON report and a text one (`--out`; the default is
`lab-boundary-<time>.json`).

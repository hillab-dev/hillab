# Bench guide: boards, tools and power switching on one Linux host

The reference bench: a Raspberry Pi 4 (Debian 13, aarch64), two nRF52840 DKs, two ESP32-C3
DevKitCs and a VIA VL817 USB hub whose per-port power `uhubctl` can switch. Any Linux host
works; x86 needs nothing different.

## Shopping list

| Item | Why |
| --- | --- |
| Linux host (Raspberry Pi 4/5 with 4 GB+, or any x86 mini PC) | Runs Jigworks, west and the flash tools |
| Two of each board type (e.g. 2× nRF52840 DK, 2× ESP32-C3 DevKitC) | A lab failure is retried on the sibling |
| A USB hub that really switches per-port power (uhubctl "ppps") | Power-cycle boards without relays. Most hubs don't; see below |
| Short USB data cables, two jumper wires | The demo's GPIO loopback (P0.03↔P0.04 on the DK) |
| Optional: a current meter (Nordic PPK2, or an INA219 module with a 10 Ω shunt) | Idle-current tests and power gates; see [A current meter](#a-current-meter) |

## Host setup (Linux)

1. **Zephyr.** Follow the [getting started guide](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
    (west workspace, Python venv, Zephyr SDK). Note the SDK version: `jigworks init` pins it as
    `defaults.toolchain`. Install Jigworks **into the same venv as west**. An app outside the
    workspace needs `export ZEPHYR_BASE=<workspace>/zephyr`; `jigworks check` tells you if so.
2. **nRF DKs.**
     * [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util) and its device
       command: `nrfutil install device`.
     * SEGGER J-Link: download the `.deb` for your architecture from segger.com **in a browser**
       (the download needs a license click; `wget` gets an HTML page that `apt` rejects with
       "Invalid archive signature"), then `sudo apt install ./JLink_Linux_*.deb`.
     * `nrfjprog` is optional: a fallback for reading the chip's FICR device ID when `nrfutil device` can't.
     * **nRF5340 DK:** new chips ship with AP-Protect on, so nothing flashes until it's unlocked
       once with `nrfutil device recover --serial-number <J-Link serial>` (it erases the chip; a
       flash fails with that hint until then). Its application core's console is the J-Link's
       third serial port (`...-if04`), not the first.
3. **ESP32 DevKitC.** Nothing beyond `jigworks[hardware]` (it brings esptool). The board's
    USB-UART is shared by flashing and the console; Jigworks hands the port between them, and the
    console opens with DTR/RTS released (`dtr: false, rts: false`, written by `jigworks init`)
    so opening it doesn't reset the chip.
4. **Packages.** `sudo apt install uhubctl qemu-system-arm`. Debian installs `uhubctl` in
    `/usr/sbin`; Jigworks looks there too.
5. **Permissions.** `sudo usermod -aG dialout $USER` (log out and in) for serial ports, plus the
    udev rules shipped with J-Link and nrfutil.
6. **ModemManager** grabs new `ttyACM` ports (the DKs' consoles) for a few seconds:
    `sudo systemctl disable --now ModemManager`, or tell it to ignore your boards.
7. **aarch64 hosts:** Zephyr's `native_sim` board is 32-bit by default; use
    `native_sim/native/64` for host unit tests (as the example does).

### CMSIS-DAP probes (pyOCD: NXP MCU-Link, DAPLink, ...)

`pip install 'jigworks[pyocd]'`, then the device pack for your part (`pyocd pack install
mcxa153`; `pyocd list --targets` shows what's installed). Linux only lets root open the probe
until a udev rule says otherwise; this one covers NXP's MCU-Link (USB vendor `1fc9`) for the
`plugdev` group:

```sh
sudo tee /etc/udev/rules.d/50-cmsis-dap.rules <<'EOF'
SUBSYSTEM=="usb", ATTR{idVendor}=="1fc9", MODE="0660", GROUP="plugdev"
KERNEL=="hidraw*", ATTRS{idVendor}=="1fc9", MODE="0660", GROUP="plugdev"
EOF
sudo udevadm control --reload && sudo udevadm trigger
```

(pyOCD's own `udev/` rules cover many more vendors.) `jigworks lab check` reports
"probe ... not visible to pyocd" until the probe can be opened.

### probe-rs (J-Link, CMSIS-DAP, ST-Link)

The `probe-rs` flash driver needs the [probe-rs](https://probe.rs/docs/getting-started/installation/)
CLI on the bench host; the bench runs 0.32.0 from its GitHub release (`probe-rs-tools-<target>.tar.xz`,
checked against its `.sha256`) in `~/.local/bin`. It opens probes through the same udev rules as
the vendors' tools (J-Link's, and the CMSIS-DAP rule above); `probe-rs list` shows what it can
open, and `jigworks lab check` reports "probe ... not visible to probe-rs" until it can.

## USB hub power switching

Power switching lets Jigworks power-cycle a board before each test, switch off a board that
misbehaves, and recover a wedged USB-serial chip. Without it, set `power: { driver: none }`.

* **The hub.** It must switch each port separately: on [uhubctl's list](https://github.com/mvp/uhubctl#compatible-usb-hubs)
  look for "ppps", and check by switching a port off (`sudo uhubctl -l <hub> -p <port> -a off`):
  the board's LEDs must go dark. The VIA VL817 (USB IDs `2109:2817` / `2109:0817`) works.
  A Raspberry Pi 4's own ports switch only all together,
  so don't use them for switched boards.
* **Permissions without root.** Linux powers a port straight back on unless the port's sysfs
  `disable` file is written too, so the hub's device and those files must be writable.
  `jigworks init` prints the rule for your hub when it's needed; for the VL817 it is:

  ```
  # /etc/udev/rules.d/52-jigworks-uhubctl.rules
  SUBSYSTEM=="usb", DRIVER=="usb", ATTR{idVendor}=="2109", ATTR{idProduct}=="2817|0817", MODE="0664", GROUP="dialout"
  SUBSYSTEM=="usb", DRIVER=="hub", ATTRS{idVendor}=="2109", ATTRS{idProduct}=="2817|0817", RUN+="/bin/sh -c \"chown -f root:dialout $sys$devpath/*-port*/disable; chmod -f 660 $sys$devpath/*-port*/disable\""
  ```

  Then `sudo udevadm control --reload && sudo udevadm trigger` and replug the hub.
* **Hubs inside hubs.** A 7-port hub is often two 4-port chips (`1-1.2` and `1-1.2.4`); the
  port numbers printed on the case don't match the logical ports `uhubctl` uses.
  `tests/bench/unplug_guided.py --map-labels` maps them by switching each board off in turn.
* **Off time.** A port stays off at least 5 s before power returns (`off_time`), in a power
  cycle and between one job switching it off and the next switching it on: back sooner, an nRF
  DK's J-Link sometimes enumerates as `1366:0101`, without its serial port.
* **A dead port.** If a port stops enumerating anything (`dmesg`: "device not accepting address,
  error -71"), Linux retries forever and stalls requests to the whole hub. Jigworks switches such
  a port off and reports `port_not_enumerating`; move the board to another port.

## Find the identifiers

`jigworks init --board <board>` finds them for every board plugged in (Linux) and writes
`lab/stations.yaml`. Boards on hub ports that are switched off aren't visible: `init` lists such
ports; switch them on (`uhubctl -a on -l <hub> -p <port>`) and run it again with `--force`.
By hand:

```sh
nrfutil device list                 # DK serial numbers
ls -l /dev/serial/by-id/            # stable console paths (ttyACM0 changes on replug)
uhubctl                             # hub locations (e.g. 1-1.2) and port numbers
```

See the [inventory format](inventory-format.md) and the
[example](https://github.com/jigworks-dev/jigworks/blob/main/examples/zephyr-hil-demo/lab/stations.yaml). Canary images, so Jigworks can tell a
bad board from bad code: [how](https://github.com/jigworks-dev/jigworks/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md).

## A Linux board's USB network link

A Linux board written by the `recovery` driver (or tested with `oeqa`) is reached over a USB
network link: its device port shows up on the bench host as a network interface each time the
board boots (`enx024a57000001` for Jigworks's images, whose host-side MAC is
`02:4a:57:00:00:01`). Jigworks only needs that interface up with an IPv6 link-local address.

On a host whose network is managed by `systemd-networkd` (Ubuntu Server), two files keep
networkd from doing more. Without them, a catch-all `.network` (Ubuntu's
`zzzz-dracut-default.network`) runs DHCP on the board's link, and while configuring it networkd
deletes routing rules it doesn't own, including Tailscale's: if the agent reaches its
coordinator over Tailscale, it loses it for ~15 s on every board boot, and the coordinator may
call the agent's stations unreachable mid-job (found on the FRDM-IMX93's Beelink).

```sh
sudo mkdir -p /etc/systemd/networkd.conf.d
sudo tee /etc/systemd/networkd.conf.d/10-tailscale.conf >/dev/null <<'EOF'
[Network]
ManageForeignRoutingPolicyRules=no
EOF
sudo tee /etc/systemd/network/10-jigworks-board-usbnet.network >/dev/null <<'EOF'
[Match]
MACAddress=02:4a:57:00:00:01

[Network]
DHCP=no
LinkLocalAddressing=ipv6
IPv6AcceptRA=no
EOF
sudo systemctl restart systemd-networkd   # the first file is read only at start
```

Check with a board boot (`jigworks lab requalify <station> --cycles 1`): `journalctl` shows
`enx024a57000001: Configuring with /etc/systemd/network/10-jigworks-board-usbnet.network`, and
nothing from `tailscaled` about deleted ip rules.

## Verify

```sh
jigworks lab check                  # self-checks; with canaries, power-cycle + canary per station
jigworks run --only hardware
```

`jigworks lab check` explains the usual failures: missing tools, port permissions, ModemManager,
a hub uhubctl can't see. It also switches each board's power off and on to prove the hub port in
the inventory powers *that* board (its console port must go away and come back). Run it after
moving or recabling the bench: a swapped cable otherwise goes unnoticed while every power cycle
hits the wrong board. `--no-wiring` skips this.

## A current meter

Idle-current tests (the demo's `tests/hil/test_power.py`) need a meter in series with the board's
supply. A Nordic PPK2 needs no preparation (`driver: ppk2`). An INA219 module on the bench
host's I2C bus is the cheap alternative (`driver: ina219`), with two changes:

* **Swap the shunt.** The INA219 measures the voltage across its shunt resistor in 10 µV steps.
  Modules ship with 0.1 Ω (marked `R100`): 100 µA steps, blind to sleep currents. Replace it
  with 10 Ω (1 µA steps, up to 4 mA on the 40 mV range) and set `shunt: 10` in the inventory.
  When the board draws more (boot, radio), the reading clips at the range's top and the shunt
  drops more voltage (150 mV at 15 mA), which the nRF52840 tolerates.
* **Enable I2C on the host.** On Raspberry Pi OS: `sudo raspi-config nonint do_i2c 0`, then
  `ls /dev/i2c-1`. The user running Jigworks needs to be in the `i2c` group.

Wiring an nRF52840 DK (check the DK user guide's "Current measurement" section for your
board revision):

1. **Cut SB40**, the solder bridge that shorts **P22** (the nRF `VDD` current-measurement
    header; P23 is `VDDH`). Unplugged, score the thin track between its pads. Check from P22's
    pins, not the pads: powered and with nothing on P22, the voltage across them should be
    about 3 V (0 V means the track still conducts), and the nRF won't boot.
2. **Find the supply side.** Measure each P22 pin to ground; the one at about 3 V goes to
    `VIN+`, the other to `VIN-`. Backwards does no harm: the meter reads negative.
3. **The chip side.** `VCC`, `GND`, `SDA`, `SCL` go to the Pi's pins 1 (3.3 V), 6, 3 (GPIO2)
    and 5 (GPIO3). These modules print labels above and below alternate pins, so SDA and SCL
    are easy to swap; if `i2cdetect -y 1` (from `i2c-tools`) shows nothing at `40`, try that
    first. The DK and the module already share ground through the DK's USB cable.
4. **Switches:** SW9 (nRF power source) on `VDD`, SW10 off, SW6 on `DEFAULT`. `nRF ONLY` gives
    the lowest readings but switches off the on-board debugger, so nothing can flash the board
    or read its console.

With SB40 cut the nRF gets no power unless P22 is bridged, by the meter or a jumper.

**Zero the meter.** The INA219's zero error is up to 100 µV across the shunt, 10 µA at 10 Ω:
a lot against a sleep-current limit. Read the meter with the board's hub port off (it should
read 0) and put that reading in `offset`, which is subtracted from every sample.

```yaml
    instruments:
      - { id: ina-a, kind: meter, driver: ina219, wired_to: dut, shunt: 10, offset: 3uA }
```

`jigworks lab check` reads the chip back and reports its resolution, range and offset.

## Wiring a button and an LED

The demo's `response` test (`tests/hil/test_response.py`) presses a board's button from the bench
host and times its LED, with two wires from the host's GPIO header. On an nRF52840 DK and a
Raspberry Pi:

| Pi | DK | |
| --- | --- | --- |
| pin 11 (GPIO17) | P0.11 (button 1) | open-drain: the Pi pulls it low, the nRF's pull-up raises it |
| pin 13 (GPIO27) | P0.13 (LED 1) | the nRF drives it, low when lit |

The DK's USB cable already joins the grounds. On the station's device:

```yaml
        gpio:
          driver: gpiod
          chip: gpiochip0
          lines:
            button: { line: 17, direction: out, active_low: true, drive: open_drain }
            led:    { line: 27, direction: in, active_low: true }
```

The user running Jigworks needs to be in the `gpio` group. `gpioinfo` (from `gpiod`) shows the
lines as `jigworks` while a job holds them.

The DK's headers also carry **P1.11** and **P1.13**, which are easy to mistake for P0.11 and P0.13.
Wires on those (or one row off on the Pi) fail as `no both edge on led`. To check the wiring,
run `button_echo on` on the board's console, then read both Pi lines with the Pi's pull-down:
`gpioget -b pull-down -c gpiochip0 17 27` (libgpiod 2). Both read `active` when the wiring is
right: the nRF's pull-up holds the button line high, and it drives the LED line high while LED 1
is off. If a line reads `inactive`, it isn't on that pin. If the wires are swapped, swap the two
`line:` numbers rather than the wires. On an nRF52840 DK and a Pi 4 the test measures about
60 µs, press to LED.

## Run the daemon as a service

A user unit keeps the daemon running across logouts and reboots. Save as
`~/.config/systemd/user/jigworks.service` (adjust the paths to your venv and Zephyr):

```ini
[Unit]
Description=Jigworks daemon
After=network-online.target

[Service]
Environment=ZEPHYR_BASE=%h/zephyrproject/zephyr
# Pin the SDK when several are installed (otherwise CMake's package registry picks one)
Environment=ZEPHYR_SDK_INSTALL_DIR=%h/zephyr-sdk-1.0.1
# ESP-IDF projects: where ESP-IDF is (the default is ~/esp/esp-idf); export.sh isn't needed
Environment=IDF_PATH=%h/esp/esp-idf
# Secrets referenced as env:NAME in config.yaml, one per line, mode 0600:
EnvironmentFile=-%h/.config/jigworks/secrets.env
# Tools west runs (nrfutil, JLink) must be on this PATH; the unit doesn't read your shell profile
Environment=PATH=%h/.local/bin:%h/venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/venv/bin/jigworks daemon
Restart=on-failure
TimeoutStopSec=60

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now jigworks
sudo loginctl enable-linger $USER      # start at boot, without a login
journalctl --user-unit jigworks -f   # needs the adm or systemd-journal group
```

`systemctl --user stop jigworks` sends SIGTERM, which the daemon handles like Ctrl-C.

A coordinator with no boards of its own (stations on agents, jobs on workers) can instead run
as a hardened system unit or from the container image: see
[Deploying a coordinator](deploying.md).

## Bench drills

`tests/bench/` has the scripts used to verify the reference bench: `soak.sh` (N consecutive
runs), `power_drill.py` (power cuts mid-test) and `unplug_guided.py` (guided cable pulls). See
[tests/bench/unplug_drill.md](https://github.com/jigworks-dev/jigworks/blob/main/tests/bench/unplug_drill.md).

### Two labs: the soak and the boundary

Milestone M6 ([decision 0018](decisions/0018-second-lab-and-production-prs.md)) adds two
scripts for a coordinator under the system unit, with labs `my-bench` and `guest-bench`. Run
them with the package's venv python.

`lab_boundary.py` checks the lab boundary (criterion 2). Give it each lab's admin token, made
with no project (`jigworks token create guest-admin -s lab -s read --lab guest-bench`):

```sh
python tests/bench/lab_boundary.py --url http://127.0.0.1:8780 \
  --lab my-bench=$HOME/tokens/my-bench-admin --lab guest-bench=$HOME/tokens/guest-bench-admin
```

Each token tries to drain, requalify and lease a station of the other lab, and to read that
station's events and a job that ran on it (its record, attempts and console). Each must be
refused (401, 403, 404 or 409), and the listings (`/stations`, `/leases`, `/status`) must show
nothing of the other lab. Its own lab is only read: its stations, a station's events, a job and
its console. If a change goes through, the other lab's token undoes it and the check fails. The
refusals land in the audit log as `refused`.

On each agent's host, `--listeners` lists the TCP listeners (`ss -ltnp`) and fails if a
Jigworks process listens off loopback. Run it as root to see every process:

```sh
python tests/bench/lab_boundary.py --listeners --ss "sudo ss -ltnp"
```

Both write a JSON report and a text one (`--out`; default `lab-boundary-<time>.json`).

`lab_soak.py` is the 100-run soak (criteria 1, 3, 6 and 7). It needs a read token and the
`jigworks-admin` wrapper, and starts only when nothing is queued or running:

```sh
python tests/bench/lab_soak.py --url http://127.0.0.1:8780 \
  --token-file $HOME/tokens/read --out $HOME/soak
```

It submits 60 `jigworks-demo-zephyr` runs and 40 `jigworks-demo-esp-idf` runs at class `pr`
(`--quota NAME=N`, `--priority`), through `jigworks-admin enqueue`. It keeps three runs of each
waiting (`--batch`), so both projects compete all along. While they run, it samples the
daemon's process tree every 5 seconds (anything but the daemon and its `git` is flagged, and so
is a new `MainPID`) and the `share` block of `/status` every minute. A run still running after
`--run-timeout` (an hour) is hung. At the end it runs `jigworks-admin audit verify` and `audit
reconcile`, and reads the history and timeline of the soak's runs.

It writes `soak-<date>.json` (everything) and `soak-<date>.md`: the criteria, outcomes per
project and lab, every non-pass with its diagnoses and a blank column to classify it by hand,
the process tree, the share and the audit. `soak-<date>.runs.txt` holds the run ids, for
`jigworks history --runs`.

`--dry-run` checks the bench and prints the plan. Ctrl-C stops submitting and keeps following;
a second Ctrl-C stops following. The report is written either way. `--resume
soak-<date>.json` carries on: it follows the runs already submitted and submits the rest.

The live fork PR ([decision 0018](decisions/0018-second-lab-and-production-prs.md), section 3)
has a kit of its own, `tests/bench/fork_pr/`: a branch of a fork of the demo repo whose plan
tries to get out of the sandbox, one test per attempt, each passing only when its attempt
failed. `tests/bench/fork_pr_check.py` then checks the two runs from outside: the approval came
before any lease and names the commit, a second push waits again, no secret was delivered or
recorded, nothing was left on the worker hosts (its `--host-check`, on each), and every attempt
test passed with the PR showing the run's status. The steps are in
[tests/bench/fork_pr/README.md](https://github.com/jigworks-dev/jigworks/blob/main/tests/bench/fork_pr/README.md).
CI runs the same attempts against the sandbox, and against one with a hole planted, where the
matching test fails (`tests/integration/test_fork_pr_kit.py`).

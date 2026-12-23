# Building a bench

[A bench on your desk](desk-bench.md) is the front door for building a bench on any host; this page
is its Linux and Raspberry Pi reference.

This guide takes one Linux host and a few boards to a working bench: the tools installed, the
boards found, USB power switching set up, and the HIL Lab daemon running as a service.

The reference bench is a Raspberry Pi 4 (Debian 13, aarch64) with two nRF52840 DKs, an
ESP32-C3, an ESP32-S3 and a VIA VL817 USB hub whose per-port power `uhubctl` can switch. Any
Linux host works, and x86 needs nothing different. A Mac or a Windows PC can be a bench host
too, with gaps: see [macOS](macos.md) and [Windows](windows.md).

## What you need

| Item | Why |
| --- | --- |
| Linux host (Raspberry Pi 4/5 with 4 GB+, or any x86 mini PC) | Runs HIL Lab and the flash tools, and builds if you let it |
| Two of each board type (e.g. 2× nRF52840 DK, 2× ESP32-C3 DevKitC) | A lab failure is retried on the sibling |
| A USB hub that really switches per-port power (uhubctl "ppps") | Power-cycles boards without relays. Most hubs can't; see [USB hub power switching](#usb-hub-power-switching) |
| Short USB data cables, two jumper wires | The demo's GPIO loopback (P0.03↔P0.04 on the DK) |
| Optional: a current meter (an INA219 module with a 10 Ω shunt, or an experimental Nordic PPK2) | Idle-current tests and power gates; see [Instruments](instruments.md) |

## Set up the host

1. Install the framework your projects build with, and HIL Lab into the same Python
   environment. A bench host that only flashes and tests boards needs less; each tab says what.

    === "Zephyr"

        Follow Zephyr's
        [getting started guide](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
        (west workspace, Python venv, Zephyr SDK). [Install HIL Lab](install.md) and keep that venv
        activated, or install HIL Lab into it, so HIL Lab can find west.
        Note the SDK version, because `hil init` (`hil` is an alias for `hillab`) pins it as
        `defaults.toolchain`. If your app lives outside the workspace, you also need
        `export ZEPHYR_BASE=<workspace>/zephyr`; `hil check` tells you when that's the case. The
        `west` flash driver needs west on the bench host even when builds happen elsewhere.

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
released (`dtr: false, rts: false`, written by `hil init`), so opening it doesn't reset the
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
`hil lab check` reports "probe ... not visible to pyocd".

### probe-rs (J-Link, CMSIS-DAP, ST-Link)

The `probe-rs` flash driver needs the [probe-rs](https://probe.rs/docs/getting-started/installation/)
CLI on the bench host. The reference bench runs 0.32.0, installed in `~/.local/bin` from its
GitHub release (`probe-rs-tools-<target>.tar.xz`, checked against its `.sha256`).

probe-rs opens probes through the same udev rules as the vendors' tools: J-Link's, and the
CMSIS-DAP rule above. `probe-rs list` shows the probes it can open. Until it can open yours,
`hil lab check` reports "probe ... not visible to probe-rs".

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
`hil init` prints the rule for your hub when one is needed. For the VL817 it is:

```
# /etc/udev/rules.d/52-hillab-uhubctl.rules
SUBSYSTEM=="usb", DRIVER=="usb", ATTR{idVendor}=="2109", ATTR{idProduct}=="2817|0817", MODE="0664", GROUP="dialout"
SUBSYSTEM=="usb", DRIVER=="hub", ATTRS{idVendor}=="2109", ATTRS{idProduct}=="2817|0817", RUN+="/bin/sh -c \"chown -f root:dialout $sys$devpath/*-port*/disable; chmod -f 660 $sys$devpath/*-port*/disable\""
```

Then run `sudo udevadm control --reload && sudo udevadm trigger` and replug the hub.

### Things to know about hubs

- A 7-port hub is often two 4-port chips, one behind the other (`1-1.2` and `1-1.2.4`). The port
  numbers printed on the case don't match the logical ports `uhubctl` uses. To map them, switch
  one port off at a time (`sudo uhubctl -l <hub> -p <port> -a off`) and see which board goes
  dark, then switch it back on.
- A port stays off for at least 5 s before power returns (`off_time`). This applies within a
  power cycle and between one job switching a port off and the next switching it on. If power
  comes back sooner, an nRF DK's J-Link sometimes enumerates as `1366:0101`, without its serial
  port.
- A port can stop enumerating anything (`dmesg` shows "device not accepting address, error
  -71"). Linux then retries forever and stalls requests to the whole hub. HIL Lab switches such
  a port off and reports `port_not_enumerating`. Move the board to another port.
- A hub can hang: `uhubctl` then waits forever on every port of it. HIL Lab stops waiting
  after 20 seconds and reports `hub_stuck` against the hub port rather than the board (against
  the hub when it has left USB, or when another of its ports failed too). A second fault
  quarantines the piece, and only then do the boards behind it stop getting jobs. Replug the hub
  (or its upstream cable): on Linux, once the hub enumerates again, HIL Lab checks the
  quarantined hub or port and runs a canary on one board per port, and they return by
  themselves. On a Mac, run `hil lab requalify <piece>`
  ([shared equipment](concepts.md#shared-equipment)).
- Spread boards of one type over more than one hub, so a hub's fault can't take the board type
  out. `hil lab check`, run on each bench host, warns when every board of a type that host
  serves is behind one hub.

### Stress-test a hub before you trust it

Before you put a new hub into service, switch every port off and on many times while boards
enumerate behind it, and watch `dmesg` for errors:

```sh
for i in $(seq 50); do
  for p in 1 2 3 4; do sudo uhubctl -l 1-1.2 -p $p -a cycle -d 5; done
done
dmesg | grep -E "unable to enumerate|cannot enable|error -71" | tail
```

A hub that hangs here will hang under jobs too. Then, during a run, pull the hub's upstream
cable and plug it back in: `hil lab show <agent>/hub:<location>` should show the hub
`suspect` (or `quarantined`, if the pull also failed a job), then `ready` again once a job or
its canaries pass.

## Find the boards { #find-the-identifiers }

`hil init --board <board>` finds the identifiers of every board plugged in and writes
`lab/stations.yaml`. On Linux it names ports by their `/dev/serial/by-id` path, and on macOS and
Windows by `usb:<serial number>`. Boards on switched-off hub ports aren't visible, so
`init` lists those ports. Switch them on with `uhubctl -a on -l <hub> -p <port>` and run `init`
again with `--force`.

`init` tells boards apart by their USB IDs, which the installed drivers supply. The esptool
driver knows the USB-serial bridges on ESP32 boards, and the west driver knows the J-Link on
nRF DKs. A driver package can add its own devices (see
[Writing drivers](writing-drivers.md#usb-devices)).

USB IDs don't say which model a board is, so check what `init` wrote. All J-Links look alike on USB,
whoever made the board. If SEGGER's `JLinkExe` is installed, `init` asks it for their names: it uses
the ones on Nordic boards and leaves out the ones on other makers' boards. When it can't tell
several J-Links apart, it lists them and leaves them out. Pick a board yourself with `--serial`,
which also works for a board `init` doesn't recognize, as long as it has a serial port:

```sh
hil init --force --board nrf9160dk/nrf9160 --serial 960000002
```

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
hil lab check                     # self-checks; with canaries, power-cycle + canary per station
hil run --only hardware
```

`hil lab check` explains the usual problems: missing tools, port permissions, ModemManager,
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
# SIGTERM to hillab alone: a running flash tool gets up to TimeoutStopSec to finish
KillMode=mixed

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now hillab
sudo loginctl enable-linger $USER      # start at boot, without a login
journalctl --user-unit hillab -f   # needs the adm or systemd-journal group
```

`systemctl --user stop hillab` sends SIGTERM, which the daemon handles like Ctrl-C. With
`KillMode=mixed` only the daemon gets it, so a flash tool it's running can finish its write
instead of failing halfway.

A coordinator with no boards of its own, where stations are on agents and jobs run on workers,
can run as a hardened system unit or from the container image instead. See
[Deploying a coordinator](deploying.md).

## A current meter

Idle-current tests, such as the demo's `tests/hil/test_power.py`, need a meter in series with
the board's supply. An INA219 module on the bench host's I2C bus (`driver: ina219`) is the
proven, cheap choice. It needs a 10 Ω shunt and I2C enabled on the host. A Nordic PPK2
(`driver: ppk2`) is experimental: the driver has never run on a PPK2. The wiring, the shunt swap
and zeroing the meter are on the [instruments page](instruments.md#a-current-meter).

## Wiring a button and an LED

The demo's `response` test (`tests/hil/test_response.py`) presses a board's button from the
bench host and times its LED, through two GPIO lines. The wiring, the inventory lines and how to
check them are on the [instruments page](instruments.md#a-button-and-an-led).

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

To check, boot the board once with `hil lab requalify <station> --cycles 1`. `journalctl`
should show `enx024a57000001: Configuring with /etc/systemd/network/10-hillab-board-usbnet.network`,
and nothing from `tailscaled` about deleted ip rules.

## Stress-test the bench

Once the bench passes `hil lab check`, check that it reports lab trouble as `broken`, not
`failed`. Start a hardware run of a test that lasts a few seconds, such as the demo's
`stability` test, and pull a board's USB cable once the test is past boot. The attempt should
end `broken` with a station diagnosis, the job should run again on a sibling station, and the
station should go `suspect`. It stays `suspect` while the cable is out. Plug the cable back
in: within a minute its canary passes and it's `ready` again (or `quarantined` if the canary
fails with the board there). Then do the same with a bench host's network cable if it has a remote
agent.

Then let a hundred hardware runs go by, from a nightly or a loop of `hil run`, and look at
every `failed` job ([tallying a soak](history.md#tallying-a-soak)). Each one should really be the
code's fault.

### Check the boundary between labs

If one coordinator serves more than one lab, check that each lab's admin can't touch the other
lab's stations. Make each lab's admin token with `--lab` and no project
([labs and fair share](labs.md#who-may-use-a-lab)), then try the other lab's stations with it:

```sh
export HILLAB_TOKEN=$(cat ~/tokens/my-bench-admin)
hil lab lease guest-bench/frdm-imx93-a --hold --url https://ci.example.com         # refused
curl -s -X POST -H "Authorization: Bearer $HILLAB_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "boundary check"}' \
  https://ci.example.com/stations/guest-bench~frdm-imx93-a/drain                    # 403 or 404
curl -s -H "Authorization: Bearer $HILLAB_TOKEN" https://ci.example.com/stations    # its own lab only
```

In a URL, a station's `lab/station` id is written with `~` for the `/`. Every change to the other
lab must be refused, and listings must show nothing of it. The same
token must still work on its own lab. The refusals appear in the [audit log](audit-log.md) as
`refused`.

On each agent's host, check that no HIL Lab process listens on anything but loopback:
`sudo ss -ltnp | grep hillab` should show only `127.0.0.1` addresses, or nothing.

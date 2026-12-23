# Add your first board

This guide starts from a project with a plan (`hillab.yaml`) and a green
`hil run` in an emulator (`hil` is an alias for `hillab`). If you don't have those yet,
[Try it, no hardware](quickstart.md) sets them up. You end with one board plugged into the same machine, `hil lab check` passing, and your test running
on the board.

```text
your machine
  ├─ hil run             the plan and the scheduler, in one process
  ├─ build               west or idf.py
  └─ station             lab/stations.yaml
       └─ board          USB: flash tool, console port, no power switch
```

There is still no daemon, no hub and no second machine. The board stays plugged into the machine
you work on. Nothing on this page has a measured time. The first build is the slow part, as in
[Try it, no hardware](quickstart.md).

!!! note "Windows is different"
    `hil run` doesn't run on Windows. See [Windows](#windows-wsl2-or-a-second-machine) before
    you buy or plug in anything.

## What you need

| Item | What it's for | Cheaper or other |
| --- | --- | --- |
| A board on USB, with a data cable | The device under test. An nRF52840 DK and an ESP32-C3 DevKitC are the boards the docs have run | Any board your plan targets. One is enough at this level |
| The board's flash tool | Writes your build to it. Nordic boards: [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util) with its `device` command, and SEGGER J-Link. ESP32: esptool, which `hillab[hardware]` brings | A CMSIS-DAP probe uses pyOCD, also in the extra (see [the bench guide](bench-guide.md#install-the-board-tools)) |
| A plan with a hardware variant | A plain `hil init` writes one. A plan from `hil init --emulated` has none yet: see [Add the board to your plan](#add-the-board-to-your-plan) | |
| A known-good image (optional) | The canary: HIL Lab flashes it to check the board. `hil lab check` has nothing to flash without one | Zephyr's `hello_world`; see [the demo's note](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md) |

You don't need a USB hub. Without one, HIL Lab can't cut the board's power, only reset it; see
[power](#power-driver-none) below. A switching hub is in [A bench on your desk](desk-bench.md).

## Install HIL Lab with the hardware extra

If you installed plain `hillab` for the emulated run, add the extra. It brings esptool, pyOCD and the
libraries a bench uses.

```sh
uv tool install --force "hillab[hardware]"
```

On Windows, use `uv tool install --python 3.12 "hillab[hardware]"`, as in
[Windows](windows.md#install).

## Install the board tools and USB access

=== "Linux"

    Install the tools for your board by following
    [the bench guide](bench-guide.md#install-the-board-tools): nrfutil and J-Link for Nordic DKs,
    nothing extra for ESP32, pyOCD packs for CMSIS-DAP probes.

    Then give yourself serial access, and stop ModemManager from grabbing the board's port. Both
    are in [Set up the host](bench-guide.md#set-up-the-host): `sudo usermod -aG dialout $USER`,
    log out and back in, and `sudo systemctl disable --now ModemManager` (or tell it to ignore
    your boards). Install the udev rules that come with your probe's tools, such as J-Link's.

=== "macOS"

    SEGGER J-Link and `nrfutil` have macOS (arm64) builds. `nrfjprog`, which Nordic has
    deprecated, doesn't, so use `nrfutil`. `esptool` and `pyocd` are Python and come with the
    extra. See [macOS](macos.md#probes-and-flash-tools).

    Boards plugged into a Mac have had little testing, apart from an ESP32-S3 console. Expect
    rough edges.

=== "Windows"

    Follow [Tools and USB drivers](windows.md#tools-and-usb-drivers): nrfutil and J-Link from
    winget, the CP210x or CH34x driver for ESP32 boards, and esptool and pyOCD from the extra.
    These installs belong on the machine the board is plugged into: the Windows PC in the
    [layout below](#windows-wsl2-or-a-second-machine).

## Add the board to your plan {#add-the-board-to-your-plan}

Skip this if your plan already has a `hw` variant, or if you let `hil init --force` write the
plan again in the next step. A plan from `hil init --emulated` needs two changes, here for an
nRF52840 DK. Add the board to the build's targets:

```yaml
    targets: [nrf52840dk/nrf52840, qemu_cortex_m3]
```

and the hardware variant to the test:

```yaml
    variants:
      emu: { provider: qemu, target: qemu_cortex_m3 }
      hw: { provider: lab, requires: { board: nrf52840dk } }
```

An ESP-IDF plan needs only the variant, `hw: { provider: lab }`: the build's chip is the same.

Then run `hil init --board nrf52840dk/nrf52840` (`hil init --chip esp32c3` for ESP-IDF), without `--force`. It keeps your plan and test,
and writes `lab/stations.yaml`: filled in on Linux if the board is plugged in, a template
elsewhere.

## Find the board's identifiers

You need two things from the board: its probe or flash serial number, and its console port.

=== "Linux"

    Plug the board in and run `hil init` again with `--force`. On Linux, it finds the board and
    writes `lab/stations.yaml` for you: the probe serial, a stable console port and the flash
    driver.

    ```sh
    hil init --force --board nrf52840dk/nrf52840
    ```

    `--force` overwrites `hillab.yaml` and your smoke test, so commit them first. If you'd
    rather not overwrite them, find the identifiers by hand and edit the file:

    ```sh
    nrfutil device list                 # DK serial numbers
    ls -l /dev/serial/by-id/            # stable console paths (ttyACM0 changes on replug)
    ```

=== "macOS"

    Plug the board in and run `hil init` again with `--force`. It finds the board and writes
    `lab/stations.yaml` for you: the serial number, the console port as `usb:<serial number>`
    and the flash driver. With `uhubctl` installed (`brew install uhubctl`), it fills in the hub
    port that switches the board's power too.

    ```sh
    hil init --force --board nrf52840dk/nrf52840
    ```

    `--force` overwrites `hillab.yaml` and your smoke test, so commit them first. To find the
    identifiers by hand instead:

    ```sh
    nrfutil device list                       # DK serial numbers
    python -m serial.tools.list_ports -v      # USB serial numbers of the console ports
    ```

=== "Windows"

    Plug the board in and run `hil init` again with `--force`. It finds the board and writes
    `lab/stations.yaml` for you: the serial number, the console port as `usb:<serial number>`
    and the flash driver.

    ```powershell
    hil init --force --board nrf52840dk/nrf52840
    ```

    `--force` overwrites `hillab.yaml` and your smoke test, so commit them first. To find the
    identifiers by hand instead:

    ```powershell
    nrfutil device list
    python -m serial.tools.list_ports -v
    ```

Some boards have several serial ports: an nRF54L15 DK has two. `init` writes the first and names
the others in a comment. If the console stays silent, try the next one.

## Name the console port

Name the console port by the board's USB serial number: `port: usb:<serial number>`. HIL Lab
looks it up every time it opens the port, so the name survives a replug, a different USB port
and, on Windows, a new COM number. This works on Linux, macOS and Windows.

| Form | When |
| --- | --- |
| `usb:000683000001` | The board has one serial port, such as an ESP32 DevKitC |
| `usb:000683000001#1` | The board has several. The number counts from 0, in USB interface order. A J-Link on a Windows PC has two, and the DK's console was the second |
| `COM5` (Windows), `/dev/serial/by-id/...` (Linux) | A fixed name. Also works. A COM name can change when the board moves to another USB port |

`hil lab check` prints what each port resolved to. The full list of forms is in
[serial ports](inventory-format.md#serial-ports).

## Power: driver `none` { #power-driver-none }

Without a switching hub, say so in the inventory:

```yaml
power: { driver: none }
```

`hil init` writes this line for you when it finds no switchable hub. With `none`:

- `t.dut.power.on()`, `off()` and `cycle()` are accepted and do nothing to the board. The
  scaffolded smoke test calls `cycle()` and `off()`, and both are no-ops here. They are logged
  as "no power control".
- After a job, station teardown resets the board instead of powering it off.
- `hil lab check` skips the power-wiring check, because there is no switch to check.
- A board that hangs gets a reset, not a power cut. A wedged board that a reset can't
  recover needs you to replug it.

This is also how a Windows station starts; see [Windows](windows.md#power).

!!! warning "Open question"
    The scaffolded smoke test calls `power.cycle()` before flashing. Reading the code, that is a
    no-op with `driver: none`. No test or doc exercises that sequence on hardware. Not yet
    verified: run the scaffolded test on a board with `driver: none` and confirm that the
    console banner arrives after the flash, with no manual reset.

## The inventory

Here is a complete `lab/stations.yaml` for one nRF52840 DK, with a canary. Replace the serial
numbers with yours, and put the canary image where `image` says (it's relative to this file):

```yaml
lab: my-bench

stations:
  - id: nrf52840dk-a
    labels: { board: nrf52840dk }
    canary: { image: canaries/nrf52840dk.hex, expect: "Hello World", timeout: 20s }
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        serial: "000683000001"             # nrfutil device list
        flash: { driver: west, runner: nrfutil }
        console: { driver: serial, port: "usb:000683000001", baud: 115200 }
        power: { driver: none }
```

An ESP32 board flashes and talks over the same USB-UART, so both use the same port. Open the
console with DTR and RTS released, so opening it doesn't reset the chip:

```yaml
lab: my-bench

stations:
  - id: esp32c3-a
    labels: { board: esp32c3_devkitc }
    devices:
      - role: dut
        target: esp32c3_devkitc/esp32c3
        flash: { driver: esptool, port: "usb:<serial number>", chip: esp32c3 }
        console: { driver: serial, port: "usb:<serial number>", baud: 115200, dtr: false, rts: false }
        power: { driver: none }
```

The station's labels have to match what your plan asks for. `hil init` wrote
`requires: { board: nrf52840dk }` in the hardware variant, so the station needs
`labels: { board: nrf52840dk }`. The [inventory format](inventory-format.md) lists every key.

Check the plan against the inventory:

```sh
hil check
```

The hardware job in the output says which stations can run it. If none can, it says why:

```text
test   smoke:hw [hardware/lab] @ nrf52840dk/nrf52840
    can't run on any station: my-bench/nrf52840dk-a (this host): runner nrfutil needs nrfutil on PATH
```

## Check the lab

```sh
hil lab check
```

With a canary, this runs the driver self-checks, then flashes the canary and waits for its
banner. It prints one line per check. A healthy board looks like this:

```text
my-bench/nrf52840dk-a: ok
  [ok] dut.power: no power control (power: none)
  [ok] dut.flash: west found
  [ok] dut.flash: nrfutil on PATH (runner nrfutil)
  [ok] dut.console: console port usb:000683000001 (/dev/ttyACM0)
  [ok] canary: <message> (<seconds>s)
```

In the `canary` line, `<message>` and `<seconds>` are placeholders: the line carries the
canary's own message and its duration in seconds, such as `(4.2s)`. The `console` line shows
the device the port resolved to. The failures you'll see first are in
[pitfalls](#pitfalls). Without a canary, the last line reads `canary: none configured`, and
nothing is flashed.

!!! note "On Windows"
    [Windows](windows.md#tools-and-usb-drivers) says `hil lab check` checks each station's
    tools and ports once the station file is written. Nobody has recorded `hil lab check`
    output on native Windows with `driver: none`. Not yet verified: run it and compare it to the
    block above.

## Run the test on the board

```sh
hil run --only hardware
```

`--only hardware` runs just the variant that needs a board. A bare `hil run` also runs the
emulated variant, which needs QEMU (see [Try it, no hardware](quickstart.md)). The run builds, flashes,
boots the board, reads its console and prints a result. It exits `0` when the gate passes.

## Verify

Open the report, as in the emulated run. It shows the test's console log, its measurements and the
station it ran on: `hil report` prints where it wrote the report.

You have a green run on hardware when you see:

- `hil run` exits `0`.
- The report shows your test `passed` on `my-bench/nrf52840dk-a`.

## Break something on purpose

With one board there is no sibling to retry on, so a lab failure ends the run `broken`, and a
run that failed only because of the lab exits `3` (incomplete), not `1`. Breaking something on
purpose, with a retry on a second board, is in [A bench on your desk](desk-bench.md#verify). You can
see the split on one board already: unplug its USB cable while `hil run --only hardware` is
running its test. The attempt should end `broken` with a station diagnosis, and the run should
exit `3`.

Not yet verified: on a one-board station, pull the cable mid-test and confirm the attempt is
`broken`, not `failed`, and that the exit code is `3`. The recorded cable-pull drills had a
sibling board to retry on.

## Windows: WSL2 or a second machine { #windows-wsl2-or-a-second-machine }

`hil run` refuses on Windows: the command stops and says to use WSL or a container. What
Windows does run is the agent, which serves the boards plugged into the PC to a coordinator, and
the client commands. That gives two ways to add a board.

**The route that has been verified: a Windows agent and a coordinator on another machine.** A
Windows PC runs `hil agent` for its boards. A Linux or macOS machine runs the coordinator
(`hil daemon`) and your project, and runs the hardware job on the PC's station. This has run
on one Lenovo laptop with an nRF54L15 DK and an ESP32-C6, with the coordinator on Linux. It is
the layout [A bench on your desk](desk-bench.md#windows-layout) builds, and
[Windows](windows.md) has the details. This is not one laptop: you need a second machine that
stays on while you work.

```text
Windows PC                                   Linux or macOS machine
  ├─ hil agent       ── dials out ─────────▶   hil daemon     (coordinator)
  └─ station                                    your project, hil run, hil status
       └─ board (USB)
```

**The route for one machine: WSL2 with usbipd-win.** Install WSL2 and an Ubuntu distribution, pass
the board's USB device through to it with
[usbipd-win](https://learn.microsoft.com/en-us/windows/wsl/connect-usb), and follow the Linux
tabs on this page inside WSL2. Nobody has run this path.

!!! warning "Windows: not yet verified"

    These steps are unverified on Windows:

    - Installing WSL2 (`wsl --install -d Ubuntu`), then installing uv and HIL Lab inside it.
    - Attaching the board to WSL2 with usbipd-win. Microsoft's guide lists `winget install
      usbipd`, then `usbipd list`, `usbipd bind --busid <id>` and `usbipd attach --wsl --busid
      <id>`.
    - Whether the board's serial number and USB interfaces appear inside WSL2 so that
      `usb:<serial number>` resolves, and whether the flash tools work through the pass-through.
    - Running `hil lab check` and `hil run --only hardware` inside WSL2, and the board
      still being usable when Windows replugs it.
    - Docker Desktop on Windows: `hil run` refuses before it looks for a container engine.
    - `hil lab check` with `power: { driver: none }` on native Windows, for a Windows agent.

    What is verified on Windows is the agent and the client commands; see [Windows](windows.md).

If you only have a Windows PC and want a green run with the least risk, use the verified route
and borrow a Linux or macOS machine for the coordinator.

## Pitfalls

These are the messages HIL Lab prints for the usual first-board problems, and what to do.

| You see | Cause and fix |
| --- | --- |
| `[!!] dut.flash: nrfutil on PATH (runner nrfutil)`, or `runner nrfutil needs nrfutil on PATH` from `hil check` | The flash tool isn't installed, or isn't on `PATH`. Install it ([nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util)), then `nrfutil install device`. A tool installed in a shell profile isn't on `PATH` for a service |
| `console port usb:000683000001 does not exist` | The serial number is wrong, or the board isn't on USB. Compare it with `python -m serial.tools.list_ports -v`. On Windows, a bridge with no driver shows up without a COM port |
| `no read/write access to ... (add yourself to the dialout group)` | Linux only. `sudo usermod -aG dialout $USER`, then log out and back in |
| `canary image .../nrf52840dk.hex not found` | The `image` path is relative to the inventory file. Put the image there, or leave `canary` out for now |
| `probe ... not visible to pyocd` or `... to probe-rs` | A CMSIS-DAP or probe-rs station needs a udev rule on Linux. See [the bench guide](bench-guide.md#install-the-board-tools) |
| A new nRF5340 DK won't flash | It ships with AP-Protect on. Unlock it once with `nrfutil device recover --serial-number <J-Link serial>`, which erases the chip. See [nRF DKs](bench-guide.md#nrf-dks) |
| `usb:CHANGE-ME` in a failing check | You didn't fill in the template. See [Find the board's identifiers](#find-the-boards-identifiers) |
| The console opens, and an ESP32 resets | Set `dtr: false, rts: false` on the console, as above |
| Your run is `broken`, not `failed`, on the first try | The lab was at fault, not your code. `hil history --failures` shows the diagnosis and the station |

## Related guides

You have one board on one machine. In [A bench on your desk](desk-bench.md)
the boards move to a bench host that stays on, behind a switching hub, with two of each board,
a canary, and a laptop that leases them. If you want a CI to start the runs instead, that
is [Your bench in CI](bench-in-ci.md). [Platform support](platform-support.md) lists what each OS can do.

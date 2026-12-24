# HIL Lab on Windows

A Windows 11 PC can test the boards plugged into it with `hil run` (`hil` is an alias for `hillab`),
with no other machine. It can also be a bench host, running `hil agent` for a coordinator, and run
the client commands that take `--url` (`hil login`, `submit` and `history`).

The coordinator, workers, sandboxes, `native_sim`, BabbleSim, simulated networks and Yocto need
Linux or macOS. See [platform support](platform-support.md), and
[A bench on your desk](desk-bench.md) for the layout with a coordinator.

CI runs these on Windows: the drivers, serial ports, placement and station locks, local runs with
stand-ins for boards and QEMU, and the client commands.

## `hil run` on Windows

It works as elsewhere: builds, host tests, boards, retries, reports, and a test's teardown after a
timeout or Ctrl-C. What to know:

- **A build runs your plan's command** with `cmd.exe`. Zephyr and ESP-IDF both build this way.
- **ESP-IDF comes from Espressif's installer.** HIL Lab finds the one selected in `eim`, with its
  tools and QEMU, from any terminal.
- **Zephyr's emulated tests need QEMU from winget.** The one in Zephyr SDK 1.0.1 doesn't start on
  Windows. [Try it, no hardware](quickstart.md#2-install-the-toolchain-and-an-emulator) has the
  commands.
- **Times are coarse on Python 3.12.** Windows gives it a clock that ticks about every 16 ms, so a
  boot time or a GPIO response is only that exact. Python 3.13 reads a finer clock: install with
  `uv tool install --python 3.13 "hillab[hardware]"` if a test measures milliseconds.
- **A board belongs to one run at a time**, also when the same PC runs an agent for it.

## What has been tested

On a Lenovo laptop running Windows 11 Pro, `hil run` on its own: a host test, a smoke test on an
nRF54L15 DK and one on an ESP32-C6-DevKitC (images built on Linux), and a test that hung, which was
stopped at its timeout and ran its teardown on the board.

On the same laptop, with Zephyr 4.5.0 and SDK 1.0.1: `hil init` and `hil run` on Zephyr's
`hello_world`, built there and tested on the nRF54L15 DK, and on `qemu_cortex_m3` in QEMU 11.2.0.

With ESP-IDF 6.1.1 from `eim` 0.23.4: `hil init` and `hil run` on the
[demo project](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo), built there.
Its smoke test and Unity tests passed on the ESP32-C6-DevKitC, and in Espressif's QEMU as an ESP32
and an ESP32-C3.

On the same laptop, as an agent of a coordinator on Linux:

- The agent registering over the coordinator's tunnel and reporting its tools, serial ports, USB
  devices and debug probes.
- An nRF54L15 DK flashed with `nrfutil` through its on-board J-Link, its console on one of the
  J-Link's COM ports, and its canary.
- An ESP32-C6-DevKitC flashed with `esptool` through the same COM port as its console (a CP2102N
  bridge).
- A demo plan's smoke tests passing on both boards, with each board's sibling on a Linux host.
- Pulling the nRF54L15 DK's USB cable mid-test. The attempt was reported `broken` and blamed on
  the bench, and the retry passed on the sibling board on a Raspberry Pi.
- Switching a board's power and reading its current through a Shelly plug with the
  [Shelly plug-in](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly).
- Driving other hosts' boards from the laptop: `hil lab flash`, `reset`, `power` and `console`, and
  SSH to a Linux board through `lab forward`.
- Stopping a flash tool that hangs past its timeout, along with every process it started.

## Install

Use Python 3.12 or 3.13 from uv. The Microsoft Store's Python isn't supported: its app alias and its
private copy of `%LOCALAPPDATA%` get in the way of a long-running agent.

=== "uv"

    ```powershell
    winget install astral-sh.uv
    uv tool install --python 3.12 "hillab[hardware]"
    hil --version
    ```

=== "pip"

    ```powershell
    py -3.12 -m venv C:\hillab\venv
    C:\hillab\venv\Scripts\pip install "hillab[hardware]"
    C:\hillab\venv\Scripts\hillab --version
    ```

Install the HIL Lab version the coordinator runs, and upgrade the two together: `uv tool
upgrade hillab`, or for the venv, `C:\hillab\venv\Scripts\pip install -U "hillab[hardware]"`.

HIL Lab keeps its home and saved login in `%LOCALAPPDATA%\hillab`, and its station locks in
`%TEMP%`.

!!! note "Installing over SSH"
    In an SSH session, uv can fail to link its Python into a new environment with
    "os error 448". Make the environment from the interpreter's full path, with copies instead
    of links, then install into it:

    ```powershell
    & (uv python find 3.12) -m venv --copies C:\hillab\venv
    uv pip install --python C:\hillab\venv\Scripts\python.exe "hillab[hardware]"
    ```

    `hillab` is then `C:\hillab\venv\Scripts\hillab.exe`, as with the pip install above.

## Tools and USB drivers

`hil agent` finds these tools by their Windows names (`JLink.exe`, `nrfutil.exe` and so on)
on `PATH`, then in SEGGER's install folder and `~\.nrfutil\bin`:

| For | Install | USB driver |
| --- | --- | --- |
| nRF DKs | `winget install NordicSemiconductor.nrfutil`, then `nrfutil install device` | SEGGER's J-Link driver, which comes with J-Link |
| J-Link | `winget install NordicSemiconductor.JLink` (SEGGER's J-Link software) | Installed with it |
| ESP32 boards | `esptool` comes with `hillab[hardware]` | The bridge's: Silicon Labs CP210x, or WCH CH34x |
| CMSIS-DAP probes (MCU-Link, DAPLink) | `pyocd` comes with `hillab[hardware]` | WinUSB, which Windows loads for CMSIS-DAP v2 by itself |
| probe-rs | Its Windows installer | As for the probe |

For a CP210x bridge, Windows Update may offer the driver under **Settings > Windows Update >
Advanced options > Optional updates**; otherwise install Silicon Labs' "CP210x Universal Windows
Driver". Until a bridge has its driver it shows up without a COM port. You shouldn't need Zadig.

`nrfutil device list` and `uvx --from pyserial pyserial-ports -v` show what's plugged in. Once
the station file is written, `hil lab check` checks each station's tools and ports.

## Stations on Windows

### Console ports

Name a console port by the board's USB serial number, `port: usb:<serial number>`. It keeps
working when Windows gives the board another COM number, which happens when it moves to another
USB port. `port: COM5` works too.

A board with more than one serial port (a J-Link has two) needs the port's index, counted from
0 in USB interface order: `usb:001057753045#1` is the second. Both forms are listed by:

```powershell
uvx --from pyserial pyserial-ports -v
```

Windows lets one program open a COM port at a time. When a board is flashed through its console
port, as an ESP32 is with esptool, HIL Lab closes the console for the flash and opens it again
afterwards.

`hil init` finds the boards plugged in and writes `usb:<serial number>` for each. A device with no
serial number of its own is named by its COM port instead, which can change when you plug it in
elsewhere. A board with several COM ports gets the first, `#0`, with the others in a comment. The
nRF54L15 DK below gets `#1`, where its console is.

An nRF54L15 DK and an ESP32 devkit, as a station file on Windows. The agent reads every station
file in its inventory folder, `lab\` in the example below:

```yaml
stations:
  - id: nrf54l15dk-a
    labels: { board: nrf54l15dk }
    canary: { image: canaries/nrf54l15dk.hex, expect: "Hello World", timeout: 30s }
    devices:
      - role: dut
        target: nrf54l15dk/nrf54l15/cpuapp
        flash: { driver: west, runner: nrfutil, serial: "1057753045" }
        console: { driver: serial, port: "usb:001057753045#1", baud: 115200 }
        power: { driver: none }

  - id: esp32c6-a
    labels: { board: esp32c6_devkitc }
    devices:
      - role: dut
        target: esp32c6_devkitc/esp32c6/hpcore
        flash: { driver: esptool, port: "usb:D2579F394659ED119AD3B9301D62BC44", chip: esp32c6 }
        console: { driver: serial, port: "usb:D2579F394659ED119AD3B9301D62BC44", baud: 115200, dtr: false, rts: false }
        power: { driver: none }
```

Without `west` on the bench host, the `west` driver programs the build's `.hex` with the
runner's own tool (`nrfutil device program`).

### Power

`uhubctl` can't turn USB hub ports off on Windows, and `hil lab check` says so for a
station that uses it. Start a Windows station with `power: { driver: none }`. Flashing, the
console and resets all work. A board that hangs gets a reset instead of a power cut, and its
canary runs without a power cycle.

To cut a board's power, plug it into a network-controlled outlet such as a Shelly plug and use
the [Shelly plug-in](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly). It
needs nothing but Python, so it runs unchanged on Windows.

## Run the agent as a scheduled task

A scheduled task that starts at boot runs the agent under your own account, with no extra
software. HIL Lab ships the files in
[`deploy/agent/windows/`](https://github.com/hillab-dev/hillab/tree/main/deploy/agent/windows).

Make a folder for the agent, such as `%LOCALAPPDATA%\hillab-agent`, with the station files in
`lab\`, and copy `run-hillab.cmd` and `install-task.ps1` into it. Put the agent's settings in
`agent.env` there, readable only by your account. The format is the same on every system
([the example](https://github.com/hillab-dev/hillab/blob/main/deploy/agent/hillab.env.example)):

```bat
HILLAB_AGENT_TOKEN=...
HILLAB_ARGS=agent --coordinator https://hillab.example.com --name bench-win --inventory lab
```

`run-hillab.cmd` reads `agent.env`, starts `hillab %HILLAB_ARGS%`, and starts it again 10 seconds
after it stops:

```bat title="deploy/agent/windows/run-hillab.cmd"
--8<-- "deploy/agent/windows/run-hillab.cmd"
```

Its `PATH` line is there because a task doesn't read your shell's settings: it adds the folder
where winget puts `nrfutil`. If you installed HIL Lab with pip or over SSH, put its folder on
`PATH` too. Either write the full path, `C:\hillab\venv\Scripts\hillab.exe`, in place of
`hillab`, or give the whole `PATH` in `agent.env`. Write it out in full there, because
`%PATH%` and other variables aren't expanded:

```bat
PATH=C:\hillab\venv\Scripts;C:\Windows\system32;C:\Windows;C:\Windows\System32\WindowsPowerShell\v1.0
```

Then register the task, from PowerShell in that folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-task.ps1
```

```powershell title="deploy/agent/windows/install-task.ps1"
--8<-- "deploy/agent/windows/install-task.ps1"
```

The script stops if a task of that name exists. To replace one, stop it and remove it first, with
`Stop-ScheduledTask` and `Unregister-ScheduledTask`.

`-LogonType S4U` runs the task without storing your password, whether or not you're signed in.
`whoami` gives the account name Windows expects. The restart settings cover the task failing to
start; the script's loop covers the agent stopping. HIL Lab has no Windows service of its own:
the task already starts at boot with nobody signed in, and needs no stored password.

These files run the agent of a Windows 11 laptop (25H2) with an nRF54L15 DK and an ESP32-C6. After
a reboot the agent started 17 seconds after Windows did, and the nRF54L15 DK was flashed and passed
its canary before anyone signed in. After the agent was killed, the script started it again 11
seconds later. `hillab` was found both ways: installed by `uv tool install` on the user's `PATH`,
and in a venv through `PATH` in `agent.env`.

!!! warning "Windows: not yet verified"
    Another Windows machine, such as a mini PC.

Stop the PC from sleeping, or the agent drops its link and the coordinator counts it as lost:

```powershell
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
```

On a laptop, also set what closing the lid does (**Control Panel > Power Options**).

The agent dials out to the coordinator and listens on nothing, so Windows Firewall needs no
rule for it.

## Known gaps

- Heavy builds can slow down an agent on the same PC. Three ESP-IDF builds at once made one lose
  touch with its coordinator, and its board failed a check. Don't build on a PC that's serving
  boards to others, or drain its stations first.
- No coordinator, workers or sandboxes, and no simulation but QEMU; see the top of this page.
- No USB hub power switching. Only a network-controlled outlet can cut a board's power.
- Windows on ARM and Windows 10 aren't supported. `hil agent` starts there, and logs a warning, as
  it does with Python 3.11 or the Microsoft Store's Python.
- CMSIS-DAP probes, probe-rs and CH34x bridges haven't been tried on a Windows bench host yet.
- A cable-pull drill needs a real pull. Windows won't disable a USB device while one of its COM
  ports is open: `pnputil /disable-device` puts it off until the next restart instead.

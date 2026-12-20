# HIL Lab on Windows

A Windows 11 PC can be a bench host: it runs `hillab agent` for the boards plugged into it, and
the CLI's client commands that take `--url` (`hillab login`, `submit` and `history`) against a
coordinator. `hillab status` and `hillab logs` read this machine's own home, so they have nothing to show there unless you run them against one. `hillab run`, a local run, stops entirely on Windows. See [platform support](platform-support.md) and [Level 3](level-3-desk-bench.md) for the layout. The coordinator, workers, builds, sandboxes and simulation need Linux or macOS. On
Windows those commands stop and tell you to use WSL or a container.

CI runs the agent-side tests on Windows: the drivers, serial ports, placement, station locks and
the client commands that take `--url`.

## What has been tested

On a Lenovo laptop running Windows 11 Pro, as an agent of a coordinator on Linux:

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
- Stopping a flash tool that hangs past its timeout, along with every process it started.

## Install

Use Python 3.12 from uv. The Microsoft Store's Python isn't supported: its app alias and its
private copy of `%LOCALAPPDATA%` get in the way of a long-running agent.

=== "uv"

    ```powershell
    winget install astral-sh.uv
    uv tool install --python 3.12 "hillab[hardware]"
    hillab --version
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

`hillab agent` finds these tools by their Windows names (`JLink.exe`, `nrfutil.exe` and so on)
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

`nrfutil device list` and `python -m serial.tools.list_ports -v` show what's plugged in. Once
the station file is written, `hillab lab check` checks each station's tools and ports.

## Stations on Windows

### Console ports

Name a console port by the board's USB serial number, `port: usb:<serial number>`. It keeps
working when Windows gives the board another COM number, which happens when it moves to another
USB port. `port: COM5` works too.

A board with more than one serial port (a J-Link has two) needs the port's index, counted from
0 in USB interface order: `usb:001057753045#1` is the second. Both forms are listed by:

```powershell
python -m serial.tools.list_ports -v
```

Windows lets one program open a COM port at a time. When a board is flashed through its console
port, as an ESP32 is with esptool, HIL Lab closes the console for the flash and opens it again
afterwards.

`hillab init` can't detect boards on Windows, because detection reads Linux's sysfs. It writes
a template whose ports are `usb:CHANGE-ME`, for you to fill in.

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

`uhubctl` can't turn USB hub ports off on Windows, and `hillab lab check` says so for a
station that uses it. Start a Windows station with `power: { driver: none }`. Flashing, the
console and resets all work. A board that hangs gets a reset instead of a power cut, and its
canary runs without a power cycle.

To cut a board's power, plug it into a network-controlled outlet such as a Shelly plug and use
the [Shelly plug-in](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly). It
needs nothing but Python, so it runs unchanged on Windows.

## Run the agent as a scheduled task

A scheduled task that starts at boot runs the agent under your own account, with no extra
software. This setup has been tested with nrfutil, J-Link and esptool.

Make a folder for the agent, such as `%LOCALAPPDATA%\hillab-agent`, with the station files in
`lab\`. Put the agent's token in `agent.env` there, one line that only your account can read:

```bat
HILLAB_AGENT_TOKEN=...
```

Beside it, `run-agent.cmd` starts the agent, and starts it again 10 seconds after it stops:

```bat
@echo off
cd /d %LOCALAPPDATA%\hillab-agent
for /f "usebackq tokens=1,* delims==" %%a in ("agent.env") do set "%%a=%%b"
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
:run
hillab agent --coordinator https://hillab.example.com --name bench-win --inventory lab >> agent.log 2>&1
powershell -NoProfile -Command Start-Sleep 10
goto run
```

The `PATH` line is there because a task doesn't read your shell's settings: it adds the folder
where winget puts `nrfutil`. If you installed with pip or over SSH, write the full path,
`C:\hillab\venv\Scripts\hillab.exe`, instead of `hillab`.

Then register the task from PowerShell:

```powershell
$dir = "$env:LOCALAPPDATA\hillab-agent"
$action = New-ScheduledTaskAction -Execute $env:ComSpec -Argument "/c `"$dir\run-agent.cmd`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName "HIL Lab agent" -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal
Start-ScheduledTask -TaskName "HIL Lab agent"
```

`-LogonType S4U` runs the task without storing your password, whether or not you're signed in.
Use `whoami` for the account: it gives the name Windows expects. The restart settings cover the
task failing to start; the script's loop covers the agent stopping.

Stop the PC from sleeping, or the agent drops its link and the coordinator counts it as lost:

```powershell
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
```

On a laptop, also set what closing the lid does (**Control Panel > Power Options**).

The agent dials out to the coordinator and listens on nothing, so Windows Firewall needs no
rule for it.

## Known gaps

- Only the agent and the client commands run on Windows; see the top of this page.
- No USB hub power switching. Only a network-controlled outlet can cut a board's power.
- `hillab init` doesn't detect boards.
- Windows on ARM and Windows 10 aren't supported.
- CMSIS-DAP probes, probe-rs and CH34x bridges haven't been tried on a Windows bench host yet.
- A cable-pull drill needs a real pull. Windows won't disable a USB device while one of its COM
  ports is open: `pnputil /disable-device` puts it off until the next restart instead.

# Level 3: A bench on your desk

This is the third of five [levels](levels.md). You start with one board on your own machine
([Level 2](level-2-first-board.md)). You finish with a bench host that stays on: boards that stay
plugged in behind a hub that can switch their power, two of each kind so a lab failure retries
on the other one, a canary on every station, and your laptop leasing a board to flash it and open
its console. You'll also have pulled a cable on purpose and watched HIL Lab call it `broken`,
not `failed`. The commands below use `hil`, an alias for `hillab`.

```text
your laptop                         bench host (stays on)
  ├─ hil lab lease/flash/console       ├─ hil agent         serves the stations, dials out
  └─ hil run, status, history          ├─ hil daemon        the coordinator (here, or elsewhere)
                                       └─ switching USB hub
                                            ├─ board A1   board A2     two of each kind
                                            └─ board B1   board B2
```

[Building a bench](bench-guide.md) is the Linux and Raspberry Pi reference: tool installs, udev
rules, hubs, meters. This page picks a host, lays out the pieces and links to the reference for the
detail. Nothing here has a measured time.

## Choose a bench host

Any of these can be the host. What each can do, and how well it's been tried:

| Host | Cost | Switching a board's power | Instruments | Effort | Tried |
| --- | --- | --- | --- | --- | --- |
| Raspberry Pi | Lowest | A hub that switches per port, through `uhubctl`. The Pi's own ports switch only all together | GPIO and INA219 current meter on the Pi's header | Lowest: the reference bench, and the bench guide is written for it | Pi 4 and Orange Pi 5. A Pi 5 hasn't been recorded |
| Linux mini PC | Low | The same hub and `uhubctl` | No GPIO header. The docs' GPIO and INA219 wiring is for a Pi's header | Low | A Beelink x86 box |
| Mac mini | Higher | The same hub, with `uhubctl` from Homebrew | None. The GPIO and I2C libraries are Linux-only | Highest of the three Unix hosts: no service unit ships, and you must stop it sleeping | `uhubctl` and a console on a MacBook. No Mac mini, and no flash-and-run drill |
| Windows mini PC | Low to medium | None through a hub. A network-controlled outlet (a Shelly plug) can cut power | None | Medium, and it needs a coordinator on another machine | A Windows 11 laptop, not a mini PC |

Cost is relative: the docs don't price any of these. Pick the one you already own. Two things
decide most of it:

- **Do you want power-cycling?** Then the host needs a hub that really switches each port, and
  `uhubctl`. That works on Linux and macOS, never on Windows.
- **Windows** can serve its boards, but it can't be the coordinator, and `hil run` refuses on
  it. It needs a Linux or macOS machine for the coordinator. See the
  [Windows layout](#windows-layout).

## What you need

| Item | What it's for | Cheaper or other |
| --- | --- | --- |
| A bench host from the table | Runs the agent (and, in one layout, the coordinator), the flash tools and the boards' consoles | The machine you already have that can stay on |
| Two of each board type | A lab failure is retried on the sibling. Without one, a lab failure ends the run `broken` with nothing to retry on | Start with two of one kind. Add more later |
| A USB hub that switches each port (uhubctl "ppps") | Power-cycles a board without relays, and recovers a wedged USB-serial chip | No hub: `power: { driver: none }`. You lose power cycling, and a board that hangs gets a reset |
| Short USB data cables | One per board | |
| A canary image for each board type | HIL Lab flashes it to check a board it suspects, and writes it back after every job | Zephyr's `hello_world` ([how the demo builds it](https://github.com/hillab-dev/hillab/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md)) |
| A second machine that stays on (only if the host is Windows) | The coordinator | A Linux box, or your Mac. A laptop that sleeps makes a poor coordinator |
| Your laptop | `hil lab lease`, `flash`, `console` | |

Most USB hubs can't switch ports. Choose one by reading
[Choose a hub](bench-guide.md#choose-a-hub) and
[uhubctl's list](https://github.com/mvp/uhubctl#compatible-usb-hubs); the VIA VL817 is the hub
the reference bench uses. Read [Things to know about hubs](bench-guide.md#things-to-know-about-hubs)
before you plug boards in: a 7-port hub is often two chips, and the numbers on its case don't
match `uhubctl`'s port numbers.

A hub is shared by every board plugged into it. When it hangs, HIL Lab blames the hub instead of
quarantining each board behind it, and holds their jobs until the hub is back
([shared equipment](concepts.md#shared-equipment)). `hil lab equipment` shows the tree.

## Pick a layout

Boards are served to the scheduler in one of two ways.

| Layout | What runs on the bench host | Leasing from your laptop |
| --- | --- | --- |
| **A. One box.** The host is the coordinator and owns the stations | `hil daemon` with the inventory in `lab/` | No. A station the coordinator serves itself can't be leased from another machine. Run `hil lab lease` on the host, over ssh |
| **B. Agent and coordinator.** The host runs an agent. The coordinator is the host itself, or another machine | `hil agent` with the inventory | Yes, through the coordinator, from any machine that reaches its URL |

Layout A is the smallest, and the [bench guide](bench-guide.md) and
[running a lab](operating.md) describe it. Layout B is for leasing from your laptop, and it is
the only one a Windows host can use. [Remote stations and workers](remote-agent.md) covers it. If
you want leasing and have one box, run the agent and the coordinator on that box, and point the
agent at `http://127.0.0.1:8470`. That setup was started once by hand on a Mac, and the agent
registered. Not yet verified: do a full hardware run on a bench host with both on it.

## Steps

### 1. Set up the host

Set up the host for your operating system, then install the board tools. The tabs say what
differs; the Linux bench guide has the detail.

=== "Raspberry Pi"

    1. Install HIL Lab with the hardware extra, and the framework your projects build with, as in
       [Set up the host](bench-guide.md#set-up-the-host). A host that only flashes and tests
       needs less.
    2. Install `uhubctl` and give yourself serial access: `sudo apt install uhubctl`, then
       `sudo usermod -aG dialout $USER`. Log out and back in.
    3. Stop ModemManager from grabbing new `ttyACM` ports, which it does for a few seconds after
       they appear: `sudo systemctl disable --now ModemManager`.
    4. Install the board tools: [nRF DKs](bench-guide.md#nrf-dks),
       [ESP32 DevKitC](bench-guide.md#esp32-devkitc), CMSIS-DAP probes, probe-rs.
    5. Don't put switched boards on the Pi's own USB ports. They switch only all together. Use
       the hub, and let HIL Lab switch it without root with the udev rule in
       [Let HIL Lab switch ports without root](bench-guide.md#let-hil-lab-switch-ports-without-root).

=== "Linux mini PC"

    The same as the Raspberry Pi tab. x86 needs nothing different. The one difference is
    the missing GPIO header: the docs' button, LED and INA219 wiring is for a Pi's. Boards, a
    hub and consoles work as on the Pi.

    A host that stays on needs one more thing: don't let it sleep. A sleeping host stops
    heartbeating; see [Keep it awake](#keep-it-awake).

=== "Mac mini"

    1. Install HIL Lab with the hardware extra. Install the board tools from the vendors: J-Link
       and `nrfutil` have macOS (arm64) builds, `nrfjprog` doesn't. See
       [macOS](macos.md#probes-and-flash-tools).
    2. Install `uhubctl` with `brew install uhubctl`. It needs no root. Hubs are named from
       macOS's location IDs (`20-1.3`, not Linux's `1-1.3`): read them from `uhubctl`.
    3. Name console ports with `usb:<serial number>`. macOS has no `/dev/serial/by-id`.
    4. If the Application Firewall is on, allow incoming connections for the Python that runs the
       daemon or agent. An agent dials out and needs no inbound rule; a coordinator listening on
       the network does. Not yet verified: run an agent and a coordinator on a Mac with the firewall on.

    Boards plugged into a Mac have had little testing. Pulling a board's power or cable mid-test
    hasn't been tried on a macOS bench host. Hub power switching on macOS is documented in
    [macOS](macos.md#usb-hub-power).

=== "Windows mini PC"

    1. Install Python 3.12 from uv and HIL Lab: `uv tool install --python 3.12 "hillab[hardware]"`.
       Install the same HIL Lab version the coordinator runs. See [Windows](windows.md#install).
    2. Install the board tools and USB drivers:
       [Tools and USB drivers](windows.md#tools-and-usb-drivers). A CP210x bridge may need its
       driver from Windows Update or Silicon Labs, and shows up without a COM port until it has
       it.
    3. A Windows host has no hub power switching. Use `power: { driver: none }`, or a
       network-controlled outlet with the
       [Shelly plug-in](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly).
       See [Power](windows.md#power).

    !!! warning "Windows: not yet verified"

        Everything above is verified on one Windows 11 laptop, not on a mini PC. These steps are
        unverified on Windows:

        - A Windows mini PC as the bench host, and Windows 11 versions other than 25H2.
        - CMSIS-DAP probes, probe-rs and CH34x bridges on a Windows bench host. The Zadig and
          WinUSB remark in [Windows](windows.md#tools-and-usb-drivers) has no test behind it.
        - The scheduled task below on a second machine, and after a reboot with nobody signed in.
        - Whether `powercfg` keeps the agent connected (see [Keep it awake](#keep-it-awake)).
        - A coordinator in WSL2 with a Windows agent connecting to it.
        - `hil lab console`, `lab flash` and `lab forward` from a Windows laptop.

### 2. Plug the boards in behind the hub

Plug the hub into the host, and each board's data cable into the hub. Two boards of each kind
go on different hub ports. Note which port each board is on: you'll write it into the inventory.

On Linux and macOS, `uhubctl` lists the hubs and their ports. Map the ports by switching one
off at a time, and seeing which board goes dark. That check, and the udev rule that lets HIL
Lab switch a port without root, are in the bench guide:
[Things to know about hubs](bench-guide.md#things-to-know-about-hubs).

Leave `off_time` alone. A port stays off at least 5 s before power returns, which keeps an nRF
DK's J-Link from enumerating without its serial port.

### 3. Find each board's identifiers

On Linux, `hil init --force` finds every board plugged in and writes `lab/stations.yaml`,
including the hub port. It overwrites `hillab.yaml` and your smoke test too, so commit them
first. Boards on switched-off hub ports aren't visible, so switch them on
first ([Find the boards](bench-guide.md#find-the-identifiers)). On macOS and Windows `init` writes a
`usb:CHANGE-ME` template, so find the serial numbers yourself:

```sh
nrfutil device list                       # probe serial numbers
python -m serial.tools.list_ports -v      # USB serial numbers of the console ports
```

### 4. Write the inventory, with two of each board

Two stations with the same `board` label are siblings: a plan that asks for
`requires: { board: nrf52840dk }` can run on either, and a lab failure on one is retried on the
other. Give each station its own serial, console port and hub port, and give each a canary.

```yaml
# lab/stations.yaml
lab: desk-bench

stations:
  - id: nrf52840dk-a
    labels: { board: nrf52840dk }
    canary: { image: canaries/nrf52840dk.hex, expect: "Hello World", timeout: 20s }
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        serial: "000683000001"
        flash: { driver: west, runner: nrfutil }
        console: { driver: serial, port: "usb:000683000001", baud: 115200 }
        power: { driver: uhubctl, hub: "1-1", port: 1 }

  - id: nrf52840dk-b
    labels: { board: nrf52840dk }
    canary: { image: canaries/nrf52840dk.hex, expect: "Hello World", timeout: 20s }
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        serial: "000683000002"
        flash: { driver: west, runner: nrfutil }
        console: { driver: serial, port: "usb:000683000002", baud: 115200 }
        power: { driver: uhubctl, hub: "1-1", port: 2 }
```

Replace the serial numbers, the hub (`uhubctl` prints it: `1-1` on a Pi's hub, `20-1.3` style on
a Mac) and the ports. The canary's `image` is relative to this file. For an ESP32 board, copy
the station from [Level 2](level-2-first-board.md#the-inventory) and change `power` to the hub
port. For a station without a hub, `power: { driver: none }` is still fine; the rest of this page
works, with resets in place of power cycles.

A board whose console runs through a bridge with its own power, like the FRDM-IMX93's debug
port, takes `powers_console: false` on the `uhubctl` driver. See the
[`uhubctl` driver](inventory-format.md#uhubctl).

On a Windows host the `power` line is `{ driver: none }`, as in [Windows](windows.md#console-ports),
whose station file you can copy.

### 5. Check the bench

```sh
hil lab check
```

For each station this runs the driver checks, switches the board's power off and on to prove
the hub port in the inventory powers that board, then flashes the canary and waits for its
banner. The wiring check catches a swapped cable: the hub port exists, but it switches another
board. Run `hil lab check` again whenever you move or recable the bench. `--no-wiring` skips
the power check.

### 6. Start the coordinator and the agent

=== "Layout A: one box"

    Point `<home>/config.yaml` on the bench host at the inventory, and start the daemon.

    ```yaml
    # <home>/config.yaml  (default home: ~/.local/share/hillab)
    inventory: /home/you/bench/lab    # the lab/ folder from step 4
    ```

    Polling a repo for pushes is optional here and arrives at [Level 4](level-4-ci.md).

    ```sh
    hil daemon                       # queue, scheduler and health checks
    hil status                       # the queue, the stations and recent runs
    ```

    The daemon reads the inventory from `inventory:` in `config.yaml`, or from `-i`
    ([where HIL Lab finds it](inventory-format.md#where-hil-lab-finds-it)). While it runs,
    `hil run` on the host hands work to it and streams the output.

=== "Layout B: agent and coordinator"

    On the machine that is the coordinator, listen on the network and make a token with the
    `agent` scope:

    ```yaml
    # <home>/config.yaml on the coordinator
    repos:
      - url: git@github.com:you/your-app.git
        poll_interval: 60s
    api:
      listen: 0.0.0.0:8470
    ```

    ```sh
    hil daemon                                    # keep it running: see "Keep it running"
    hil token create bench1 --scope agent         # the secret is printed once
    ```

    On the bench host, start the agent with its inventory. The token goes in the environment,
    never on the command line:

    ```sh
    export HILLAB_AGENT_TOKEN=...                 # from the coordinator
    hil agent -i lab/ --coordinator http://ci-host:8470
    ```

    The agent dials out and opens one WebSocket to the coordinator. The bench host listens only
    on its own localhost, so it needs no inbound port. The coordinator and the agent must run the
    same HIL Lab version: the agent protocol changes between versions. Run the agent with the
    same `--home` as anything else on that host, so they share its station locks.

    Check that it registered, on the coordinator:

    ```sh
    hil status
    hil lab list
    ```

    `status` shows the agent and its stations, and the agent's host profile (which tools it has
    and which hardware it reaches):

    ```text
      agent   bench1   ok   tunnel  seen 2s ago  4 stations
              linux/arm64; reaches gpio, i2c, probe, serial, usb; has nrfutil 9.0.0, JLinkExe, ...
    ```

    From then on `hil lab lease`, `lab requalify` and `run` on the coordinator use the remote
    stations too. See [remote stations and workers](remote-agent.md#set-up-an-agent).

    Use a name you can recognise for each host (`--name`, the host name by default). An agent's
    name belongs to the token that first registers it.

### 7. Run on the bench

On the coordinator host (the bench host in layout A), run:

```sh
hil run --only hardware
```

`hil run` has no `--url`: it runs on the machine it's on. From your laptop, use
`hil submit --url` ([Level 4](level-4-ci.md)) or lease a station ([Work from your
laptop](#work-from-your-laptop)).

A plan with `requires: { board: nrf52840dk }` runs on one of the two stations. That is your first
green run on the bench. With the daemon running, `hil run` hands the work to it, so a push
and a person don't fight over a board.

## Keep it running

A bench host that you reboot, or that you log out of, needs its daemon or agent to start by
itself. Use your system's service manager.

=== "Raspberry Pi"

    Use a systemd user unit, with lingering so it starts at boot without a login. For the
    daemon, the unit in
    [Run the daemon as a service](bench-guide.md#run-the-daemon-as-a-service) is the reference:
    `ExecStart=%h/.local/bin/hillab daemon`, its `PATH` and its `Environment=` lines for
    ZEPHYR_BASE and the SDK, and `sudo loginctl enable-linger $USER`.

    No agent unit ships with HIL Lab. An agent unit adapted from the daemon's, with the token
    in an `EnvironmentFile`, would look like this. Not yet verified: run it on a real host,
    because nothing runs it today.

    ```ini
    # ~/.config/systemd/user/hillab-agent.service
    [Unit]
    Description=HIL Lab agent
    After=network-online.target

    [Service]
    # HILLAB_AGENT_TOKEN=...  one line, mode 0600
    EnvironmentFile=%h/.config/hillab/agent.env
    # nrfutil, JLink and west must be on this PATH; the unit doesn't read your shell profile
    Environment=PATH=%h/.local/bin:%h/zephyrproject/.venv/bin:/usr/local/bin:/usr/bin:/bin
    ExecStart=%h/.local/bin/hillab agent -i %h/bench/lab --coordinator http://ci-host:8470
    Restart=on-failure
    TimeoutStopSec=60

    [Install]
    WantedBy=default.target
    ```

    ```sh
    systemctl --user daemon-reload
    systemctl --user enable --now hillab-agent
    sudo loginctl enable-linger $USER
    journalctl --user-unit hillab-agent -f
    ```

=== "Linux mini PC"

    The same as the Raspberry Pi tab: a systemd user unit, and `loginctl enable-linger`. A bench
    of boards only is a user unit's job. A coordinator with no boards, that serves its
    stations through agents and runs jobs on workers, can run as a hardened system unit or a
    container instead. See [Deploying a coordinator](deploying.md).

=== "Mac mini"

    HIL Lab ships no launchd file. A launchd user agent that starts at login is the natural fit,
    and `caffeinate` in front keeps the Mac awake while it runs. The files below were loaded on an
    Apple-silicon MacBook (macOS 27) against a coordinator on the same machine, with fake
    stations. They haven't run on a Mac mini or with a real board.

    `~/bench/run-agent.sh`, mode 0700, with the token in a file only you can read:

    ```sh
    #!/bin/sh
    # nrfutil, JLink and west must be on this PATH; launchd doesn't read your shell profile
    export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    export HILLAB_AGENT_TOKEN="$(cat "$HOME/bench/agent.token")"
    exec "$HOME/.local/bin/hillab" agent -i "$HOME/bench/lab" --coordinator http://ci-host:8470
    ```

    `~/Library/LaunchAgents/local.hillab.agent.plist` (the `Label` is yours to choose; replace
    `YOU`):

    ```xml
    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0">
    <dict>
        <key>Label</key>
        <string>local.hillab.agent</string>
        <key>ProgramArguments</key>
        <array>
            <string>/usr/bin/caffeinate</string>
            <string>-s</string>
            <string>/Users/YOU/bench/run-agent.sh</string>
        </array>
        <key>RunAtLoad</key>
        <true/>
        <key>KeepAlive</key>
        <true/>
        <key>ThrottleInterval</key>
        <integer>10</integer>
        <key>StandardOutPath</key>
        <string>/Users/YOU/bench/agent.log</string>
        <key>StandardErrorPath</key>
        <string>/Users/YOU/bench/agent.log</string>
    </dict>
    </plist>
    ```

    ```sh
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.hillab.agent.plist
    ```

    `plutil -lint` accepts the file, and `launchctl bootstrap` loaded it. The agent registered
    with the coordinator, and after the agent process was killed, launchd started it again
    within the 10 s throttle and it registered again. `caffeinate -s` held a system-sleep
    assertion on the agent's behalf. That assertion only holds on AC power, which a Mac mini
    always has.

    A launchd user agent runs while you are logged in, so after a reboot the agent starts when
    you log in, not before. Not yet verified: that the agent stays connected through a long idle
    stretch, and a bench host that logs in automatically after a power cut.

=== "Windows mini PC"

    Run the agent as a scheduled task that starts at boot, under your own account. The recipe
    (a folder with `agent.env` and `run-agent.cmd`, then `Register-ScheduledTask` with an S4U
    principal) is in
    [Run the agent as a scheduled task](windows.md#run-the-agent-as-a-scheduled-task). It has
    been run on one laptop with nrfutil, J-Link and esptool.

    `run-agent.cmd` runs `hil agent --coordinator https://hillab.example.com --name bench-win
    --inventory lab` and starts it again 10 seconds after it stops. The agent dials out and
    listens on nothing, so Windows Firewall needs no rule.

    The scheduled task has run on one laptop only; see the warning in
    [step 1](#1-set-up-the-host).

## Keep it awake

HIL Lab has no sleep handling. A sleeping host stops heartbeating. After 15 s the coordinator
marks the attempt `broken` with `agent_unreachable`, retries it elsewhere, and its free stations
go `suspect`. When the agent is back, each suspect station gets a canary through the agent, and
goes `ready` ([when the network fails](remote-agent.md#when-the-network-fails)). A bench that
sleeps overnight recovers, but a run that starts while it sleeps doesn't pass.

Stop the host from sleeping:

=== "Raspberry Pi"

    A Pi running headless doesn't sleep on its own. Not yet verified: check with
    `systemctl status sleep.target` on your image, and that nothing suspends it.

=== "Linux mini PC"

    A desktop install may suspend. Mask the sleep targets:

    ```sh
    sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
    ```

    Not yet verified: this is systemd's own mechanism, not something HIL Lab documents or tests.

=== "Mac mini"

    `sudo pmset -a sleep 0` turns system sleep off, and `caffeinate -s` (in the launchd file
    above) holds it off while a command runs, on AC power only. Not yet verified: that the
    agent stays connected through a long idle stretch with these settings; HIL Lab gives no
    command line for this. An agent on a sleeping Mac drops its link, and the
    coordinator counts it as lost.

=== "Windows mini PC"

    ```powershell
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    ```

    On a laptop, also set what closing the lid does (**Control Panel > Power Options**). These
    commands come from [Windows](windows.md#run-the-agent-as-a-scheduled-task).

## Windows layout { #windows-layout }

A Windows mini PC runs the agent and serves its boards. It can't run the coordinator, `hil run`,
builds, workers or simulation. `hil daemon` refuses on Windows, as does `hil run`,
and tells you to use WSL or a container. So the coordinator goes on another machine.

```text
Windows mini PC                              Linux or macOS machine (stays on)
  ├─ hil agent      ── dials out ──────────▶   hil daemon     (coordinator, api.listen)
  ├─ station A1, A2                             your repos, builds, hil run, hil status
  └─ boards (USB)                               Linux agents, other stations
```

Build firmware on the coordinator (or a worker), and the agent receives the image and flashes it.
This is the layout that has run: a Windows laptop as an agent of a Linux coordinator, with each
Windows board's sibling on a Raspberry Pi. The Windows PC's boards and the Pi's boards form one
pool, so a lab failure on one retries on the other. Follow
[Layout B](#6-start-the-coordinator-and-the-agent) with the coordinator on the Linux or macOS
machine, and the Windows agent from the scheduled-task recipe above.

Your Windows machine can then drive its boards through the coordinator from the command line,
with `hil login --url <coordinator>`. See [working from your laptop](remote-access.md).

Two limits:

- A coordinator in WSL2 beside a Windows agent hasn't been tried.
- On Windows, `hil lab flash`, `lab forward` and `lab console` as a client are untested. The
  `lab console` loop is written for Windows, but nobody has run it.

## Work from your laptop

This needs layout B: a station the coordinator serves itself (layout A) can't be leased from
another machine. With layout B, your laptop reaches a board through the coordinator: no route to
the bench host, nothing listening on it. Log in once, and lease a station:

```sh
export HILLAB_URL=https://ci.example
hil login --url $HILLAB_URL
hil lab lease nrf52840dk-a --for 2h --hold
```

From another terminal:

```sh
hil lab power nrf52840dk-a cycle
hil lab flash nrf52840dk-a build/zephyr/zephyr.hex
hil lab console nrf52840dk-a --log console.txt
```

Ctrl-C on the lease gives the station back, and its canary runs if you flashed it, so the next
job starts from known firmware. [Working from your laptop](remote-access.md) covers leases,
`lab forward` for a board's network port, the idle limit (30 minutes) and what each command
does. It says nothing about the laptop's operating system. Tests exist for Linux. Not yet verified:
`lab console`, `flash` and `forward` from a macOS or Windows laptop.

## Config you'll end up with

Here is everything this page wrote, in one place.

```yaml
# <home>/config.yaml on the coordinator
repos:                        # optional until Level 4
  - url: git@github.com:you/your-app.git
    poll_interval: 60s
health:
  retry_budget: 2             # retries of a job after lab failures, on other stations (the default)
  requalify_cycles: 3         # canary cycles `hil lab requalify` runs (the default)
leases: { idle: 30m }         # a lease from another machine ends after this long unused (the default)
api:
  listen: 0.0.0.0:8470        # layout B only: agents and your laptop reach the coordinator here
```

`health.retry_budget` is how many times a job is retried after lab failures, on other stations.
It's `2` by default, so you only write it to change it. The other two lines are defaults as
well. [Config format](config-format.md#health) lists every key.

The inventory is `lab/stations.yaml`, above. The agent's token lives in `agent.env`
(Windows, Linux) or `agent.token` (the Mac sketch), readable only by you, and is never written in
a command line or in `config.yaml`.

The plan from Level 2 needs no change, because it asks for a board by label, not by station.

## Verify

You have a working bench when `hil status` shows the agent `ok` and every station `ready`,
`hil lab check` passes for every station, and `hil run --only hardware` is green. Then
break something.

### Pull a cable: `broken`, with a retry on the sibling

HIL Lab should call a lab failure `broken` and retry it on the other board, not turn the run red.
Check:

1. Start a hardware run of a test that lasts a few seconds. If yours is shorter, add a phase
   that waits (`import time; time.sleep(20)`). The demo's `stability` test is built for
   this.
2. Once the test is past boot, pull one board's USB data cable out of the hub. On Windows, pull it
   physically: Windows won't disable a device while one of its COM ports is open.
3. The attempt ends `broken` with a station diagnosis (`device_gone`, `console_silent` or
   similar), never `failed`. The job runs again on the sibling station, and passes. The pulled
   station goes `suspect`, and stays `suspect` while the cable is out.
4. Plug the cable back in. A suspect station whose board went missing retries its canary about
   every 30 seconds, so it is `ready` again soon after (or `quarantined`, if the canary fails
   with the board there).

A board pulled while its station is idle is noticed too: after `health.board_check` (15 seconds
by default; `null` turns it off) the station goes `suspect` with no job involved. A board whose
power was switched off after its last job isn't checked, because it's meant to be off USB. Not yet
verified on a bench: this comes from the [config format](config-format.md#health) and the
changelog, and no one has recorded pulling a cable on an idle station.

Look at it on the coordinator host (`hil history` also takes `--url` for a remote coordinator):

```sh
hil status                       # the stations: one suspect, then ready
hil history --failures           # the job that didn't pass: its reason, station, attempts, diagnoses
```

This has run before: pulling a cable on a Windows bench host gave `broken` and a retry on a
Raspberry Pi, and the Linux drill is in [the bench guide](bench-guide.md#stress-test-the-bench).

### A `failed` for contrast: a test that's wrong

A wrong assertion is your code's fault, so the result is `failed`, and nothing is retried. Add
a test that's wrong on purpose. `tests/hil/wrong.py`:

```python
"""A test that is wrong on purpose: its assertion fails, so the job is `failed`, not `broken`."""

from hillab import phase, test


@phase(kind="setup")
def flash_and_boot(t):
    t.dut.flash(t.artifact)
    t.dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")


@phase
def wrong_on_purpose(t):
    assert 1 + 1 == 3, "this test is meant to fail"


test = test("wrong-on-purpose", phases=[flash_and_boot, wrong_on_purpose])
```

And in `hillab.yaml`, under `tests:`:

```yaml
  - id: wrong-on-purpose
    build: app
    runner: hillab
    entry: tests/hil/wrong.py:test
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk } }
```

A gate decides the run's result and the exit code, so for the run to fail, put the test in one:

```yaml
gates:
  - id: wrong-gate
    tests: [wrong-on-purpose]
    rule: passed
```

Without that gate the job still shows `failed`, but the run passes and the command exits `0`,
which keeps the test from failing your real runs. `hil check` accepts the plan either way.
Run it on the coordinator host:

```sh
hil run --test wrong-on-purpose --only hardware
```

Expect the job `failed` after one attempt, not two; the gate `wrong-gate` `failed`; the run
`failed` and exit code `1`. The station stays `ready`: a failing assertion is not a station
fault.

This ran through `hil submit --test wrong-on-purpose --only hardware` against a shared lab
on an nRF52840 DK (2026-12-20): the job `failed` with one attempt, `submit` exited `1` with the
gate and `0` without it, and the station stayed `ready`. Not yet verified: the same with
`hil run` on the coordinator host. Delete the test and the gate when you're done.

### Exit codes

This page uses `0` (passed), `1` (failed: your code or test) and `3` (incomplete: the only
failures were the lab's). The full list is in
[exit codes](ci-submit.md#exit-codes).

## Pitfalls

| You see | Cause and fix |
| --- | --- |
| `uhubctl not found on PATH` or `uhubctl is not installed` | Install `uhubctl`. On Debian it lives in `/usr/sbin`, which HIL Lab also searches |
| `uhubctl cannot see hub 1-1: ...` with `(needs root or a udev rule for the hub, or sudo: true ...)` | The user running HIL Lab can't open the hub. Install the udev rule that `hil init` prints, reload udev, replug the hub. On a Mac, the hint still says udev, but `uhubctl` needs no root there |
| `hub 1-1 has no port 3` | The inventory names a port the hub doesn't have. Map the ports again |
| `uhubctl can't switch hub port power on Windows ...: use power: none, or a network switch such as a Shelly plug` | Windows has no hub power switching. Use `power: { driver: none }` |
| `port_not_enumerating` | A port stopped enumerating anything (`dmesg` shows "device not accepting address, error -71"). HIL Lab switches it off. Move the board to another port |
<<<<<<< HEAD
| `hub_stuck` or `hub_failed`, and the boards behind the hub are on hold | `uhubctl` hung on the hub or lost it, twice: HIL Lab quarantined the hub (or the hub port), not the boards. Replug the hub or its upstream cable; on Linux a quarantined hub or hub port comes back by itself once the hub enumerates again. On a Mac, run `hillab lab requalify <piece>`. `hillab lab show <piece>` shows its state |
| `lab check` passes, then a power cycle hits the wrong board | Cables were swapped after the last check. Run `hillab lab check` again; its wiring check reports it. Don't use `--no-wiring` |
=======
| `hub_stuck` or `hub_failed`, and the boards behind the hub are on hold | `uhubctl` hung on the hub or lost it, twice: HIL Lab quarantined the hub (or the hub port), not the boards. Replug the hub or its upstream cable; on Linux a quarantined hub that enumerates again brings its boards back by itself. A hub port, or a hub on a Mac, needs `hil lab requalify <piece>`. `hil lab show <piece>` shows its state |
| `lab check` passes, then a power cycle hits the wrong board | Cables were swapped after the last check. Run `hil lab check` again; its wiring check reports it. Don't use `--no-wiring` |
>>>>>>> origin/main
| An nRF DK shows up as `1366:0101`, without a serial port | Power came back sooner than `off_time` (default 5 s). Leave it alone |
| `agent bench1 speaks protocol 2, this daemon 3: run the same hillab version on both` | Upgrade the agent and the coordinator together: `uv tool upgrade hillab` on both (the numbers vary) |
| `agent bench1: its tunnel to this daemon isn't connected (yet)` | The agent hasn't connected. Check that `api.listen` isn't loopback on the coordinator, that the URL is reachable from the bench host, and the agent's log |
| `set HILLAB_AGENT_TOKEN to a coordinator token with scope agent` | Make a token with `hil token create bench1 --scope agent` and export it |
| `agent bench1 is registered with another token`, or `... is known to this coordinator but bound to no token` | An agent's name belongs to the token that first registered it. On the coordinator, `hil agent adopt bench1 --token <name or id>`, or `hil agent disown bench1` to move it. See [agent names and their tokens](remote-agent.md#agent-names-and-their-tokens) |
| `no credentials for https://ci.example: set HILLAB_TOKEN or run hil login --url https://ci.example` | You haven't logged in from this machine. See [working from your laptop](remote-access.md#what-you-need) |
| A station is `suspect` and gets no jobs while its board is plugged in | Its canary can't find the board, or the board fails it. It retries the canary about every 30 s when it can't find the board. Fix the cable or port, or `hil lab requalify <station>` |
| A run is `incomplete` (exit `3`) | Only lab failures stopped it. Look at `hil history --failures`. Nothing was wrong with your code, and nothing proves it right either |
| Two boards, but a lab failure still ends the run `broken` | The sibling must match what the plan asks for (`requires: { board: ... }`) and be `ready`. Check labels with `hil lab list` |
| The agent drops off overnight | The host went to sleep. See [Keep it awake](#keep-it-awake) |

## Next: your bench in CI

You have a bench that stays on and reports lab trouble as `broken`. At
[Level 4: Your bench in CI](level-4-ci.md) a CI job calls `hil submit` and waits for the
result, with the coordinator on the bench host, a VM or a VPS. For the bench itself, add a
current meter or GPIO wiring ([Instruments and measurement](instruments.md)). To share the bench
between teams, see [Level 5](level-5-team-lab.md). What each operating system can do is in
[platform support](platform-support.md).

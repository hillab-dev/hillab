# 0038 · Windows bench hosts

Status: **accepted**, D71 and D79 changed by [0042](0042-windows-local-runs.md) (Dec 19 2026, with the four answers in section 6). Settles D71–D79 of the
[Phase 4 plan](../plans/phase4_plan.md) for milestone M7b, on the maintainer's request ("add Windows support"). The lab was reset for it
the same day: the coordinator moved into containers on homelab, and the Lenovo laptop
(dual boot) became the Windows test machine `jberi-lenovo` (Windows 11 Pro 25H2, reached over
SSH).

## 1. The question

Which parts of HIL Lab run on Windows, and what does "supported" mean for them?

Many embedded teams develop on Windows, and their boards sit on Windows desks and lab PCs. What
they need first is to **serve those boards to a lab** (`hillab agent`) and to **use a lab from
a Windows laptop** (`hillab submit`, `status`, `history`, `lab lease`, `lab console`). Neither
needs the coordinator, workers or simulation on Windows. Those run on Linux, in containers,
which is how the reference lab now runs them too.

## 2. What the code does today

A survey on Dec 19 2026 (imports run with the POSIX-only modules blocked) found:

* **`hillab agent` can't start.** `station/lock.py:5` imports `fcntl` at the top, and
  `remote/agent.py` imports it. `Home.locks` (`home.py:742`) calls `os.getuid()`, which Windows
  doesn't have.
* **Process liveness kills processes on Windows.** `os.kill(pid, 0)` calls TerminateProcess
  there. The uses are `remote/held.py:53` (a held lease's owner), `station/children.py:113` and
  `secrets/leftovers.py:209`.
* **Tool processes can't be stopped as a group.** Flash and power tools start with
  `start_new_session=True` and are stopped with `os.killpg` (`station/drivers/base.py:173,201`).
  On Windows the first is ignored and the second doesn't exist. The `except` doesn't catch the
  resulting AttributeError, so a timed-out flash raises instead of killing the tool.
  Grandchildren (`west flash` → nrfutil → JLink) outlive `proc.kill()`.
* **The host profile reports nothing reachable.** `placement._device_access` knows only linux
  and darwin (`placement.py:316`), so a Windows agent claims no serial, USB or probe access, and
  no station would ever be placed on it.
* **Serial ports are POSIX paths.** `ports.is_local` (`ports.py:59`) treats only `/...` and
  `usb:` as local, so `COM5` counts as a network console. The existence checks use
  `os.path.exists`. The interactive `lab console` uses `termios`, `tty` and `select` on stdin
  (`cli/lab_drive.py:256`).
* **The CLI reaches a local daemon over a Unix socket** (`sched/client.py:22`). The client
  commands that also take `--url` (submit, history, lab lease/console) are the ones a laptop
  needs.
* **Text files use the locale's encoding.** About 85 `read_text`/`write_text` calls name no
  encoding. On Windows that's cp1252, so a YAML inventory or log with non-ASCII text breaks.
* **The dependencies are fine.** Every core and hardware-extra package has a Windows wheel or is
  pure Python. `gpiod` and `smbus2` are already limited to Linux.
* **CI** runs Linux and macOS only.

## 3. Decisions (proposed defaults)

| # | Decision | Proposed default |
| --- | --- | --- |
| D71 | Scope | On Windows: **the agent** (stations; no `--builds`, `--runs` or `--sandbox`) and **the CLI's client commands** against a coordinator URL. Not on Windows: `daemon`, `worker`/`--builds`/`--runs`, sandboxes, simulation, `netns`, Yocto, `run --local`. These refuse with one clear message ("runs on Linux or macOS; on Windows, use WSL or a container") instead of a traceback |
| D72 | Python and install | Python 3.12+ from uv (`uv tool install "hillab[hardware]"`, or a uv venv; 3.12 rather than the project's 3.11 floor so CI tests one version there, and `docs/windows.md` says so). The Microsoft Store Python isn't supported (its app-execution alias and sandboxed `%LOCALAPPDATA%` get in the way). Windows 11 only; Windows 10 is out of Microsoft support |
| D73 | A platform layer, no new dependency | One module, `hillab.util.hostos`, holds what differs by OS: the file lock (`fcntl.flock` / `msvcrt.locking`), pid liveness (`os.kill(pid, 0)` / `OpenProcess` + `GetExitCodeProcess` through ctypes), starting a tool in its own group (`start_new_session` / `CREATE_NEW_PROCESS_GROUP` plus a **Job Object**, so killing it ends grandchildren too), killing that group (`killpg` / closing the job), and default directories (`%LOCALAPPDATA%\hillab` for home and state). Callers use these and never test `sys.platform` themselves. psutil isn't needed for this |
| D74 | Serial ports | `port: usb:<serial number>` is the recommended form on Windows, as on macOS: it survives COM renumbering. `port: COM5` also works: it counts as local, and existence is checked through pyserial's port list. Windows opens COM ports exclusively, so every flash driver that uses the console's port borrows it through the existing handover (`_port_handover`). The interactive console gets an `msvcrt` input loop |
| D75 | Power | **uhubctl is not supported on Windows**: libusb can't switch hub port power there. Windows stations start with **`power: none`**: flash, console and reset work, and the cable-pull drill is a physical unplug; a hung board gets a reset, not a power cut. Power switching comes from a network switch: the Shelly plug-in (`examples/driver-shelly`, standard library HTTP only) runs unchanged on Windows and is checked there with a load on its socket (a lamp or charger). A board's power goes through a self-powered USB hub on such a plug once there's one to spare, after a check that the hub doesn't feed its ports from the upstream cable when its adapter is off. `hillab lab check` says so for a Windows uhubctl station, instead of failing at lease time |
| D76 | Flash tools and USB drivers | probe-rs, pyOCD, nrfutil (including `nrfutil device`), esptool and J-Link (`JLink.exe`) are found by their Windows names. The docs list each probe's USB driver: SEGGER's J-Link driver; WinUSB for CMSIS-DAP v2 probes; the CP210x and CH34x drivers for ESP32 boards' bridges; no Zadig unless a probe needs it |
| D77 | Running as a service | A **scheduled task at startup** runs the agent under the operator's account (`schtasks`, documented, no code), restarting on failure. A real Windows service (pywin32 or NSSM) is left for later: a service runs in session 0, and some vendor tools (J-Link's DLL) behave differently there |
| D78 | Encoding | Every text read and write names `encoding="utf-8"`. Ruff's `PLW1514` (unspecified encoding) is turned on, so new code can't regress. Console output is set to UTF-8 at CLI start (`sys.stdout.reconfigure`) |
| D79 | CI | A `windows-latest` job (Python 3.12): ruff, an import smoke test (`hillab.cli`, `hillab.remote.agent`, every driver), and the agent-side suite (drivers, ports, placement, lock, held leases, CLI client commands). Tests that need POSIX get a `posix_only` marker instead of ad-hoc skips. The job gates releases like macOS's does, and runs in its own `windows.yml`, as macOS does |

## 4. Steps

1. **Starts on Windows.** `hostos` (lock, liveness, dirs); `Home.locks` and the home default go
   through it; the D71 refusals; UTF-8 everywhere with `PLW1514`. Done when `hillab --version`,
   `hillab agent --help` and the import smoke test pass on `jberi-lenovo` and in CI.
2. **Tools stop cleanly.** Process groups and Job Objects for driver tools, `children.py`, the
   attempt executor's tool kills; liveness everywhere. Done when a flash that times out is
   killed with its children on Windows (a test with a tool that spawns a grandchild).
3. **Stations on Windows.** `_device_access` for Windows; COM ports; exclusive-port handover;
   tool names (`JLink.exe`); the interactive console; `lab check` refusing uhubctl. Done when the
   agent registers with the homelab coordinator and reports serial, USB and probe access, and the
   Shelly plug-in switches a plug and reads its meter from the Windows agent (`hillab lab
   drivers` lists it; a `power.shelly` cycle and a `meter.shelly` reading succeed).
4. **CI.** `windows.yml` as D79, green.
5. **Bench.** `jberi-lenovo` joins lab `my-bench` as agent `lenovo-win`, a scheduled task (D77),
   with one of the maintainer's spare **nRF54L15 DKs** (J-Link on board, nrfutil; a probe-flashed
   board with a separate console port) and one **Espressif devkit** (esptool through the console's
   own COM port: the exclusive-port handover of D74; one with a CP210x or CH34x bridge, so D76's
   driver notes are tried), both with `power: none` (D75). The second nRF54L15 DK goes on a Linux
   host (the Pi or the Beelink) as its sibling, so nothing moves off the Pi. A demo run passes on
   both boards; a cable pull mid-test is reported `broken` and retried on the sibling.
6. **Docs.** `docs/windows.md` (like `macos.md`: what has been tested, install, ports, drivers,
   power, running as a task, known gaps); `platforms.md`, `install.md` and `bench-guide.md` point
   to it.

**Done when:** steps 1–6 pass, CI's Windows job is green, and a review of the Windows docs is
clean (criterion 9).

## 5. Not now

* The coordinator, workers, builds and simulation on Windows (D71). WSL2 is the answer for a
  Windows-only team that wants one machine; it's documented, not tested.
* A Windows service (D77), Windows on ARM, Windows 10.
* Hub power switching on Windows (D75); a board powered through a hub on a Shelly plug waits
  for a spare self-powered hub.

## 6. Answers (Dec 19 2026)

The maintainer accepted the four recommendations:

1. **Scope:** D71 as written. The agent and the laptop CLI; builds and simulation stay on Linux.
2. **Boards:** a spare nRF54L15 DK and an Espressif devkit on `jberi-lenovo`, the other spare
   nRF54L15 DK on a Linux host as the sibling (step 5). Nothing moves off the Pi. The Shelly plug
   stays on the FRDM-IMX93 on the Beelink, so Windows has no power switching yet.
3. **Running at startup:** a scheduled task (D77); a Windows service later, if asked for.
4. **When:** M7b now, before M7 (hardware breadth).

## 7. As built (Dec 19 2026)

Steps 1–6 are done: step 3 in #21, step 4 (`windows.yml`) in #25, and step 6
(`docs/windows.md`) in the PR that adds this section.

- **D78:** Ruff's `PLW1514` is preview-only, so it isn't turned on. A test does the job instead:
  `test_text_io_names_its_encoding` (tests/unit/test_hostos.py) fails on any text-mode
  open/read/write in `src/` that names no encoding.
- **Step 5, the bench.** `lenovo-win` is a scheduled task (D77: at startup, S4U), whose
  `run-agent.cmd` loops to restart the agent (Task Scheduler's restart covers only a task that
  fails to start). An S4U task runs in session 0, as a service would, and J-Link and nrfutil
  work there, so D77's reason against a service doesn't hold; no service wrapper is the reason
  left. The agent has nrfutil 9 and J-Link 8.18 from winget and Silicon Labs' CP210x driver.
  Stations: `nrf54l15dk-a` (J-Link 001057753045, console `usb:001057753045#1`) and `esp32c6-w`
  (CP2102N; esptool and the console share the COM port through the handover, D74), both
  `power: none`. Siblings: `nrf54l15dk-b` on the Pi (hub label 6) and the Beelink's
  `esp32c6-a`. hillab-demo's `smoke` covers both boards (hillab-demo #2); its run passed on
  both, and so did the whole demo.
- **The cable pull** had to be by hand. `pnputil /disable-device` on a device whose COM port is
  open doesn't disable it: Windows queues the change for the next restart (ConfigFlags 1),
  which would have turned the DK off at the next boot; it was reset to 0. A real pull at
  00:13 UTC: attempt 1 `broken` (`device_gone`, `teardown_failed`, scope bench) on
  `nrf54l15dk-a`, attempt 2 passed on `nrf54l15dk-b`.
- **Found on the way** (fixed): the Shelly switch read back its state before the relay
  settled (#22); a second approved run of an approved commit stuck (#23); sandboxed tests ran
  in the wrong image, and then couldn't run in the kas or idf image (#24, #26, #27); a
  sandbox's own failure counted against a board and quarantined it (#28); two Windows CI
  tests were flaky on the 15.6 ms clock and late lock release (#27, #28).
- **Gaps left:** no command removes a station its agent stopped serving (the old `win-smoke`
  lingers); cancelling a run held for approval leaves it held; a board pulled mid-test gets
  its canary at once, fails it while unplugged, and is quarantined until requalified.

# Levels guides: investigation and plan

> **Retired (Dec 25 2026).** A record of its time. The guides are standalone now, not levels, and open
> work is in [GitHub issues](https://github.com/hillab-dev/hillab/issues).

Written 2026-12-20 on `docs-levels` (from `a8814dd`). Not published: `mkdocs.yml` excludes `_plans/`.

Status key: **V** Verified (a test, CI job or recorded bench run exercises it), **I** Implemented (code
exists, nothing exercises it), **P** In progress, **N** Not supported, **U** Unknown. Nothing in this
plan was run end to end on Windows. On macOS I ran only `hillab run --help` and `hillab --version`.
Evidence below comes from reading the code, tests, CI files, docs and `notes/`; "V" never means "I ran it".

## 1. Support matrix

Role by OS. Evidence in brackets.

| Role | Linux | macOS | Windows 11 |
| --- | --- | --- | --- |
| Dev machine (client commands: login, submit, status, logs, history, lab lease/flash) | V (ci.yml) | V (macos.yml, nightly and on release) | V for login, submit, status, logs, history (windows.yml). `lab console` has an msvcrt loop (`cli/lab_drive.py:255`) but no test: I. `lab flash` and `lab forward` from Windows: U. A local daemon socket is impossible, so `--url` is required (`sched/client.py:22`). |
| Local run (`hillab run`) | V | V (suite; Zephyr builds per macos.md) | N. `hostos.posix_only` at `cli/run.py:86` refuses the whole command. Use WSL2 (unverified, see section 5). |
| Coordinator (`hillab daemon`) | V (ci.yml) | V (macos.yml; MacBook on macOS 27 with a Pi agent, macos.md) | N (`cli/daemon.py:51`). Run it on Linux, macOS, or WSL2 (notes/decisions/0038 §5: "documented, not tested"). |
| Agent, stations only | V | I (suite runs; no real Mac agent documented, `sharedmac` is a Mac agent in notes without board detail) | V (windows.yml suite; Lenovo, Windows 11 Pro 25H2, nRF54L15 DK and ESP32-C6, notes/decisions/0038 §7) |
| Bench host with boards | V (Pi 4, Orange Pi 5, Beelink x86) | I (ESP32-S3 console form; uhubctl 2.6.0 on an Intel MBP, macOS 13). No flash-and-run drill. | V on one laptop, with the limits above |
| Worker, `--builds`, `--runs`, `--sandbox` | V | I | N (`cli/agent.py:159`) |
| Builds | V (Zephyr, ESP-IDF, Yocto) | V for Zephyr (nRF52840 DK blinky, about 8 s, SDK 1.0.1, Zephyr 4.5); U for ESP-IDF and kas | N |
| Sandboxes | V (ci.yml `sandbox`) | U (code is Linux-biased, `station/container.py:138`) | N |
| Simulation | V (netns, native_sim, BabbleSim x86-64; m5 evidence 2026-12-16) | native: N, refuses. In a container on Apple silicon: V per CHANGELOG. | N |
| Instrumented bench (meter, GPIO) | V (INA219 and gpiod on a Pi, 2026-12-07 and 12-16) | N: `gpiod`, `smbus2` are Linux-only (`pyproject.toml:41`). PPK2: U. Shelly plug: I (pure Python). | N for gpiod and INA219. PPK2: U. Shelly plug: V. |

Other cells I need for the platform page:

- Python: `requires-python >=3.11`. Zephyr 4.5 needs 3.12. windows.md says 3.12 from uv; CI on macOS and Windows uses 3.12. Nothing enforces the Windows limits (Windows 10, ARM, Store Python): docs only.
- Hosts run: Pi 4 (V), Orange Pi 5 (V), Beelink x86 (V). Pi 5, Mac mini and Windows mini PC: U. The only Windows host is a laptop.
- CI: ci.yml runs Linux (3.11 and 3.13, core-only, postgres, remote, sandbox, image). macos.yml runs the whole suite nightly if main changed, on release, on dependency PRs or the `macos` label. windows.yml runs ruff, an import smoke test and 15 named test files on every code push and PR, nightly and on release. Neither blocks a merge; release and manual `ci` runs call them with `always: true`. `e2e-qemu.yml` is Ubuntu only, nightly, Zephyr only. No Linux ARM CI.

### Answers to questions 1 to 27

1. **Fastest emulated run.** Zephyr: `qemu_cortex_m3`, which `hillab init` scaffolds as the `emu` variant (`cli/init.py:25-34`); `native_sim` is Linux only and `init` doesn't scaffold it. Linux V (`e2e-qemu.yml`, `tests/e2e_qemu/test_qemu_e2e.py`). macOS: I (`brew install qemu`, macos.md:30). Windows: WSL2 only, U. ESP-IDF: N on every OS (platforms.md says Emulation "No"; no Espressif QEMU provider). Yocto: Linux only, I (`examples/yocto-qemu`, `Requirement("os","linux")` at `build/yocto.py:338`; no CI job runs it; a Docker Desktop host on macOS or Windows fails the host-OS requirement). Times: none measured. "Under an hour" (Zephyr) and "hours" (Yocto, first build) are unsourced. A macOS Zephyr build is 8 s warm.
2. **Install.** `uv tool install hillab` puts `hillab` and `hil` in `~/.local/bin` (install.md:269). Base install is enough for emulated runs; `hardware` adds esptool, pyocd, ppk2-api and, on Linux, gpiod and smbus2. Windows: `uv tool install --python 3.12 "hillab[hardware]"` (windows.md, V on one laptop; `windows.yml` smoke-tests `hillab --version`).
3. **Level 1 commands.** `hillab init`, `hillab check`, `hillab run --only emulated`. No daemon: `run` runs in process unless one is alive (`cli/run.py:113-137`). I did not run the gate; code says the default `must-pass` gate takes only the selected jobs (`records/gates.py:313-360`): I. Windows refusal text is in section 5.
4. **Toolchains.** `west` on PATH, else next to HIL Lab's Python; a plan that pins `zephyr:` builds its own environment (install.md:380-406). SDK found via `ZEPHYR_SDK_INSTALL_DIR`, `~/zephyr-sdk-*`, `/opt`, `/usr/local`, the CMake registry (`build/provenance.py:52-71`); no Windows path. `IDF_PATH` else `~/esp/esp-idf`, POSIX only (`build/systems.py:354-395`). QEMU: the SDK ships it on Linux only; macOS `brew install qemu`; `HILLAB_QEMU_BIN` overrides; `ninja` is needed to capture the QEMU command. Container engine: first of `docker`, `podman` on PATH (`station/container.py`).
5. **Level 2 local run.** No daemon needed. Linux V. macOS I (quickstart.md:9 says "little testing"). Windows N: `hillab run` refuses, so the shortest supported path today is the Windows agent plus a coordinator on another machine (V on one laptop). WSL2 with usbipd-win is not documented and untested: gap.
6. **Board tools and drivers.** Windows (windows.md): nrfutil and J-Link via winget, CP210x via Windows Update or Silicon Labs, esptool and pyocd from the extra. V: nrfutil + J-Link on an nRF54L15 DK, esptool through a CP2102N. I: CMSIS-DAP, probe-rs, CH34x. U: ST-Link anywhere. The Zadig/WinUSB remark has no code or test behind it. macOS: J-Link and nrfutil have arm64 builds; flashing evidence U; `nrfjprog` is deprecated.
7. **Console naming.** `usb:<serial>`, `usb:<serial>#<n>` (n from 0, interface order), `/dev/...`, `COMn` and `\\.\COM10` on Windows (`station/ports.py`). V on Linux, a Mac with an ESP32-S3, and Windows (J-Link `usb:001057753045#1`, CP2102N). Replug: macOS compares the IORegistry id; Windows resolves by serial so COM renumbering survives (documented, no renumbering test). On macOS `tty.*` entries are dropped when a `cu.*` twin exists.
8. **`hillab init` detection.** Linux only (`station/detect.py`). macOS and Windows write a `usb:CHANGE-ME` template and point at `python -m serial.tools.list_ports -v` (V in `test_detect`, Windows case). On macOS `detect()` may still print `apt install uhubctl`.
9. **Services.** Linux: a user unit inline in bench-guide.md:222-255 with `loginctl enable-linger` (I, daemon only); system units in `deploy/systemd/` (V, `systemd-analyze verify`). No unit for an agent or worker anywhere. macOS: N; macos.md and operating.md:66 point at each other. Windows: scheduled task with `run-agent.cmd`, `agent.env` and an S4U `Register-ScheduledTask`, inline in windows.md only (V on one laptop, no CI). A Windows service for the daemon or agent: N (0038 D77, "if asked for"). No `service install` command exists.
10. **Sleep.** No sleep handling in the code. A sleeping host stops heartbeating; after `LOST_S` = 15 s (`remote/protocol.py:44`) the attempt is `broken` with `agent_unreachable` and retried elsewhere (V by net drills, remote-agent.md:130). Windows: `powercfg /change standby-timeout-ac 0` and `hibernate-timeout-ac 0` (windows.md, I). macOS: "use caffeinate or pmset" with no command line (N). Linux: not mentioned.
11. **Per-port power.** Linux uhubctl V (`maturity = "proven"`). macOS V on uhubctl 2.6.0, Intel MBP, macOS 13, VIA VL817 hub; names like `20-1.3`; no sysfs fallback; the permission hint still says udev (`drivers/uhubctl.py:186`). Windows N (`WINDOWS_REFUSAL`); use `power: { driver: none }` or the Shelly plug-in (`examples/driver-shelly`, V on Windows). 0039 lists hubs on Windows and macOS as "not now".
12. **Hosts run.** See the matrix. arm64: `native_sim/native/64` (plan-format.md:832, 867); BabbleSim needs x86-64; amd64 images on arm64 run emulated and slower.
13. **Laptop leasing.** Commands in remote-access.md (`lab lease`, `power`, `flash`, `reset`, `console`, `forward`); tests `test_lease_proxy`, `test_station_proxy`, `test_lease_reuse` run on Linux. The page says nothing about client OS. macOS and Windows laptops for `lab console`, `flash`, `forward`: I.
14. **Windows bench host layout.** Windows agent dials out to a coordinator on Linux or macOS (V, Lenovo to the homelab coordinator, with Linux siblings). A Windows coordinator: N. Coordinator on WSL2 beside the agent: untested.
15. **Locks and home.** Locks: `/tmp/hillab-locks-<uid>` with `flock` on POSIX; `%TEMP%\hillab-locks-<user>` with `msvcrt.locking` on Windows, which has no shared mode (V, `test_hostos`, `test_station`). Home: XDG dirs on Linux and macOS (not `~/Library`); `%LOCALAPPDATA%\hillab` on Windows. The daemon socket falls back to `/tmp/hillab-<sha12>.sock` when the path passes 100 characters (`home.py:768-777`): I, no unit test, although macos.md says it was tried.
16. **`execution.local: false`.** Defaults: `local: true`, `wait: 10m` (`home.py:218-226`). With no worker, the job waits, then ends `broken`, reason `unschedulable`, code `no_worker`, message "no connected worker that runs sims|tests|builds X within 10m (execution.local is false)" (`sched/job_attempts.py:595-621`; V by `tests/integration/test_workers.py:110-124`, which uses `wait: 1s`). A worker that disappears mid-job: corrected on 2026-12-20 below; it ends `broken` `agent_error` after 600 s and is retried. `--builds` takes `command` plus every build system name: `zephyr`, `esp-idf`, `yocto`, plug-ins (`cli/agent.py:293-298`); it needs the workers plug-in. Minimal VPS: a coordinator with `local: false`, git and ssh, and nothing else.
17. **Deploying.** Compose example is `deploy/compose.yaml` (hillab, postgres:16, caddy:2), an image for amd64 and arm64, Caddy and nginx snippets in deploying.md:212-279, Tailscale `serve` and `funnel` in docs only (I), webhook-only split (deploying.md:281-327, `deploy/Caddyfile`), and the exposed-API list (329-369). No sizing guidance anywhere (gap). Image tags in the docs are stale: `:0.17`, `:latest` with a `:0.16` comment, `0.17.0` in ci-submit.md.
18. **Agent traffic.** Plain HTTP. Supported route is `--coordinator https://...` through the TLS proxy, with WebSocket upgrade passed (deploying.md:267-268), or a private network. No test runs the agent path through TLS (U).
19. **Console timing.** `PLAYOUT_S` = 0.25 (`remote/client.py:41`, override `HILLAB_CONSOLE_PLAYOUT_S`); V on a Pi 4 with a MacBook coordinator and on an Orange Pi 5 over Tailscale (`notes/evidence/m4-flaky-and-link-20261216.json`). No WAN or VPS measurement exists: don't claim one. `hillab status` shows rtt, jitter and loss; a `link_jitter` note appears past 250 ms.
20. **Cross-OS fleets.** V: Windows agent with a Linux coordinator (lenovo-win), Pi agent with a Mac coordinator. `sharedmac` Mac agent: I. The same-version rule is enforced only as `PROTOCOL_VERSION == 3` (`sched/agents.py:158-164`), though remote-agent.md:30, operating.md and install.md say "same version". Paths: backslashes in image paths are normalised (`drivers/fake.py:255`); no CRLF handling or test found.
21. **Team lab.** Everything exists with tests: labs (`test_labs`), fair share (`test_fair_share`), `--lab` tokens (`test_lab_tokens`), boundary check (`test_bench_lab_boundary`, `tests/bench/lab_boundary.py`), roles (`test_roles`), secrets, audit log, backups and restore drill, dashboard. Order: coordinator with TLS, Postgres and `local: false`; agents; workers; labs and `--lab` tokens; boundary check; login and roles; secrets; audit log; backups and a restore drill; dashboard; sandboxed worker and `pull_requests`; fair share once projects compete. labs.md:46 names priority classes (`release`, `interactive`, `pr`, `nightly`, `background`): not checked against the scheduler.
22. **Workers and sandboxes per OS.** Linux with Podman or rootless Docker is the tested path (rootful is refused). macOS: native workers I; sandbox U; containers for simulation V per CHANGELOG. Windows: N.
23. **`linux-boards` gaps.** See section 2, "linux-boards".
24. **Simulation.** See section 2, "simulation".
25. **Instruments.** See section 2, "Instruments page".
26. **Stale or contradicting claims on macOS and Windows pages.** (a) macos.md "CI runs the whole test suite on macOS" omits that it runs nightly and on release only. (b) The uhubctl permission hint and the `apt install uhubctl` note are wrong on a Mac. (c) macos.md never says sandboxes and simulation need a container on a Mac. (d) operating.md:66 sends Mac users to macos.md for a service that macos.md doesn't give. (e) windows.md and install.md say "client commands" without saying `hillab run` is refused whole. (f) The "unsupported" limits on Windows 10, ARM and Python 3.11 are docs only. (g) windows.md's `lab console` is untested. (h) The Zadig/WinUSB remark is unverified.
27. **CI.** See the matrix notes above.

### Contradictions between pages and code

- "Same version" vs the protocol-number check.
- `ci-submit.md` gives exit 2 and exit 4 for "waits for approval" (lines 226, 244, 246).
- Quickstart: "On macOS, builds and emulated tests work" (no QEMU run on a Mac is recorded); `xdg-open` is Linux only; USB hub described as "optional for every platform" though Windows has none; `hillab run` in the Zephyr tab fails its hardware variant with no board, so a no-hardware run needs `--only emulated`; "under an hour" has no source.
- `bench-guide.md:267` says the PPK2 "works as it comes"; `inventory-format.md` and `meter.py` say experimental and never run on a PPK2.
- `simulation.md` omits: QEMU is single-node; impairments only on `ip` and `ethernet`; the `lab` provider supports only `ble` (`hillab check` refuses `ip` there); mixed topologies and `medium.services` are rejected. "Both run nightly on the reference bench" (simulation.md:29, linux-boards.md:15) is only partly sourced.
- `native_sim` needs x86 or `native_sim/native/64`; simulation.md:34-36 says "x86-64 or a container".
- Pinned image and version tags in deploying.md, `deploy/compose.yaml` and ci-submit.md are stale.
- `linux-boards.md` says nothing about SD-mux or boot-mode, though they are not built.

## 2. Level map

Label: **Level**. I found no other term on the site ("stage", "step" and "milestone" appear only in `notes/`). Docs must not mention milestones.

### Level 1: Try it, no hardware (rewrite of `quickstart.md`)

- Start: a laptop and a git repo. End: a green `hillab run --only emulated` and the report.
- Time: unknown until measured. I'll give only sourced figures (a warm macOS Zephyr build is about 8 s; Yocto first build is "hours", unsourced) and say the Zephyr SDK install dominates.
- Zephyr: Linux V, macOS I, Windows via WSL2 (unverified, warning admonition).
- ESP-IDF: no emulated run on any OS. I'll say so plainly. Its tab shows `hillab check` and `hillab run --builds-only` (flag exists, `hillab run --help`), which needs ESP-IDF installed (POSIX only), and sends the reader to Level 2 for a green test run.
- Yocto: Linux with Docker or Podman only (I). macOS and Windows: no green run; say so.
- Blocking "all OSes to the fullest extent": no native Windows run; no ESP-IDF emulation; no macOS QEMU CI; no Yocto on macOS or Windows; no measured times.

### Level 2: Add your first board

- Start: Level 1 done. End: one board on the same laptop, `hillab lab check` green, a hardware run green.
- Linux V. macOS I. Windows: no local run, so the supported route is an agent on the Windows laptop plus a coordinator on another machine, which is not "one board, one laptop". I'll write the WSL2 plus usbipd-win route as the intended path (unverified, warning) and give the agent route as the verified one.
- Blocking: no local run on Windows; `init` detection on macOS and Windows; unknown `power.cycle()` behaviour with `driver: none` in the scaffolded smoke test.
- Time: about an hour with tools installed, from the existing quickstart; unsourced.

### Level 3: A bench on your desk

- Start: Level 2. End: a bench host with boards that stay plugged in, a hub, two of each board, a canary, and leasing from a laptop.
- One guide with per-machine tabs: Raspberry Pi (V), Linux mini PC (V, Beelink), Mac mini (I, no Mac mini evidenced), Windows mini PC (V only on a laptop). Recommendation table: cost, power switching, instruments, effort.
- Windows bench host needs a coordinator elsewhere. Supported layout: Windows agent, coordinator on the reader's Linux or Mac laptop, a Linux box, or WSL2 (untested).
- Services: systemd user unit (V as docs), launchd (N, I'll write a plist marked `TODO-verify`), Windows scheduled task (V on one laptop).
- Blocking: no agent unit shipped; no launchd; no Windows service; no macOS sleep recipe; Pi 5 and mini PCs unproven.

### Level 4: Your bench in CI

- Start: Level 3. End: GitHub Actions or GitLab CI calling `hillab submit`, with the coordinator on the bench host, a LAN VM or a VPS.
- GitHub example exists (`examples/ci/github-actions.yml`). GitLab has only snippets in ci-submit.md; no example file.
- Blocking: no sizing guidance; no WAN timing data; TLS on the agent path untested; same-version check is weak; stale tags.

### Level 5: A team or multi-site lab

- Start: Level 4. End: a map. Mostly links to labs, identity, secrets, audit-log, storage, dashboard, security and remote-agent, in the order in answer 21.
- Blocking: sandboxes are Linux-only in practice; the boundary check script is a bench tool.

## 3. Proposed GitHub issues

`gh issue list --state all` returned nothing, so none exist. I have not filed them. Eight issues, each with a checklist, ordered by the first level they block. The first draft listed 28 items; they are now checklist lines.

1. **Windows: run HIL Lab without leaving Windows** (Levels 1, 2, 3)
   - [ ] Decide: native `hillab run` for host and emulated variants, or a supported WSL2 route
   - [ ] If WSL2: verify install, usbipd-win board passthrough, `usb:<serial>` resolution and flashing; promote the docs from "not yet verified"
   - [ ] Docker Desktop: confirm `hillab run` refuses before looking for an engine, and say so in the message
   - [ ] Test `lab console` (msvcrt loop), `lab flash`, `lab forward` from Windows
   - [ ] Hardware evidence for CMSIS-DAP, probe-rs, ST-Link and CH34x; confirm or drop the Zadig/WinUSB remark
   - [ ] A Windows mini PC (not a laptop), and Windows 11 versions other than 25H2

2. **A hardware-free first run on every target** (Level 1)
   - [ ] `hillab init --emulated` (or `--no-board`): emulated variants only, no `lab/` template
   - [ ] ESP-IDF: a build-only gate or an Espressif QEMU recipe for the `qemu` provider
   - [ ] CI: `e2e_qemu` on macOS (`brew install qemu`); `examples/yocto-qemu` nightly on Linux
   - [ ] Record first-run and second-run times for Zephyr, ESP-IDF and Yocto, and replace the unsourced "hours" and "under an hour"
   - [ ] Make report opening portable (`xdg-open` is Linux only)

3. **`hillab init` and hints on macOS and Windows** (Level 2)
   - [ ] Board detection on macOS (IORegistry, pyserial) and Windows (pyserial `list_ports`)
   - [ ] Fix `uhubctl.py:186` (udev hint) and `apt install uhubctl` in `detect()` on a Mac
   - [ ] State and test what `power.cycle()` and `power.off()` do with `driver: none`
   - [ ] Hardware evidence on macOS: J-Link, pyOCD and ST-Link flashing, a pulled cable

4. **Services and sleep for agents and workers** (Level 3)
   - [ ] Ship systemd user unit, launchd plist and Windows scheduled-task script for an agent and worker, or a `service install` command
   - [ ] Decide on a Windows service
   - [ ] Sleep recipes: `caffeinate`/`pmset`, `powercfg`, and a Linux note
   - [ ] Promote the `TODO-verify` unit, plist and sleep commands in `level-3-desk-bench.md` once run

5. **Bench-host evidence and drills** (Level 3)
   - [ ] Run Pi 5, a Mac mini and a Windows mini PC as bench hosts
   - [ ] Laptop `lab console`, `flash`, `forward` from macOS (Windows is in issue 1); state client OS support in `remote-access.md`
   - [ ] Test `Home.socket`'s 100-character fallback and the macOS 104-byte limit
   - [ ] A shipped recipe for a deliberate `failed` result, next to the unplug demo of `broken`

6. **Coordinator deployment and CI examples** (Level 4)
   - [ ] Sizing guidance: CPU, RAM, disk and PostgreSQL by stations and runs per day
   - [ ] Test agents and workers through `https://` (Caddy), including WebSocket upgrade and timeouts
   - [ ] Measure console timing and `link_jitter` over a real WAN
   - [x] A GitLab CI example in `examples/ci/`, and a CI check that the examples parse
   - [ ] Generate image tags from the release (they went stale: 0.16, 0.17)

7. **Enforce what the docs promise** (Levels 3, 4)
   - [ ] Compare the release version, not only `PROTOCOL_VERSION`, at agent and worker registration, and show both in `hillab status`; or reword the docs to "same protocol version"
   - [ ] Windows limits (Windows 10, ARM, Python 3.11) are docs only: add a check or soften the docs

8. **Embedded Linux boards and instruments** (existing pages)
   - [ ] Document or script the first-time `hillab-recovery` write, and the canary `.wic.zst` and `.bmap` build
   - [ ] Settle the PPK2: experimental status, and macOS and Windows support (`ppk2-api` has no platform marker)
   - [ ] Settle the Shelly plug status (code says experimental; windows.md lists it as tested)

Already done in the docs, no issue needed: the `ci-submit.md` exit codes, stale tags in the docs, the `macos.md` CI and container wording, and the `bench-guide` PPK2 claim.

## 4. Page list

New pages (nav, under a "Levels" section directly below "Get started")
- `levels.md`, "Your path": one-screen map of Levels 1 to 5. Linked from the home page, quickstart and concepts.
- `level-2-first-board.md`. Sources: the quickstart's board material, bench-guide board tools, windows.md, macos.md.
- `level-3-desk-bench.md`. Sources: bench-guide, remote-agent, operating, remote-access, windows.md, macos.md, concepts (`broken` versus `failed`).
- `level-4-ci.md`. Sources: ci-submit, deploying, security, remote-agent, `examples/ci/github-actions.yml`.
- `level-5-team-lab.md`: a map, with links.
- Platform support: `platform-support.md` under Reference. Role by OS, status legend, "Verified on" column. Each level links to the rows it depends on.
- `instruments.md`, "Instruments and measurement", under "Run a lab" after the bench guide. Yes, write it. The material is split across six pages; macos.md and windows.md say nothing about GPIO or meters; `gpiod` and `smbus2` are Linux-only. Outline: which instrument for which job; host matrix; inventory (`instruments:`, `wired_to`, `gpio:`) and plan (`requires: {meter: true}`, `{gpio: true}`, `limits`); test kit (`meter.sample`, `Series`, `dut.gpio.set`, `wait_edge`); gates (`passed`, drift `delta_pct`); accuracy; adding your own. Leave a short pointer in bench-guide.

Rewritten
- `quickstart.md` becomes Level 1 and keeps its URL. "Add a board", "run on every push" and "second board and canary" move out.

Changed
- `bench-guide.md`: **decision: Level 3 is the front door; `bench-guide` stays as the Linux and Pi reference** that Level 3 links into (uhubctl, udev, tool installs, the user unit, the boundary check). Reasons: bench-guide is Pi-specific, and 421 lines can't carry a four-machine choice. I remove the PPK2 "works as it comes" claim and the instrument wiring moves to Instruments, leaving a pointer.
- `linux-boards.md`: add how to install kas (container by default, `pip install kas` for host builds) and `uuu` (only for the experimental `fastboot` driver, with its udev rule); the first-time `hillab-recovery` write (mark the exact command `TODO-verify`); canary image production (`TODO-verify`); `accept_licenses: [fsl-eula]` in `<home>/config.yaml`; first-build sizing (the 8 cores, 32 GB, 300 GB figure is a plan in notes, not enforced: label it so); USB link on NetworkManager and ifupdown; Linux-only bench hosts; SD-mux and boot-mode not built yet, and what that means for a bricked board.
- `simulation.md`: the multi-node gaps above; per-OS table of where each provider runs; `native_sim/native/64`; remove or source "nightly".
- `macos.md`, `windows.md`: fix the stale items in answer 26; link to the Levels and the platform page.
- `index.md`, `concepts.md`, `deploying.md`, `operating.md`, `ci-submit.md` (exit-code lines and tags), `install.md`: cross-links. `mkdocs.yml`: nav, and `_plans/` in `exclude_docs`.
- Changelog: the CHANGELOG is for releases; I will check its convention before adding a docs line.

## 5. Verification checklist (what a human must confirm)

Everything on Windows beyond the single Lenovo evidence is unverified. Each item gets the `!!! warning "Windows: not yet verified"` admonition where it appears.

1. WSL2 route for Level 1 on Windows: `wsl --install -d Ubuntu`, then install uv and hillab inside, `hillab init`, `hillab run --only emulated`. Confirm it reaches green, and how long it takes.
2. usbipd-win route for Level 2: `winget install usbipd`, `usbipd list`, `usbipd bind --busid`, `usbipd attach --wsl --busid`, then `hillab lab check` inside WSL2. Confirm a board flashes and the console works.
3. Docker Desktop on Windows: whether any HIL Lab command runs against it (expected: no, `hostos.posix_only` refuses first).
4. A coordinator inside WSL2 with a Windows agent connecting to it: network mode and reachability.
5. `hillab check` on native Windows: runs? (No `posix_only` guard in `cli/check.py`; windows.yml doesn't run it.)
6. `hillab lab check` on native Windows with `power: { driver: none }`: output, and what `power.cycle()` does in the scaffolded smoke test.
7. `hillab lab console`, `lab flash`, `lab forward` from a Windows laptop.
8. `Register-ScheduledTask` recipe on a second Windows machine, and after a reboot; sleep settings `powercfg` effect on the agent.
9. Windows mini PC (not a laptop) as a bench host; Windows 11 versions other than 25H2.
10. CMSIS-DAP/pyOCD, probe-rs, ST-Link, CH34x on Windows; the Zadig/WinUSB statement.
11. macOS: `brew install qemu` then `hillab run --only emulated` on `qemu_cortex_m3`, Apple silicon and Intel; time it.
12. macOS: launchd plist for an agent (marked `TODO-verify`), `caffeinate` and `pmset` commands, firewall allow rule; a Mac mini as a bench host; flash-and-run on a board plugged into a Mac; a pulled cable on a macOS host.
13. Linux: `hillab run --only emulated` on `qemu_cortex_m3` from `hillab init`; time it on a clean machine. Same for `examples/yocto-qemu --only emulated`, first and second build.
14. Level 2 Linux: the `usb:<serial>` form and `hillab lab check` on a fresh single-board setup.
15. An agent systemd user unit (derived from the daemon unit): `ExecStart` line and `enable-linger`.
16. VPS layout: a `local: false` coordinator with a worker or `--builds` agent: run end to end, and watch the `no_worker` timing with the default 10 m wait.
17. A GitLab CI pipeline calling `hillab submit` (the snippets are untested).
18. `hillab init --chip esp32c3` and `hillab run --builds-only` on ESP-IDF without a board.
19. Names I can't confirm yet: priority classes in labs.md:46; the exact `hillab-recovery` write command; the canary image build; the `fsl-eula` file location; coordinator sizing.

## 6. Questions for the maintainer

None block Phase 1. I'm proceeding on these defaults; tell me if any is wrong.

1. Label "Level". Level 1 reuses the `quickstart` URL.
2. For Windows Level 1 and 2, document WSL2 (with usbipd-win for boards) as the intended path, marked unverified, with the Windows agent route as the verified fallback.
3. ESP-IDF has no Level 1 green run: the tab says so and builds only. Is a build-only gate acceptable, or is an Espressif QEMU provider planned?
4. Is `hillab init --emulated` planned? Without it, Level 1 must say to delete or ignore the `hw` variant by running `--only emulated`.
5. Are you willing to commit to a launchd plist and an agent systemd unit in the docs before they ship in the repo? I'll mark them `TODO-verify`.
6. The proposed issues are in this file only. Do you want me to file them?

Answers (2026-12-20): 1 and 2 as proposed. 3: the ESP-IDF route will use Espressif's official QEMU build. 4: `hillab init --emulated` is wanted, not scoped. 5: yes, ship the launchd plist, the agent systemd unit and the Windows scheduled-task script in the repo. 6: filed as #38 to #45.

## 7. Addendum after authoring (2026-12-20)

`mkdocs build --strict` passes. Unverified items on the pages read "Not yet verified" (the `TODO-verify` marker is only used in this plan); `grep -n "Not yet verified" docs/*.md` finds them, and they are listed here. Windows steps sit in `!!! warning "Windows: not yet verified"` admonitions in `quickstart.md`, `level-2-first-board.md`, `level-3-desk-bench.md` (two), `simulation.md`.

Run once, by me, on macOS arm64: `hillab init`, `hillab check` and `hillab run --only emulated` on Zephyr `hello_world` (2 jobs passed, gate passed, about 15 s with SDK, west and QEMU installed). One manual run, not CI, so the matrix keeps macOS at Implemented. Also run: a coordinator and an agent on the same Mac (agent registered, `hillab status` showed 2 stations), and `hillab check` and `hillab lab check` on scratch projects without boards.

Additional checks for a human:

- Level 2: the scaffolded smoke test with `power: { driver: none }` on a board (the driver's `cycle()` and `off()` are no-ops, `station/drivers/none.py`); a pulled cable on a one-board station gives `broken`, exit 3; the canary line in the example is a placeholder; the WSL2 and usbipd-win steps.
- Level 3: layout B on one host; the systemd agent unit; the launchd plist and `run-agent.sh` (`plutil -lint` passed, `launchctl bootstrap`, reboot, `caffeinate -s` not run); sleep settings per OS; the Windows mini PC items; laptop `lab console`, `flash`, `forward` from macOS and Windows; the deliberate `failed` recipe (`tests/hil/wrong.py`: expect `failed`, exit 1, one attempt, station stays `ready`); Pi 5.
- Level 4: a real GitLab pipeline; a `no_worker` run with `wait: 1s` exits 3 (inferred from the exit-code table); what `hillab status` prints past 250 ms of jitter.
- Level 5: the priority classes in labs.md against the scheduler; the secrets and fork-PR checks were taken from secrets.md and security.md and not run.
- `linux-boards.md`: the first-time `hillab-recovery` write, the canary image build, the `nmcli` and ifupdown snippets, SW1 positions and `uuu -b emmc_all` arguments.
- Conflict to settle: the Shelly driver is labelled experimental in code ("tested against a simulated plug only") while windows.md lists it as tested on Windows. `instruments.md` keeps "experimental".
- `inventory-format.md`, `writing-tests.md` and `macos.md` still say "see the bench guide" for meter and GPIO wiring; that works through the pointer. Repoint them to `instruments.md` when convenient.

Fixed outside the guides: `ci-submit.md` exit code for a run waiting on approval (4, matches `cli/submit.py`) and version pin; stale tags in `deploying.md`, `deploy/compose.yaml` and `examples/ci/github-actions.yml`, whose comment also gave wrong exit codes.

Added by the review fixes (also marked "Not yet verified" on the pages):

- `quickstart.md`: one paragraph for macOS Zephyr (one manual arm64 run, not in CI), ESP-IDF build-only (`hillab init --chip esp32c3`, `hillab run --builds-only`) and Yocto (Linux only, build time not measured).
- `level-3-desk-bench.md`: the macOS Application Firewall rule.
- `level-5-team-lab.md`: "Break it on purpose": a fork PR's hardware jobs wait for `hillab approve <sha>`.
- `platform-support.md`: `lab lease` and `lab power` on macOS and Windows, and `status` and `logs` on Windows, are Unknown.

Verified after the merge (2026-12-20, Apple-silicon MacBook, macOS 27.2.1, a throwaway coordinator on 127.0.0.1:18470 with fake stations; the shared lab was not touched): the launchd plist and `run-agent.sh` in Level 3. `launchctl bootstrap` loaded the plist, the agent registered, a killed agent was restarted by launchd and registered again, and `caffeinate -s` held a PreventSystemSleep assertion for the agent while on AC power. Still open: a reboot with automatic login, a long idle stretch, a Mac mini, a real board. The plist ran with `HILLAB_HOME` set in the script to keep the test's state out of the real home; the doc's script doesn't set it.

Timed on 2026-12-20: Level 1, Zephyr on Linux, in a fresh `ubuntu:24.04` container on homelab (4 CPUs, 8 GB, removed afterwards): 759 s from nothing to a second green run (apt 56, uv and hillab 4, west 9, `west init` and `update` 517, Python requirements 86, SDK 39, `init` and `check` 2, first run 27, second run 19). A `west zephyr-export` printed `AttributeError: 'NoneType' object has no attribute 'err'` once; a rerun exited 0 and the run passed. The first attempt died silently after the west stage because the script used `set -e` with errors discarded; its numbers were thrown away.

Timed on 2026-12-20: Level 1, ESP-IDF build-only on Linux, in a fresh `ubuntu:24.04` container on homelab (4 CPUs, 8 GB, removed afterwards), ESP-IDF v6.1.1 and hillab-demo-esp-idf: 689 s from nothing to a second passing `hillab run --builds-only` (apt 28, uv and hillab 4, recursive clone 376, `install.sh esp32c3` 103, `init` and `check` 2, first run 88, second run 88). The demo project ships its own `hillab.yaml`; `hillab init --chip esp32c3` still wrote a lab template and `check` passed. The rom-growth gate had no baseline.

Verified on 2026-12-20: the deliberate-`failed` recipe in Level 3, through `hillab submit` on a throwaway branch of hillab-demo (since deleted) against the shared coordinator: job `failed`, one attempt, station `ready` and its health unchanged. The recipe was wrong about the exit code: with the test in no gate the run passed and `submit` exited 0; with a gate on the test, `submit` exited 1. Both runs used a `submit`-scoped token limited to project hillab-demo, revoked afterwards. `hillab run` on the coordinator host was not run.

Timed on 2026-12-20: Level 1, Yocto on Linux, `examples/yocto-qemu` with `hillab run --only emulated`, in a fresh `ubuntu:24.04` container on homelab (4 CPUs, 4 GB) that drove the host's Docker through its socket as uid 1000 (Yocto refuses to build as root; the first attempt failed on that in 30 s). The build container was capped at 8 CPUs and 20 GB at low CPU priority, on a 16-thread server shared with other work. apt 19 s, uv and hillab 4 s, clone 2 s, check 1 s. First run 9,060 s: the build 2 h 21 min (18:06:06 to 20:27:38), `ptest` about 9 min; free disk fell about 60 GB. Second run 610 s with the build reused. 4,006 bitbake tasks. The container was throttled in about 89% of its CPU periods, so more CPUs would have shortened it; memory peaked near 6 GB of the 20 GB. The same machine's `oeqa` job was `broken` ("testimage exited 2 with no results") in the first run, and again in a rerun of `oeqa` alone: kas said "All concatenated config files must belong to the same repository or all must be outside of versioning control". With `.git` removed from the project directory, the rerun passed in 83 s. The runner passes the project's kas file plus an overlay from its work directory (`runners/oeqa.py:144`), which fits the message but is my reading. Not explained: the lab's nightly `oeqa:qemu` passes. The quickstart's `git init` step for Yocto is gone for this reason. The test directory (60 GB) was removed afterwards.

Refreshed on 2026-12-20 against `main` after the equipment (#52, #53) and idle-board (#54) work: Level 3 gets a hub sentence linking shared equipment and the idle `health.board_check` behavior (from `config-format.md` and the changelog, not run on a bench), and Level 5 gets a paragraph on equipment across benches. The `hub_stuck` troubleshooting row was already in Level 3. Not rechecked: the other pages' statements about hubs and plugs beyond what these two edits cite.

Verified on 2026-12-20, checklist item 16 (VPS layout), with hillab 0.18.1 in throwaway containers on homelab on their own Docker network (removed afterwards; the shared lab was not involved): a coordinator with `execution.local: false` and the default `wait: 10m`, a project served from a local bare repository, a test with `runner: command` on `native_sim`. (A) No worker: the job ended `broken`, `no_worker`, "no connected worker that runs sims within 10m (execution.local is false)", 602 s after submit; the run `incomplete`; `submit` exit 3. (B) A worker (`hillab agent --runs sims --runs tests`, no inventory, dialing out over the tunnel) registered in under a second; the same submit passed in 8 s, exit 0. (D) Killing the worker 18 s into a 45 s test: `hillab status` showed it `lost` 15 s later; the attempt ended `broken`, `agent_error`, "unreachable ... for 600s", exactly 10 min after the kill (`UNREACHABLE_S`, `remote/workerclient.py:32`), as `remote-agent.md` says; the job was then retried, waited 10 min for a worker and ended `no_worker`, about 20 min after the kill. A submit with `--timeout 5m` exited 4 meanwhile. Bug: the retry's record was written as attempt 1, replacing the `agent_error` record on disk, and `history` showed 1 try (`Engine._synthetic_record` hardcodes `attempt=1`). `history` also shows the waiting job's duration as 0.0 s. Not covered: `--builds` on a worker (no build in this plan), TLS through a proxy, PostgreSQL.

Shipped on 2026-12-20 (issue #41, maintainer's decision): `deploy/agent/` with a systemd user unit template, a launchd plist and script, and a Windows scheduled task, all reading `KEY=value` environment files (`HILLAB_AGENT_TOKEN`, `HILLAB_ARGS`, optional `PATH`). Level 3 and `windows.md` include them with snippets instead of inline copies. Verified: the systemd template in a privileged Ubuntu 24.04 container with systemd and hillab 0.18.1 (removed afterwards), as `hillab@daemon` and `hillab@worker` with lingering; worker registered, restarted 10 s after `kill -9`, both came back after a container restart with no session, `stop` keeps it stopped. The plist and script on this MacBook against a coordinator on 127.0.0.1:18470 (cleaned up): registered; after `kill -9` of `hillab` (launchd's own process: `caffeinate` runs the command in its parent) launchd restarted it in 1 s. Not verified: the Windows files (no Windows run; derived from the recipe that ran on the Lenovo, with the command now read from `agent.env`); any of them with real boards.

Tested on real hosts on 2026-12-20, then put back as they were: sharedmac (Intel, macOS 13.7.8) ran its agent from the shipped plist and `run-hillab.sh` (files in `~/hillab-agent/svctest`, label `local.hillab.agent`) in place of its `dev.hillab.agent`: registered with `my-bench/esp32s3-a`; `caffeinate` held PreventSystemSleep; from a lease through the coordinator, `lab power cycle` (uhubctl, VL817), `lab reset` and `lab console` worked (ROM banner, POWERON); `kill -9` restarted in 1 s. jberi-lenovo (Windows 11) ran `lenovo-win` from the shipped `run-hillab.cmd` and `install-task.ps1` (task "HIL Lab agent svctest", S4U), with `hillab` from `uv tool install` (worked over SSH; the user PATH had `.local\bin`): registered with nrf54l15dk-a and esp32c6-w; `lab reset` exit 0 on both; `kill -9` restarted in 11 s. A first console check streamed 0 lines from both Windows stations; that was my test, not a bug: `lab console` without a terminal leaves a second after stdin ends, and the script ran it with stdin at EOF. With stdin held open (`sleep 25 | hillab lab console ...`) and a reset during it, esp32c6-w streamed its ROM banner (28 lines) and nrf54l15dk-a `*** Booting Zephyr OS build v4.5.0 ***` and Hello World (with the original task running the same agent). Not tested: a reboot of either host (sharedmac is a personal machine; the Lenovo dual-boots).

Verified on 2026-12-20: the `oeqa` fix (#57). `examples/yocto-qemu` with `git init` and a commit, hillab built from main at 7b38cba, `hillab run --only emulated` in a fresh `ubuntu:24.04` container on homelab (8 CPUs, low priority): build, `ptest` and `oeqa` passed, exit 0, 8,931 s; `git status` clean afterwards and no overlay left in `kas/`. The test directory (60 GB) was removed.


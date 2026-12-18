# 0013 · Phase 2b (ESP-IDF, Linux and simulation) review

Status: Phase 2b closed, accepted by the maintainer (Dec 12 2026). Every criterion of the
[Phase 2b plan](../plans/phase2b_plan.md) passes on the reference bench and in CI, with the limits
listed in each row and under **What the gate doesn't prove**.

## Bench

Phase 2a's bench, grown to a Linux coordinator and three bench agents:

* **Coordinator** (Lenovo, Ubuntu, x86-64): the daemon as a systemd service, Zephyr and
  ESP-IDF builds, `native_sim` and BabbleSim, a nightly at 03:00 and a simulation nightly at
  03:30.
* **Raspberry Pi 4** (`jigworks agent`): 2× nRF52840 DK, 2× ESP32-C3 DevKitC.
* **Beelink mini PC** (`jigworks agent`): nRF5340 DK, ESP32-C6, NXP FRDM-IMX93 (written by the
  `recovery` driver, power through a hub port).
* **An Intel Mac** (`jigworks agent`): ESP32-S3.
* **homelab** (`jigworks agent`, no stations): Yocto builds, CPU and memory capped.

Zephyr 4.5.0 with SDK 1.0.1, ESP-IDF 6.1.1, Yocto 6.0 (wrynose) through kas 5.5. Releases 0.7.0
to 0.12.1 on PyPI.

## Success criteria

| # | Criterion | Result |
| --- | --- | --- |
| 1 | ESP-IDF builds, is size-gated and passes on ESP32-C3 through an agent | **Met**: `jigworks-demo-esp-idf`, 20/20 runs (40 hardware tests: the smoke test and the Unity app), both of the Pi's C3s every run, its `rom-growth` and `must-pass` gates passed, no retries, 26 min. The same plan passes nightly. |
| 2 | A Yocto image passes ptest and oeqa on QEMU and on a real board written over USB (as amended by [0012](0012-linux-stations.md)) | **Met**: `examples/yocto-qemu` nightly, 6/6 jobs (two kas builds, ptest and oeqa on QEMU and on the FRDM-IMX93). The board is written by a recovery Linux over a USB network link, not an SD mux (0012). "In CI" here is the coordinator's nightly: Yocto builds are too slow for GitHub's runners, as the plan's risks expected. |
| 3 | Two-node BLE on BabbleSim and on two nRF52840 DKs; two-node IP on native_sim with impairments | **Met**: `examples/ble-link` on BabbleSim nightly (Dec 9–12) and on the two DKs at the gate (both tests first attempt: a notification every 0.988 s, 312 kbit/s each way, as on BabbleSim). `examples/ip-ping` nightly, clean and with 50 ms and 20% loss. The hardware half ran once at the gate and in M4, not nightly. |
| 4 | A simulated run replays: same artifacts and seed, same record | **Met for BabbleSim and for native_sim without a network**: CI reruns and compares; the simulation nightly replays both BLE tests with `--exact`, no differences on four nights. **Not for measurements taken in real time on an IP network** (round trips): outcomes and consoles replay, the timings don't, as on any host network. Documented ([simulation](../../docs/simulation.md#seeds-and-replay)). |
| 5 | Simulation teardown always cleans up | **Met**: 100 runs on the coordinator (25 each of pass, fail, timeout and kill, on BabbleSim and on an IP network), every ending right, the 50 killed runs' processes swept and recorded, nothing left on the host after any run, 81 min. CI runs a shorter version on every push. Same result as Dec 9's soak. |
| 6 | Linux lab failures are `broken` with a station diagnosis | **Met**: fakes for each diagnosis in CI; on the FRDM: power cut mid-write (`image_write_failed`, retried or quarantined), power cut mid-boot (`unexpected_reset`), a broken root filesystem (`kernel_panic`), the USB link pulled (`network_setup_failed`). `bootloader_timeout`, `login_timeout` and `ssh_unreachable` are checked on fakes only. The plan's SD-mux drill became the mid-write power cut, as the board has no SD mux. |
| 7 | Lease reuse skips reprovisioning when allowed, and the station still ends in teardown | **Met**: 7 integration tests (reuse; a failure, an untrusted run, `share_lease: false` and MCUs don't reuse; an engine error still releases); on the FRDM, ptest then oeqa took 2 image writes instead of 4, and oeqa's boot 35 s instead of 75 s. Not released yet (0.12.2). |
| 8 | Nothing regresses for Zephyr | **Met**: 100/100 runs of `jigworks-demo-zephyr` across two agents (each run: blink on an nRF52840 DK through the Pi and on the nRF5340 DK through the Beelink; 200 hardware tests), no retries, nothing flaky, 139 min. v1 plan, inventory and record fixtures load in CI (`tests/unit/test_compat.py`). |

What shipped beyond the plan's scope: runtimes (decision [0008](0008-runtimes.md): builds and
simulators in pinned containers), tool placement ([0009](0009-tool-placement.md)), environments
([0010](0010-environments.md): Zephyr and ESP-IDF versions side by side per machine), build
agents, and guides for each new piece on the site.

## What the bench taught

Problems the fakes didn't show, all fixed:

* **A board that resets mid-boot passed its test.** A power cut after the kernel started sent
  the board back through U-Boot to a login, and the test went on. Linux stations now watch for
  the bootloader once the kernel is up (`unexpected_reset`). The first fix read stale console
  output and flagged every remote write; the console is now marked at power-on.
* **An SSH session to a dead board hung instead of failing.** Writes over the USB link now use
  keepalives, and SSH's own exit code (255) reads as a lost connection, not as the command's.
* **The bench host's network stack fought the board's.** On the Beelink, systemd-networkd ran
  DHCP on the board's USB interface at each boot and then removed routing rules it didn't own,
  Tailscale's among them: the agent lost the coordinator for ~15 s per boot. Two config files fix
  it; the bench guide has them.
* **The FRDM's U-Boot has no USB**, so the plan's write path (fastboot) didn't work on it. A
  small recovery Linux kept at the end of the eMMC writes the image instead (0012's amendment).
* **oeqa can't reach a board by IPv6 link-local address** (its scp targets break); the agent
  forwards a local port instead, which skips oeqa's ping test.
* **An engine error leaked its station**, which then hung the run. Found through a bug in a
  test's spy; the engine now abandons the lease (suspect, then released).
* **A pinned toolchain disappearing stops a project's nightly** (the Zephyr demo pinned SDK
  0.17.2 after the coordinator moved to 1.0.1). That is environments working as designed: the
  run stopped at the toolchain check, before any board, until the demo moved to 1.0.1.

And about the project:

* **CI timing flakes came back** (boot, GPIO and BabbleSim tests on slow runners), and one of
  the fixes broke another test. Timing tests now get wider bounds and assert what they replace.
* **Each gate soak needed a script** (`api_soak.py`, `sim_teardown_soak.py`) to submit, wait
  and tally. See Allure below.

## What the gate doesn't prove

* **Other Linux boards and write paths.** One board (FRDM-IMX93) through one driver
  (`recovery`). The `fastboot` driver is tested on fakes only; no SD mux driver exists.
* **Long hardware soaks of Linux and multi-node tests.** The FRDM and the BLE pair ran nightly
  or at the gate, not 100 times.
* **Other people.** As in Phase 2a ([0005](0005-phase2a-gate-without-outside-teams.md)), no
  outside team has used Jigworks; ESP-IDF and Yocto users' expectations (pytest-embedded,
  `testimage` habits) are assumed, not observed.
* **Mixed topologies** (a simulated node with a real one) and `ieee802154` on BabbleSim:
  reserved, not built.

## Inspiration review

| | Borrow (candidates for Phase 3) | Diverge (still valid?) | Interoperate or replace |
| --- | --- | --- | --- |
| Jumpstarter | **Lease selectors over many labs**: Phase 3's multi-lab coordinator. **Storage drivers**: an SD mux and USB mass storage are the gaps left by this phase (only `recovery` and `fastboot` exist). | HTTP per driver call (D18). Still valid: a 1 GiB image is streamed from the agent to the board over SSH, never through the coordinator, and the agents ran over Tailscale all phase. | No. No one has asked. |
| OpenHTF | **Multi-dimensional measurements**: BabbleSim's radio dumps, ptest's per-case durations and the BLE period are each flattened to scalars plus an attachment. **Subtests**: ptest packages became groups of cases ad hoc; a first-class subtest would serve ptest, oeqa and Unity alike. | Plan-level limits and the pytest runner's own model. Still valid. | No production-test records to import. |
| Allure | **History across runs**: this gate again audited soaks with scripts over `run.json`. A per-test history view (outcomes and measurement trends over a soak or a week) would replace them. **Timeline**: lease reuse made station use harder to see (a station held between jobs); a timeline of stations by job would show it. | `broken` means lab-caused. Still valid: criterion 6 depends on it. | No requests for Allure export. |
| Labgrid, LAVA | Borrowed this phase: Labgrid's boot strategy (off, bootloader, shell, with a diagnosis per step) and LAVA's multi-node jobs (leased together or not at all). | Strategies are one fixed sequence per Linux target, not per-board classes. Still valid for U-Boot boards; revisit with a board that boots differently. | No. |

## Open items (carried into Phase 3)

* Release 0.12.2 (lease reuse and the engine-error release; on the coordinator and Beelink as a
  dev build).
* The BLE hardware test in a nightly (*done Dec 12 2026:* the coordinator's 03:30 simulation
  nightly also runs it on the two DKs, `tests/bench/sim_nightly.py --lab-home`), and a longer
  soak of the FRDM.
* An SD mux driver, and the `fastboot` driver on a board.
* "Serial port busy" once on a requalify during the drills, not reproduced.

## Next

Phase 3 (multi-lab service) may start. Its gate (spec):
two or more labs on one coordinator, untrusted PRs gated in production. A Phase 3 plan comes
first, in the shape of the Phase 2b plan, with the borrow candidates above as inputs.

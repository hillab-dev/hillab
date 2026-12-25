# 0039 · Shared equipment: hubs, plugs and other things several stations depend on

Status: **accepted** (Dec 20 2026), with the answers in section 8. Settles D80–D87 of the
[Phase 4 plan](../plans/phase4_plan.md). Raised by the maintainer after a stuck USB hub on the
Pi took four stations out on Dec 20 ("something like a hub is a source of flakiness, can we
track/manage/report that better, like we do with faulty devices?"). It runs after M7 (the
maintainer's first answer). Later that day the maintainer moved it ahead of the rest of M7
("do it now instead"), so M7's SD mux and relay drivers get the `equipment` hook when they're
written. Section 9 says how the build differs from sections 4 and 5.

## 1. The question

A station is one board and what drives it. But several stations often share one piece of
equipment that can fail by itself: a USB hub, one port of that hub, a network power plug, a
relay board, an SD mux. When that piece fails, HIL Lab sees only its stations failing, one by
one, and treats each as a board problem.

Should HIL Lab know about shared equipment, charge faults to it, take it out of service and
report on it, as it does for boards?

## 2. What happened on Dec 20

The Pi's AmazonBasics 7-port hub holds two VIA hubs: `1-1.2`, and `1-1.2.4` behind its port 4.
`esp32c3-a` is powered from `1-1.2` port 2, which stopped enumerating on Dec 17 and was put back
in use on Dec 18. Between 02:00 and 04:35 UTC:

* `nrf52840dk-b` (on `1-1.2.4` port 3) was quarantined after two canaries whose uhubctl calls
  hung in the kernel ("timed out after 20s and didn't exit when killed").
* The ESP-IDF nightly's two `esp32c3-a` jobs were `broken` (`tool_timeout`).
* A demo run's five jobs on `nrf52840dk-a` and `esp32c3-a` were `broken` (`tool_timeout`), the
  last on `uhubctl -l 1-1.2 -p 2 -a on`. The Pi's kernel log said `usb 1-1.2-port2: unable to
  enumerate USB device` (error -71).
* `esp32s3-a` (on `1-1.2` port 3) went `suspect` during the agent restarts.

Each station's health took the hit separately. Every retry and canary ran uhubctl on the same
stuck hub again, and requalifying a station would have done it once more. Nothing said "hub
`1-1.2` on the Pi".

## 3. What the code does today

* **Health is per station.** A station-kind diagnosis has a scope (`records/models.py:20`):
  `board` (the device), `bench` (hub, cable, host, tools) or `link` (the way to the agent).
  `board` and `bench` faults both count toward the station's health
  (`sched/stations.py:399–402`), which quarantines it above `health.quarantine_threshold`.
* **One shared thing is already modelled: the agent's link.** `link` faults don't count against
  the board; they're counted per agent (`Daemon.link_faults`, `sched/daemon.py:68,317–328`), and
  a canary that failed on the link gives no verdict (`sched/health.py`, `NO_VERDICT`). Since
  #32, neither does a canary that finds no board (`device_gone`).
* **A hub is a driver setting.** `power: { driver: uhubctl, hub: "1-1.2", port: 2, label: "3" }`
  (`station/drivers/uhubctl.py:42–66`). Nothing groups stations by hub, and nothing knows that
  `1-1.2.4` sits behind `1-1.2` port 4. A Shelly plug is the same: its `host` is a setting.
* **A hung tool says so** (`station/drivers/base.py:193`), but the diagnosis is a plain
  `tool_timeout` with scope `bench`, charged to the station.
* **Reporting** knows labs, agents and stations: `hillab status`, the report's station pages,
  the dashboard's lab graph (agent → station), chat events per station (`quarantined`,
  `suspect`, `drained`).

## 4. Decisions (proposed defaults)

| # | Decision | Proposed default |
| --- | --- | --- |
| D80 | The concept | **Equipment**: something one or more stations depend on that can fail by itself and isn't the board. A USB hub, each of its ports, a network power plug, a relay board, an SD mux. Each piece has an id within its agent, `<kind>:<address>`: `hub:1-1.2`, `hub-port:1-1.2#2`, `plug:192.168.8.215`. Shown with its agent, `pi/hub:1-1.2`. The agent and its link stay as they are: D82 adds a scope beside `link` and doesn't replace it. |
| D81 | Where it comes from | **The drivers declare it**, so most station files need nothing new. Drivers get an optional hook, `equipment(settings) -> list[EquipmentRef]` (a new minor API version of the driver groups). uhubctl declares its port and hub, and on Linux the hubs above it from sysfs (`1-1.2.4` is behind `hub-port:1-1.2#4`). The Shelly plug-in declares its plug. An optional `equipment:` list in a station file names pieces (`name: AmazonBasics 7-port`, `label: "3"`) and adds what no driver can see (`behind:`, for a hub powered from a Shelly plug). The agent sends the result with its registration. |
| D82 | Charging faults | A station diagnosis gets a fourth scope, **`equipment`**, naming the piece. Like `link`, it doesn't count against the board's health. **Direct evidence:** a uhubctl call stuck in the kernel (`hub_stuck`), uhubctl failing on its hub (`hub_failed`), and on Linux agents a kernel-log enumeration failure on the station's port (`port_not_enumerating`). Each is charged to the port, or to the hub when more than one of its ports shows it. **Inferred:** `bench` faults on `health.equipment_min_stations` or more stations (default 2) sharing a piece within `health.equipment_window` (default `10m`) are recharged to the nearest piece they share. Both are settings, so a lab can make inference stricter, or turn it off with `equipment_min_stations: 0`. The stations' own records keep the original diagnosis, with the equipment named beside it. |
| D83 | Equipment states | `ready`, `suspect`, `quarantined`, `drained`, as stations have. One direct fault makes a piece `suspect`. Two in a row, or an inferred fault (D82's settings), quarantines it. A station behind equipment that's out of service isn't scheduled and isn't canaried. There's no new station state: the station keeps its own, and `status` says why it's held (`behind pi/hub:1-1.2, quarantined`). Nothing switches a quarantined hub or port, so its stations' power drivers aren't called until it's back. |
| D84 | Recovery | Each kind has a **check** that changes nothing: for a hub, uhubctl lists it and reads its ports' status without switching any; for a plug, its status call. `hillab lab requalify pi/hub:1-1.2` runs the check, then one canary per port that has a station. The agent reruns the check by itself when the hub enumerates again (a replug or power cycle shows in sysfs), so a fixed hub returns its stations without a command. `hillab lab drain` and `undrain` take equipment ids too. |
| D85 | Reporting | `hillab status` lists equipment that isn't `ready`, with its stations. `hillab lab show <id>` gives its history: faults, by station and port. There's a `GET /equipment` route. The report gets an equipment page. The dashboard's lab graph gets an equipment layer between agent and station, matching the wiring. Chat gets one `equipment_quarantined` message naming the stations, instead of one per station. Audit kinds `equipment.drained`, `equipment.returned`, `equipment.quarantined` and `equipment.requalified` match the station ones. |
| D86 | Lab check | `hillab lab check` warns when every station with the same `board` label sits behind one piece of equipment, since that piece can take out a board type entirely. Today both nRF52840 DKs are behind `hub:1-1.2`. It's a warning, not an error. |
| D87 | Open to plug-ins | The `equipment` hook and `EquipmentRef` are public driver API, documented in "Writing drivers". Equipment kinds are open strings; a plug-in's kind gets its check from the same plug-in. |

## 5. Steps

1. **Topology.** The driver hook; uhubctl (with sysfs parents) and Shelly declare their
   equipment; `equipment:` in station files; the agent reports it; `hillab status`,
   `lab show` and `GET /equipment` list it. Done when the reference lab shows the Pi's two hubs
   with their ports and stations, and the Beelink's plug with the FRDM-IMX93.
2. **Charging faults.** The `equipment` scope; `hub_stuck`, `hub_failed` and
   `port_not_enumerating`; reading the kernel log on Linux agents; inferred charging. Done when
   the fake lab replays Dec 20 (two stations on a fake hub whose uhubctl hangs) with no board
   quarantined and every fault charged to the hub.
3. **States and recovery.** Equipment states; holding the stations behind it; no switching while
   it's out; the check; `requalify`, `drain` and `undrain` on equipment; the automatic check when
   a hub enumerates again. Done when the fake-lab replay quarantines the hub once and returns all
   its stations after the hub is "replugged".
4. **Reporting.** Report page, dashboard layer, chat message, audit kinds.
5. **Lab check.** D86's warning.
6. **Bench.** On the Pi, with the maintainer at the bench: unplug the hub's upstream cable
   during a run. The hub is quarantined, its stations are held, chat gets one message, and no
   board is quarantined. Plug it back in, and the stations return within a minute without a
   command. Nobody switches a hub port by hand.
7. **Docs.** Concepts (a short "Shared equipment" section), the inventory format's
   `equipment:`, the bench guide's stress test, "Writing drivers".

**Done when:** steps 1–7 pass, CI is green, and a review of the new docs is clean (criterion 9).

## 6. Not now

* Hubs on Windows and macOS. uhubctl doesn't run on Windows, and macOS has no sysfs, so a
  hub's parents aren't found there; the station file's `behind:` covers it.
* Equipment no driver can see or check: a cable, a passive hub, a power strip with no API.
  `equipment:` can name it and group stations under it for reporting and inferred charging, but
  it has no check, so it's requalified through its stations' canaries.
* Moving a station off a bad port by itself. HIL Lab reports the port; a person rewires it.

## 7. Questions for the maintainer

1. **The name.** "Equipment" (proposed) is short and doesn't clash with station or lab. It
   also avoids "fixture", which in HIL work means a test jig. Alternatives: "infrastructure",
   "shared device". The chosen name would join PRODUCT.md's terminology list.
2. **Inferred quarantine.** Two stations behind the same piece with `bench` faults within 10
   minutes quarantines it (D83). That takes several stations out on inference. Keep it, make
   it a `suspect` only, or make it configurable (`health.equipment_window`,
   `health.equipment_min_stations`)?
3. **Order.** Before the rest of M7 (proposed), or after it?
4. **Today's hub.** Until this is built, `esp32c3-a` stays on the port that wedges the hub
   (`1-1.2` port 2). Move it to `1-1.2.4` port 4 now, as `esp32.yaml`'s note says, or keep it
   there as the bench's test case for step 6?

## 8. Answers (Dec 20 2026)

1. **The name:** "equipment".
2. **Inferred quarantine:** configurable, with sane defaults. D82 has
   `health.equipment_min_stations` (default 2) and `health.equipment_window` (default `10m`).
3. **Order:** after M7. Changed the same day: now, before the rest of M7.
4. **Today's hub:** undecided. The maintainer restarted the hub on Dec 20, and every port
   enumerated again, port 2 included. `esp32c3-a` stays where it is for now. After the restart,
   `nrf52840dk-b`'s J-Link came up as `1366:0101` (no virtual COM port), and its first
   requalify failed. The second passed all three cycles.

## 9. As built (Dec 20 2026)

Where the build differs from sections 4 and 5:

* **Topology comes from the location string, not sysfs (D81).** A uhubctl location encodes
  its parents: `1-1.2.4` is port 4 of `1-1.2`, which is port 2 of `1-1`. So uhubctl declares
  the whole chain on every OS, and sysfs is read only for presence: `equipment_seen` returns
  the hub's `busnum-devnum`, or nothing when the hub is gone.
* **No new driver API version (D81, D87).** The three hooks (`equipment`, `equipment_check`,
  `equipment_seen`) are optional static methods that HIL Lab looks for, so drivers written for
  API version 1 load unchanged.
* **Inference needs the same code (D82).** Two `bench` faults behind one piece count only when
  they have the same diagnosis code. A `tool_timeout` on one station and a `console_open_failed`
  on another are probably two problems. The earlier station's fault is forgiven: its health goes
  back to what it was before that job.
* **Roll-up (D82).** A direct fault on a port counts against its hub when another port of the
  same hub had a direct fault within `health.equipment_window`.
* **A hub that vanishes (D83).** When an agent's registration (or, for the coordinator's own
  stations, a poll every 5 s) shows a hub gone, that's a direct `hub_gone` fault. When it comes
  back with a new bus address while quarantined, the daemon requalifies it by itself (D84).
* **"On hold", not "held" (D83).** "Held" already means lease reuse on the timeline, so users
  see "on hold" for a station behind equipment that's out of service. The API key is still
  `held`.
* **The graph's equipment layer came later (D85, Dec 22 2026).** Until 0.19.0 the graph and the
  table showed only pieces that weren't ready. The graph now shows every piece: one
  frame per set of stations that share equipment, titled with the chain of pieces they share, and
  a piece with one station under that station.
* **State lives on the coordinator.** `<home>/equipment/state.json` and `events.jsonl` (faults,
  state changes, sightings, requalifications); `hillab lab show <piece>` and the report read
  them.

Steps 1–5 and 7 are done; the fake lab replays Dec 20 locally and through a loopback agent
(`tests/integration/test_equipment_replay.py`).

## 10. The bench test (Dec 20 2026)

Step 6 passed on the Pi bench, on `eb8c2f4`, with every agent on the same build. The 7-port
hub is two VIA hubs in one case: `1-1.2`, with `1-1.2.4` on its port 4, and six stations
behind them.

* **A pull with no job running (20:24 UTC).** The hub's upstream cable was pulled and put back
  after a minute or two. `pi/hub:1-1.2` got one `hub_gone` fault and went `suspect`; `1-1.2.4`
  went with it and wasn't charged. On the replug every board enumerated again, and the next
  passing job on nrf52840dk-a returned the hub to `ready`.
* **A pull during a job (21:22:51–21:23:07 UTC).** A test was running on nrf52840dk-a. Its
  power switch failed (`hub_failed`) and the hub left the kernel's list (`hub_gone`) in the
  same second: two direct faults, so the hub was quarantined. `1-1.2.4` wasn't charged, the six
  stations were on hold, and no board was quarantined. On the replug the agent reported a new
  bus address; the daemon ran the hub's check and a canary on each of the four stations with
  one, and the hub was `ready` at 21:25:32 with no command. The queued runs carried on.
* **Not checked on the bench:** the chat message. Homelab has no chat room configured; the
  message is covered by the tests.

The test turned up three things, each fixed before M7c closed:

* **A pulled cable charged every hub below the one pulled** (#53). Each hub that left the
  kernel's list got `hub_gone`, so `1-1.2.4` would have gone suspect with `1-1.2`. Now only the
  topmost hub that went is charged.
* **A board whose reflash failed as the hub went was charged** (#59). nrf52840dk-b's canary
  failed 0.01 s after `hub_gone`; the error named no equipment, so the station went `suspect`.
  Now a station fault within 15 s of a hub it depends on leaving USB, either way, is the hub's.
* **Boards that looked lost weren't** (#54). Three boards were off USB for half an hour while
  listed `ready`. The first fix flagged them; reading the hub ports showed the station teardown
  had switched them off, as it does after every job. The board check that shipped
  (`health.board_check`, 15 s, `null` turns it off) only judges boards that should be on USB:
  no power driver, or its power on (uhubctl reads the port's sysfs `disable` file).

Separately, nrf52840dk-b's three `console_silent` runs were an image that printed to the UART on
a station whose console was RTT. The station is back on its serial console; `no_rtt_block`
(#60) names the mismatch and doesn't count it against the board, and issue #61 tracks keeping
such images off such stations.

Criterion 9's review of the docs found sixteen places where they said more than the code does;
all are fixed in the PR that closes M7c. Two of them are gaps in the code, filed as issues:
equipment named only in the inventory can't be checked or come back by itself (#66), and only a
`uhubctl` hub on Linux comes back by itself after a replug (#67).

## 10. Coming back on macOS, and plugs (Dec 24 2026, #67)

* **macOS.** `ioreg -p IOUSB -l -a` lists each device's location, which is uhubctl's name for it
  (`0x14130000` is `20-1.3`), and a `sessionID` that is new every time it enumerates. On sharedmac
  a board's bridge kept its location and got a new session over a power cycle. A hub hasn't been
  replugged there yet. If `ioreg` can't be read, nothing is said of any hub.
* **Shelly plugs.** Seen as when they started (now less `Sys.GetStatus`'s uptime). A plug that
  doesn't answer names itself as the equipment at fault, so its board isn't blamed.
* **Looks that take time run in the background** (`station/equipment.py`, `Watch`): every 15 s for
  anything but a hub, 5 s after a miss. An agent's report is also its heartbeat, so a plug that
  times out must not delay it. Two misses in a row mean gone, with the code `equipment_gone`.
* **`unseen_s`.** Such a piece is missed up to half a minute after it went. The report says how
  long before that it was last found, so a station fault in between is still forgiven. Older
  agents and coordinators do without it.

## 11. An inventory's own check (Dec 24 2026, #66)

* **One `check:`, not a `check:` and a `seen:`.** The same look answers both: does it work now,
  and has it come back. `usb`, `ping`, `tcp` or `command`, every 30 s through the same `Watch`.
* **A failing check holds the boards only after two faults**, as for a hub (the maintainer's
  choice). A check that's wrong about a working piece makes it `suspect` at most, and the next job
  that passes clears that.
* **What it runs stays on its host.** The coordinator asks by the piece's id. Reports, the API and
  the dashboard carry the check's kind and result; messages don't repeat the command.
* The inventory's check wins over a driver's for the same piece.

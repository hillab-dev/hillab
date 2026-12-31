---
description: The ideas behind HIL Lab, from plans, stations and leases to how it tells a failure in your code from a failure in the lab.
---

# How HIL Lab works

This page introduces the ideas the rest of the documentation builds on. Read it once before
setting up a lab or writing a plan. To get a first test running with no board, the
[quickstart](quickstart.md) is enough; the [guides](guides.md) cover what comes after it.
The [glossary](glossary.md) defines every term in one place.

<figure class="diagram">
--8<-- "docs/diagrams/overview.html"
<figcaption>The plan says what each test needs and the inventory says what each station has.
The coordinator reads both and matches them, so neither has to name the other.</figcaption>
</figure>

## The plan and the inventory

HIL Lab keeps two descriptions apart.

The **plan** (`hillab.yaml`, at the root of your repo) belongs to the project. It says what to
build, which tests to run, what hardware each test needs, the limits measurements must stay
within, and the gates that decide whether a run passes. It never names a lab, a station or a
serial number. A test asks for "an nRF52840 DK with a BLE peer", and any station that matches
can run it.

The **inventory** (`lab/*.yaml`) belongs to whoever runs the hardware. It lists the stations:
which boards are plugged in where, how to power, flash and talk to each one, and what
instruments are wired to them.

Because neither knows about the other, the same plan runs on your desk with one board, in a
shared lab with twenty, or in QEMU on a laptop. A board can be swapped or a lab rewired without
touching any project.

The [plan format](plan-format.md) and [inventory format](inventory-format.md) pages are the
full references.

## One model, MCU to Linux

The same plan, station handle, test record and report work for every kind of target:

| Target | Built with | Tested on |
| --- | --- | --- |
| [Zephyr](zephyr.md) app | `west` | Boards, QEMU, `native_sim`, BabbleSim |
| [ESP-IDF](esp-idf.md) project | `idf.py` | ESP32 boards, QEMU |
| [Yocto](linux-boards.md) image | kas | Linux boards, QEMU |

A test declares **variants**, the ways it can run: on hardware, under emulation, or on a host
simulator. One test can have all three. A test that runs on several boards at once, or on
several simulated nodes talking over a simulated radio or network, describes them as a
**topology** of named roles. See [simulation and multi-node tests](simulation.md).

## Runs, jobs and attempts

A **run** is one execution of the plan for one commit and one event: a push, a pull request,
a nightly schedule or a manual `hil run` (`hil` is an alias for `hillab`). Each event can select a
different set of tests.

A run is made of **jobs**. A job is a build, or one variant of one test on one target. Jobs run
in parallel wherever stations and workers allow.

A job has one or more **attempts**. If an attempt fails because of the lab, HIL Lab tries again,
on a different station when it can. Every attempt keeps its own record, so nothing is hidden by
a retry.

**Gates** are the run-level rules: "these tests pass", "ROM grows by less than 1%". The run's
outcome comes from its gates.

<figure class="diagram">
--8<-- "docs/diagrams/run.html"
<figcaption>An example run. <code>ble_pair</code> hit a flash failure on <code>nrf52-a</code>, which
was the lab's fault, so it was retried on <code>nrf52-b</code> and passed. <code>idle_current</code>
drew more current than its limit allows, which is the code's fault, so it wasn't retried. The
gate needs every test to pass, so the run fails.</figcaption>
</figure>

## Your code or the lab

Every failure in HIL Lab is one of two kinds, and they're kept apart everywhere: in the CLI,
the report, commit statuses, PR comments and the API.

| Status | Means | What happens |
| --- | --- | --- |
| `failed` | Your code, or your test, is wrong | The job fails. It isn't retried unless the test asks for retries |
| `broken` | The lab failed: a flash error, a board that dropped off USB, a console that went silent, a lost network link | The attempt is retried on a sibling station, and the station is checked |

HIL Lab decides which it is from **diagnoses**. Drivers and diagnosers attach a code such as
`flash_failed`, `device_gone` or `console_silent` to a failure, and each code has a kind:
`station` faults are the lab's, `code` faults are yours, and `test` faults mean the test
itself is wrong (a bad fixture, an invalid limit). A `test` fault makes the job `broken` too,
since it says nothing about your code, but it isn't retried. [Troubleshooting](troubleshooting.md)
lists the codes and what to try for each. A project can add
[diagnosers](writing-tests.md#diagnosers) of its own, for example one that reads a fault dump
and reports a crash in the BLE stack as a `code` failure.

<figure class="diagram">
--8<-- "docs/diagrams/verdict.html"
</figure>

A run's outcome follows from that:

| Outcome | When |
| --- | --- |
| `passed` | Every gate passed |
| `failed` | At least one gate failed |
| `incomplete` | Nothing failed, but the lab kept some job from finishing, so the run proves nothing |

An `incomplete` run is published to your forge as **pending**, never green and never red. A lab
problem can't block a merge by turning a PR red, and untested code can't slip through as
passed. Re-run it, or, if you're sure, `hil override` it with a reason. An override is only
allowed when every failure has a station diagnosis.

## Keeping the lab healthy

A station that fails with a station diagnosis becomes `suspect` and runs its **canary**: HIL
Lab flashes the station's known-good image and expects a banner from it. If the canary passes,
the station goes back to `ready`. If it fails, or the station keeps failing, it's `quarantined`
and taken out of scheduling until someone fixes it and runs `hil lab requalify`. An operator
can also drain a station on purpose, for maintenance. The
[inventory format](inventory-format.md#station-states) lists every state.

<figure class="diagram">
--8<-- "docs/diagrams/station-states.html"
<figcaption>How a station moves between states. Only the station's own faults make it
<code>suspect</code>; a failure in your code never does.</figcaption>
</figure>

A board doesn't have to fail a job to be noticed. While a station is idle, its agent checks every
few seconds that the board's serial ports and probe are still on USB, if the board should be
there: a board whose power HIL Lab switched off after its last job is meant to be off USB, and
a board whose power state can't be read isn't checked. A board with no power driver is always
checked; one with a power driver only when the driver can say the power is on, which of HIL Lab's
own drivers only `uhubctl` can, and only on Linux. A board missing for 15 seconds
([`health.board_check`](config-format.md), `null` to turn the check off) makes its station
`suspect`, with "board not on USB" and what's missing. Its canary waits for the board, and once
the board is back and the canary passes, the station is `ready` again. Probes are checked by
serial number on Linux hosts only.

Firmware that never boots looks like a dead board at first. When a second try ends the same way, the
canary settles it: if every station involved passes its canary, the job is `failed`, and the fault is
in your code. A station without a canary can't settle it, and the job stays `broken`.
So does a fork PR's job, after one try ([why](troubleshooting.md#the-console)).

A flaky USB cable therefore costs one retry instead of a red build, and the operator hears about
it. [Running a lab](operating.md) covers day-to-day operation.

## Shared equipment

Some faults belong to neither the board nor your code but to something several stations share: a
USB hub, one of its ports, a network power plug. When a hub hangs, every board behind it fails
its canary, and without anything else to blame each board would end up quarantined.

HIL Lab knows what each station sits behind. Drivers say so (the `uhubctl` driver knows a port's
hub, and the hubs above it, from its location), and the inventory can name what drivers can't
see, such as a passive hub. A diagnosis can name the **equipment** at fault, and then it counts
against that piece, not the board:

- A fault a driver traces to the piece itself makes the piece `suspect`, and a second one
  quarantines it. `uhubctl` hanging on a port (`hub_stuck`) is charged to that hub port; a fault
  on one port of a hub counts against the hub when another port of that hub had one within
  [`health.equipment_window`](config-format.md) (ten minutes).
- A `suspect` piece holds nothing: its stations still take jobs, and a job or canary that gets
  through it returns it to `ready` and clears its faults.
- The same bench fault (a fault in what connects a board, such as `tool_timeout`, not a board
  fault such as `flash_failed`), with the same code, from jobs on two stations behind one piece
  within `health.equipment_window` is charged to the piece, and it's quarantined at once. The
  first station's fault is taken back.
- A hub that drops off USB (its cable pulled, its power lost) is charged with `hub_gone`. A
  station fault behind it within 15 seconds either way, such as a flash that failed as the hub
  went, is the hub's too: it doesn't count against the board, and isn't charged a second time.
- A network plug that stops answering is charged with `equipment_gone`, in the same way. HIL Lab
  asks it every 15 seconds, and one missed answer isn't a fault: two in a row are.
- While a piece is `quarantined` or `drained`, the stations behind it are on hold: they keep
  their own state and health, but get no jobs and no canaries.

<figure class="diagram">
--8<-- "docs/diagrams/equipment.html"
<figcaption>The boards behind the hub aren't quarantined. Their stations wait until it's back.</figcaption>
</figure>

A piece comes back when its check passes (for a hub, `uhubctl` can read it again) and then a
canary passes on one station per hub port behind it (stations without a canary, or busy ones,
are skipped). On Linux and macOS, a quarantined hub or hub port does this by itself: when the hub
enumerates again after you replug it, HIL Lab notices and requalifies it. So does a Shelly plug,
on any system, once it answers again or has been power-cycled. A piece named only in the
inventory does if it has a [`check:`](inventory-format.md#equipment-check). A drained piece needs
`hil lab undrain <piece>`, and a quarantined one without a check `hil lab requalify <piece>`. `hil lab equipment` shows the
tree of equipment and the stations behind each piece, and `hil lab show <piece>` its state and
history.

## Measurements and history

Tests record **measurements** with units and limits: boot time, pairing time, idle current,
RSSI per channel. Builds record ROM and RAM per target. Limits decide pass or fail, and the
values are kept, so you can see a trend before it crosses a limit, and gates can catch
regressions such as ROM growth against the base branch.

HIL Lab also tracks **flaky tests**, ones that both passed and failed on the same code, and
lets you mute a known issue with an owner and an expiry date. See [flaky tests](flaky-tests.md)
and [history and the timeline](history.md).

## What decides a result

Fixed rules do. A test's exit and assertions, the limits on its measurements and the gates in
your plan say what passed and what failed. Drivers' diagnoses and each board's canary say when
the lab is to blame. By default HIL Lab calls no AI model, and you don't need one to use it.

That makes a result something you can trace: its record holds the logs, measurements,
diagnoses and attempts behind it. It doesn't make hardware deterministic. A board can behave
differently from one run to the next, which is what retries and flaky test tracking are for.

AI tools work with HIL Lab from outside, through the same commands and API as people and
scripts. They can also edit your plan like any other file, so review a change to a limit or a
muted test whoever wrote it.

## Where things run

| Piece | What it does |
| --- | --- |
| **Coordinator** | `hil daemon`. Holds the queue, schedules jobs onto stations, keeps the records and serves the API, report and dashboard |
| **Station** | A board, or a set of boards, plus the power switch, console and instruments wired to it, served by one host |
| **Lab** | A group of stations, usually at one site, with an owner who decides who may use them |
| **Agent** | `hil agent` on a bench host. Serves that host's stations to the coordinator. It connects out to the coordinator, so a bench behind NAT or a firewall needs no inbound access |
| **Worker** | `hil worker`. Optional: runs builds, simulations and test code for the coordinator, with untrusted code in a rootless container |

The smallest setup is one machine running `hil daemon` with boards plugged into it. The
same pieces scale to several bench hosts in different places
([remote stations and workers](remote-agent.md)) and a coordinator run as a service
([deploying a coordinator](deploying.md)).

You can drive HIL Lab from:

- **The command line**, with `hil run` on your own machine. See [commands](commands.md).
- **The CI you already have.** A CI job runs `hil submit` and waits for the result. See
  [running from your CI](ci-submit.md).
- **The daemon itself**, which can poll your repo or take webhooks, then post commit statuses
  and a PR comment.
- **Your laptop**, leasing a remote board to flash it, power it and open its console. See
  [working from your laptop](remote-access.md).
- **An AI assistant** in your editor or chat, if you use one. It can use the
  [MCP server](ai-tools.md#mcp-server), or run the CLI, with [JSON output](commands.md) for reading results.
  Each page of these docs also has a Markdown copy. See [AI tools](ai-tools.md).

Drivers, runners, simulators, build systems and coordinator plug-ins can come from your own
Python packages, installed beside HIL Lab. See [extending HIL Lab](extending.md).

## Coming from another tool

If you know Jumpstarter, Labgrid, OpenHTF or Allure, many terms will be familiar.
[Coming from other tools](concept-mapping.md) lines them up.

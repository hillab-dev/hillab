# How HIL Lab works

This page introduces the handful of ideas the rest of the documentation builds on. Read it
once before setting up a lab or writing a plan; the [quickstart](quickstart.md) is enough to
get your first test running. The [glossary](glossary.md) defines every term in one place.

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
| [ESP-IDF](esp-idf.md) project | `idf.py` | ESP32 boards |
| [Yocto](linux-boards.md) image | kas | Linux boards, QEMU |

A test declares **variants**, the ways it can run: on hardware, under emulation, or on a host
simulator. One test can have all three. A test that runs on several boards at once, or on
several simulated nodes talking over a simulated radio or network, describes them as a
**topology** of named roles. See [simulation and multi-node tests](simulation.md).

## Runs, jobs and attempts

A **run** is one execution of the plan for one commit and one event: a push, a pull request,
a nightly schedule or a manual `hillab run`. Each event can select a different set of tests.

A run is made of **jobs**. A job is a build, or one variant of one test on one target. Jobs run
in parallel wherever stations and workers allow.

A job has one or more **attempts**. If an attempt fails because of the lab, HIL Lab tries again,
on a different station when it can. Every attempt keeps its own record, so nothing is hidden by
a retry.

**Gates** are the run-level rules: "these tests pass", "ROM grows by less than 1%". The run's
outcome comes from its gates.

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
since it says nothing about your code, but it isn't retried. Projects can add their own
diagnosers, for example one that reads a fault dump and reports a crash in the BLE stack as a
`code` failure.

A run's outcome follows from that:

| Outcome | When |
| --- | --- |
| `passed` | Every gate passed |
| `failed` | At least one gate failed |
| `incomplete` | Nothing failed, but the lab kept some job from finishing, so the run proves nothing |

An `incomplete` run is published to your forge as **pending**, never green and never red. A lab
problem can't block a merge by turning a PR red, and untested code can't slip through as
passed. Re-run it, or, if you're sure, `hillab override` it with a reason. An override is only
allowed when every failure has a station diagnosis.

## Keeping the lab healthy

A station that fails with a station diagnosis becomes `suspect` and runs its **canary**: a
known-good image that HIL Lab flashes and expects a banner from. If the canary passes, the
station goes back to `ready`. If it fails, or the station keeps failing, it's `quarantined` and
taken out of scheduling until someone fixes it and runs `hillab lab requalify`.

| State | Meaning |
| --- | --- |
| `ready` | Available for jobs |
| `leased` | Running a job, or held by a person |
| `resetting` | Being returned to a known state after a job |
| `held` | A Linux station kept for its run's next job, so it doesn't have to be rewritten and rebooted |
| `restoring` | Having its known-good image written back |
| `suspect` | Failed with a station diagnosis or a failed reset; waiting for its canary |
| `quarantined` | Out of scheduling until requalified |
| `drained` | Taken out of scheduling on purpose, for maintenance |

So a flaky USB cable costs one retry instead of a red build, and the operator hears about it.
[Running a lab](operating.md) covers day-to-day operation.

## Measurements, not just pass or fail

Tests record **measurements** with units and limits: boot time, pairing time, idle current,
RSSI per channel. Builds record ROM and RAM per target. Limits decide pass or fail; the values
are kept, so you can see a trend before it crosses a limit, and gates can catch regressions
such as ROM growth against the base branch.

HIL Lab also tracks **flaky tests**, ones that both passed and failed on the same code, and
lets you mute a known issue with an owner and an expiry date. See [flaky tests](flaky-tests.md)
and [history and the timeline](history.md).

## Where things run

| Piece | What it does |
| --- | --- |
| **Coordinator** | `hillab daemon`. Holds the queue, schedules jobs onto stations, keeps the records and serves the API, report and dashboard |
| **Station** | A board, or a set of boards, plus the power switch, console and instruments wired to it, served by one host |
| **Lab** | A group of stations, usually at one site, with an owner who decides who may use them |
| **Agent** | `hillab agent` on a bench host. Serves that host's stations to the coordinator. It connects out to the coordinator, so a bench behind NAT or a firewall needs no inbound access |
| **Worker** | `hillab worker`. Optional: runs builds, simulations and test code for the coordinator, with untrusted code in a rootless container |

The smallest setup is one machine running `hillab daemon` with boards plugged into it. The
same pieces scale to several bench hosts in different places ([remote stations](remote-agent.md))
and a coordinator run as a service ([deploying a coordinator](deploying.md)).

You can drive HIL Lab from:

- **The command line**, with `hillab run` on your own machine. See [commands](commands.md).
- **The CI you already have.** A CI job runs `hillab submit` and waits for the result. See
  [running from your CI](ci-submit.md).
- **The daemon itself**, which can poll your repo or take webhooks, then post commit statuses
  and a PR comment.
- **Your laptop**, leasing a remote board to flash it, power it and open its console. See
  [working from your laptop](remote-access.md).
- **An agent or IDE assistant**, through the [MCP server](mcp.md).

## Coming from another tool

If you know Jumpstarter, Labgrid, OpenHTF or Allure, many terms will be familiar. [Coming from
other tools](concept-mapping.md) lines them up.

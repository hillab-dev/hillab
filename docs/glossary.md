---
description: Definitions of the terms HIL Lab uses for hardware-in-the-loop testing, grouped by topic.
---

# Glossary

The terms HIL Lab uses, grouped by topic. [How HIL Lab works](concepts.md) explains how the
main ones fit together. If you know Jumpstarter, Labgrid, OpenHTF or Allure, see
[coming from other tools](concept-mapping.md) as well.

## Hardware in the loop

Hardware-in-the-loop (HIL) testing
:   Running firmware on the real board it's built for, while a test drives the board and checks
    what it does: sending console commands, reading GPIO lines, measuring current. A host
    computer flashes the board, runs the test and records the result, so it can happen on every
    change with nobody at the bench.

    In automotive, aerospace and control engineering, HIL often means something narrower: a real
    controller connected to a real-time simulation of the machine it controls (the "plant").
    HIL Lab doesn't include a plant simulator. Here, the hardware in the loop is your board and
    whatever you wire to it.

## Projects and plans

Project
:   A repo listed under `repos:` in the coordinator's `config.yaml`. History, roles, secrets
    and fair share are all kept per project.

Plan
:   `hillab.yaml` at the root of a repo. It says what to build, which tests to run, what
    hardware each test needs, the limits and gates, and which tests each event runs. It never
    names a lab, a station or a serial number. See [plan format](plan-format.md).

Build
:   A plan entry that produces an artifact for one or more targets, with a build system or a
    command of your own.

Build system
:   What turns a build into a command: `zephyr`, `esp-idf`, `yocto`, or one an installed
    package adds. A build names it with `system:`. See
    [writing build systems](writing-build-systems.md).

Target
:   What a build is for, in its build system's terms: a Zephyr board such as
    `nrf52840dk/nrf52840`, an ESP-IDF chip such as `esp32c3`, or a Yocto `MACHINE`.

Artifact
:   A build's output, stored by content hash, with its provenance: the commit, the toolchain and
    tool versions, and the build flags.

Variant
:   One way to run a test, such as `hw` on lab hardware, `emu` under QEMU or `sim` on a host
    simulator. Each variant has a kind, `host`, `emulated` or `hardware`, which you can filter
    on with `hil run --only` (`hil` is an alias for `hillab`).

Provider
:   What runs a variant: `lab` (real stations), `qemu`, `native_sim`, `bsim` (BabbleSim), or
    one an installed package adds. It opens the attempt's nodes and sets the variant's kind. See
    [writing providers](writing-providers.md).

Selector
:   The labels a test requires of a station, such as `board: nrf52840dk` or `radio: ble`.
    Selectors can compare revisions.

Topology
:   The nodes a multi-node test needs, by role, and the medium that connects them. See
    [simulation and multi-node tests](simulation.md).

Node
:   One role in a topology, such as `client` or `server`. A node is a lab station or a
    simulated instance. In a test, `dut` is the main node and `node(role)` gives you the others.

Medium
:   What connects the nodes of a topology: `ble`, `ip`, `ethernet`, or nothing.

Seed
:   The random seed of a simulated run. It's recorded so the run can be replayed exactly.

Event
:   What starts a run and decides which tests it selects: `push`, `pr`, `tag`, `manual`,
    `submit`, or a named schedule such as `nightly` with a `cron` expression.

Gate
:   A rule over a run's results, such as "these tests pass" or "ROM grows by less than 1%". A
    gate is `passed`, `failed`, or `unknown` when the lab kept a job in its scope from
    finishing.

Baseline
:   The earlier run a gate compares against: for a pull request, the last run on the merge
    base; for a push, the last run on the same branch.

Known issue
:   A plan entry that mutes a test's failures, optionally only those whose message contains some
    text or that ran on a given variant, target or station. It has an owner and an expiry date
    at most 90 days ahead. A muted test still runs, and its failures are still recorded.
    See [flaky tests](flaky-tests.md).

Environment
:   The toolchain and workspace a build resolves to on a given machine, identified by a key.
    `hil env` shows and manages them.

## Runs and results

Run
:   One execution of a plan for one commit and one event. A run is made of jobs.

Job
:   One unit of scheduled work: a build, or one variant of one test on one target.

Attempt
:   One try at a job. A job whose attempt failed because of the lab gets another attempt, on a
    different station when one matches. Every attempt keeps its own record, and the job's
    status is that of its last attempt.

Retry
:   Another attempt at a job. HIL Lab retries `broken` jobs with a station diagnosis on its
    own. It retries `failed` jobs only when the test sets `retries`.

Diagnosis
:   A code attached to a failure that says what went wrong, such as `flash_failed`,
    `device_gone` or `console_silent`. Its kind decides the status: `station` (the lab's fault,
    so `broken`), `code` (your code's fault, so `failed`), `test` (the test is wrong, so
    `broken`) or `info` (context only). Drivers raise them, and a project can add its own
    [diagnosers](writing-tests.md#diagnosers).

Diagnosis scope
:   Which part of a station a station diagnosis blames: `board` (the device), `bench` (power,
    hub, cable or tools) or `link` (the network to the station's agent). Only `board` and
    `bench` faults count against the station's health; `link` faults count against the agent.

Test record
:   The JSON record of one attempt: phases, measurements, diagnoses, attachments, the station it
    ran on and its environment. See [record format](record-format.md).

Run record
:   The JSON record of a run: its commit, event, trust, jobs, gates and outcome.

Index
:   The database (SQLite, or PostgreSQL for larger setups) the coordinator builds from the
    records, for history and queries. `hil index rebuild` recreates it from `results/`.

Report
:   The static HTML report that `hil report` generates from the records. It works offline
    and from a CI artifact.

Flaky
:   A test that both passed and failed on the same code within the plan's window. A test that
    failed and then passed on a retry is flaky too, and is also marked `retried_pass`.

Muted
:   A failure that matches a known issue. It's recorded and shown, but gates don't count it.

Override
:   `hil override`: publishing an `incomplete` run as passed, with a reason and your name.
    Allowed only when every failure has a station diagnosis.

Triage link
:   `hil triage link`: a note that shows a known problem, such as an issue URL, next to
    failures that match a diagnosis code or test. Unlike a known issue, it doesn't mute anything.

Repro
:   `hil repro`: rebuilding a job's commit and rerunning it on the same station, to see
    whether the outcome repeats and whether the toolchain or environment changed.

## Tests

Test
:   A plan entry naming the code to run, the runner, its variants and its limits. With the
    pytest runner, each pytest test becomes a phase of the record.

Runner
:   What executes a test: `pytest`, `hillab` (the test kit), `twister`, `ptest`, `oeqa`,
    `command`, or one an installed package adds. See [writing runners](writing-runners.md).

Test kit
:   HIL Lab's own test library (`runner: hillab`), with phases, declared measurements and
    phase results, for tests written without pytest. See
    [writing a hardware test](writing-tests.md).

Phase
:   One step of a test record. A pytest test is one phase. In the test kit, a phase has a kind
    (`setup`, `teardown` or a test step) and returns a phase result.

Subtest
:   Part of a test reported as its own case. A failure inside a subtest fails it and the test,
    and the test carries on.

Measurement
:   A value a test records, with a unit and limits: a boot time, an idle current, an RSSI.
    Values are stored in SI base units. A measurement can have dimensions, with one value per
    point (such as per channel).

Limit
:   The bounds a measurement must stay within: `min`, `max`, `equals`, or a pattern (`matches=`
    in a test, `regex` in the plan). Marginal limits mark a value that passes but is close.
    Limits in the plan replace the test's own.

Monitor
:   A measurement sampled repeatedly while a block of a test runs. Every sample is judged
    against the limits, and the series is attached as a CSV file.

Attachment
:   A file stored with a test record: a console log, a meter's samples, or anything the test
    attaches with `attach()`.

Fixture
:   A pytest fixture HIL Lab provides under `hil run`, such as `dut`, `measure` or `monitor`.

## Stations and labs

Station
:   A schedulable set of hardware: one or more boards plus the power switch, console, probe and
    instruments wired to them, served by one host.

DUT
:   The device under test: the board a test runs on. In a test, the `dut` fixture.

Inventory
:   The YAML files in `lab/` that describe a host's stations: their boards, drivers, labels and
    canaries. It belongs to whoever runs the hardware. See [inventory format](inventory-format.md).

Lab
:   A group of stations, usually at one site, with an owner who decides which projects may use
    them.

Label
:   A key and value used to match stations to tests, such as `board: nrf52840dk`. Set on a
    station or a device; some are added automatically, such as `target` and `lab`.

Driver
:   Code that gives HIL Lab one capability of a bench device. Drivers come from HIL Lab or from
    an installed package. See [writing drivers](writing-drivers.md).

Slot
:   The capability a driver fills: `power`, `flash`, `console`, `gpio`, `meter`, or a general
    `instrument`.

Instrument
:   A device on a station that isn't under test: a current meter, a relay, a BLE peer.

Canary
:   The check that flashes a station's known-good image and expects its banner. A station runs
    its canary when it's suspect, and during requalification.

Known-good image
:   The image a station's `canary:` names. HIL Lab writes it back after every job, so the next
    job starts from known software. On a Linux board that takes a while; see lease reuse.

Requalify
:   `hil lab requalify`: running repeated flash, power-cycle and canary cycles that must all
    pass before a quarantined station returns to `ready`.

Lease
:   Exclusive, time-limited use of a station, kept alive by heartbeats. Jobs take leases, and so
    do people with `hil lab lease`. Every lease ends with the station being reset.

Hold
:   A lease a person keeps open with `hil lab lease --hold`, so other commands such as
    `hil lab console` can drive the station. See [working from your laptop](remote-access.md).
    The timeline's `held` band is something else: lease reuse.

Lease reuse
:   Consecutive tests of one run, each with `share_lease: true`, using a Linux board without
    writing its image again. Between them the station is kept for the run's next job, which the
    timeline shows as `held`. See
    [Yocto and embedded Linux](linux-boards.md#sharing-a-board-between-tests).

Drain
:   `hil lab drain`: taking a station out of scheduling on purpose, after its current job.
    `hil lab undrain` puts it back.

Equipment
:   Something several stations share and depend on: a USB hub, one of its ports, a network
    power plug. A fault charged to it doesn't count against the boards behind it, and while it's
    quarantined or drained they're on hold. See [shared equipment](concepts.md#shared-equipment).

On hold
:   A station behind quarantined or drained equipment: it keeps its own state but gets no jobs
    until the equipment is back.

## The coordinator and access

Coordinator
:   The machine running `hil daemon`. It holds the queue, schedules jobs, keeps the records,
    and serves the API, the report and the dashboard.

Daemon
:   `hil daemon`, the coordinator's process. While one is running, `hil run` on the same
    machine hands its work to it.

Home
:   The coordinator's data directory, `~/.local/share/hillab` by default or `$HILLAB_HOME`. It
    holds `config.yaml`, `results/`, the index and the audit log.

Agent
:   `hil agent`, running on a bench host. It serves that host's stations to a coordinator
    over a connection the agent opens, so the bench needs no inbound access. See
    [remote stations](remote-agent.md).

Worker
:   `hil worker`. It runs builds, simulations and test code for a coordinator, with
    untrusted code in a sandbox.

Host network
:   What connects the machines HIL Lab runs on: the coordinator, bench hosts, workers, laptops
    and CI. See [hosts and the host network](hosts.md).

Test network
:   A network that a test exercises, such as a board's Ethernet or Wi-Fi link or a simulated `ip`
    medium. It's separate from the host network.

Sandbox
:   A rootless container (Podman or Docker) that a worker runs untrusted code in, one per job.

Fair share
:   How a coordinator divides its stations between projects when they compete for them.

Token
:   A credential for machines and CI to use a coordinator's API, with scopes: `read`, `submit`,
    `lab`, `agent` and `admin`. `hil token create` makes one.

Session
:   What a person gets by logging in with `hil login` or in a browser. See
    [logging in and roles](identity.md).

Role
:   What a person may do in a project (`viewer`, `developer` or `maintainer`, each including
    the one before) or in a lab (`lab-admin`). Admins may do everything.

Trust
:   Whether a run's code may touch hardware and secrets. `trusted` runs come from the repo's
    own branches and tags, or from people with write access. `untrusted` runs come from other
    people's forks, and wait for a maintainer. An untrusted commit a maintainer has reviewed is
    `approved`. See [security](security.md).

Secret
:   A named value, such as a signing key, that HIL Lab hands only to trusted runs it's bound to.
    See [secrets](secrets.md).

Audit log
:   The coordinator's record of who did what: approvals, overrides, drains, tokens, logins and
    secrets.

## Extensions

Extension
:   A driver, runner, provider, build system, plug-in or backend from a Python package,
    registered under an entry-point group. HIL Lab's own register the same way.
    `hil extensions` lists what is installed. See [extending HIL Lab](extending.md).

Plug-in
:   An extension that adds to the coordinator: login, publishing, the audit log, the queue's
    order, commands or API routes. It's active when `configured(config)` returns true. See
    [writing plug-ins](writing-plugins.md).

Hook
:   A method with a name HIL Lab knows, such as `after_run`, that it calls on a plug-in at a
    set point.

Backend
:   An extension picked by name in `config.yaml`: a forge, a chat service, a sandbox, a
    secret store, an audit sink or a mirror target. See
    [writing plug-ins](writing-plugins.md#backends).

API version
:   The version of an extension group's API that an extension was written for, in its `api`
    attribute. An extension at a version HIL Lab doesn't support doesn't load.

## Status words

These words mean the same thing everywhere: in the CLI, the report, the dashboard, the API and
commit statuses.

### Jobs and attempts

| Status | Meaning |
| --- | --- |
| `passed` | It passed |
| `failed` | Your code or your test is wrong |
| `broken` | The lab failed, or the test itself is wrong. The result says nothing about your code |
| `skipped` | It didn't run |
| `queued` | Waiting to start |
| `running` | Running now |

### Runs

| Outcome | Meaning |
| --- | --- |
| `passed` | Every gate passed |
| `failed` | At least one gate failed |
| `incomplete` | Nothing failed, but the lab kept some job from finishing, so at least one gate is `unknown`. Published to forges as pending |
| `awaiting_approval` | An untrusted run waiting for a maintainer to approve its commit |
| `queued`, `running` | Not finished yet |
| `error` | The run never started |

### Stations

A station is `ready`, `leased`, `resetting`, `suspect`, `quarantined` or `drained`. The
[inventory format](inventory-format.md#station-states) says what each means and how a station
moves between them.

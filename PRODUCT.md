# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Two audiences, weighted equally. On small teams they are often the same person.

- **Firmware engineers** whose change ran on real boards, QEMU or a simulator. They come to a
  run or test to answer one question fast: did it fail because of **my code** (`failed`) or
  because of **the lab** (`broken`)? Then they want the evidence: console log, measurements,
  diagnosis codes, attempts, which station.
- **Lab operators** who keep the bench healthy. They watch stations, canaries, suspect and
  quarantined boards, the timeline of what each station was doing, and ROM/RAM size trends.

Secondary: teams evaluating whether to adopt HIL Lab, mostly through the docs site and README.
Some consider AI in testing risky or unreliable; others want their AI tools to drive the bench.
HIL Lab serves both.

## Product Purpose

HIL Lab is continuous verification infrastructure for embedded systems, MCU to Linux. It
builds and flashes firmware onto real boards (or QEMU and simulators), runs tests, records measurements and
diagnoses, and tells you whether a failure is your code or the lab. It runs from the CI a team
already has (`hillab submit`), from a laptop, or on its own with one small coordinator and no
other services. Success: a red result can be trusted to mean the code, and lab trouble is
caught, retried and quarantined without blocking anyone.

## Positioning

The `failed` vs `broken` split is first-class across everything: a lab failure is retried on a
sibling board and never turns a run red by itself; misbehaving boards are caught by canaries and
quarantined. One model (plan, station handle, test record, report) covers a Zephyr or ESP-IDF
board and a Yocto image alike. Tests record measurements with units and limits, not just
pass/fail.

Verdicts are deterministic: fixed rules decide them, and by default HIL Lab calls no AI model.
No AI is needed to use it, and features that call a model may be added as options. It is also
built for AI tools as much as for people and scripts: the plain CLI with JSON output, Markdown
docs, structured records and schemas, an MCP server, and limits on what an assistant can do. Say
both, in that order.

## Operating Context

- Run from existing CI (GitHub and others via `hillab submit`), a laptop, or a standalone
  coordinator. Bench hosts dial out to the coordinator, so labs behind NAT work. Ordinary
  networks are assumed; no VPN is required.
- The CLI is the main interface (`hillab run`, `check`, `lab check`, `history`, `report`).
  The HTTP API, MCP server and static report share one history/query layer.
- Hardware involved: USB power switching, serial consoles, flashing via west, pyOCD, esptool and
  i.MX recovery, GPIO and current meters.

## Capabilities and Constraints

Surfaces in scope for design work:

1. **Static report** (`hillab report`, `src/hillab/report/templates/`): runs, tests,
   test detail, stations, equipment, station timeline, size trends.
2. **Docs site** (hillab.run, mkdocs-material, `docs/`).
3. **Coordinator HTML pages** (login and other pages from `src/hillab/service/auth/routes.py`).
4. **A future live web UI** on the coordinator. It does not exist yet.

Binding constraints:

- **The report is self-contained and works offline.** No CDNs or web fonts. It must open from
  disk or as a CI artifact.
- **Light and dark** follow `prefers-color-scheme`.

Terminology to keep exactly: job/attempt statuses `passed`, `failed`, `broken`, `incomplete`,
`unknown`, `skipped`, `queued`, `running`, `error`; station states `held`, `restoring`,
`resetting`, `suspect`, `quarantined`, `drained`; run, job, attempt, station, lab, coordinator,
agent, plan, variant, target, project, canary, diagnosis, equipment (a hub, hub port or power
plug several stations share; it has the station states `ready`, `suspect`, `quarantined`,
`drained`, and a station behind it is "on hold", never "held", which is lease reuse).

Open (not decided): whether the report must avoid JS frameworks (today it is plain HTML/CSS with
small inline scripts); the tech stack for the future live web UI; a formal accessibility
standard.

Project status: pre-1.0 (Phase 4, the hardware loop). Anything may change before 1.0.

## Brand Commitments

- Name: **HIL Lab**. License Apache-2.0. Org/repo: hillab-dev/hillab.
- Voice in the docs: plain, direct, concrete, and honest about limits. The platform support page,
  made from `support.yaml`, says what is tested, untested and not supported in this release.

## Evidence on Hand

- What is supported, and the runs behind it: `support.yaml`.
- Reference bench: nRF52840 DK, nRF5340 DK, ESP32-C3, FRDM-MCXA153, FRDM-IMX93; power cuts,
  cable pulls and network cuts mid-test each reported `broken`; a 100-run soak across two labs
  (README).
- Drill records: `notes/evidence/*.json`.
- Design decisions: `notes/decisions/` (unpublished; the site doesn't link to them).
- Do not invent: there are no customer testimonials, adoption numbers, pricing or performance
  benchmarks.

## Product Principles

1. **Your code or the lab, at a glance.** Every surface makes the `failed`/`broken` distinction
   unmistakable and never lets lab trouble look like a code failure.
2. **Evidence over verdicts.** A status always links down to the logs, measurements, attempts
   and diagnosis behind it.
3. **Honest about state.** Show what is retried, flaky, emulated, quarantined or experimental;
   never hide uncertainty.
4. **Works anywhere.** No hosted service, network or particular CI is required to read results.
5. **Rules decide, AI is optional.** No model sets a result, changes a gate, mutes a test, lifts a
   quarantine or approves fork code on HIL Lab's behalf. A feature that calls a model is a plug-in,
   off by default, and what it says is labelled as a suggestion.
6. **Two users, one model.** Engineers and operators see the same records, organized for their
   own question.

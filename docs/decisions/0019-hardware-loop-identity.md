# 0019 · Jigworks is a hardware loop; the CI service is optional and pluggable

Status: accepted by the maintainer (Dec 14 2026), in answer to the
[drift audit](../audits/2026-12-14-drift.md) (section 12, all 24 questions). Sets the identity
and scope of the [Phase 4 plan](../phase4_plan.md). Amends the
[specification](../jigworks_specification.md)'s summary, goals, stance on upstreams and roadmap;
the spec text itself changes in Phase 4's M0.

## Why

The audit found that the repo faithfully executed a spec that was broader than the mission:
the spec says "a purpose-built CI/CD system for embedded software", while the mission is a
hardware loop. In Phase 3, 0.4% of the source lines added went to `station/`; the mission's named
interfaces (SD mux, PDU, boot mode, a test-side Linux shell) carried over two gates. No outside
user has run Jigworks yet. The maintainer is not using the bench day to day either: it waits for
Jigworks to be ready to demo to potential users.

## What changes

1. **Identity.** Jigworks is a purpose-built hardware loop for embedded systems, MCU to Linux,
   built on four pillars: flakiness as a first-class concept; physical device interfaces;
   networking (remote rigs, lab-to-coordinator links, DUT networking); one model for MCU and
   Linux. The main way in is from the CI a team already has (`jigworks submit`), and from a
   developer's laptop.
2. **The CI service is optional and pluggable, and still developed.** Builds, plans, gates and
   triggers stay. The built-in simple setup (one coordinator, SQLite, a results directory, few
   third-party services to run) remains a first-class way to use Jigworks. The service layer
   (OIDC and roles, audit log, secrets, fair share, S3, workers, sandbox and egress) and the
   integrations (forge, chat, triggers) sit behind a plug-in boundary that core does not import.
   "Proper" integrations with GitHub, GitLab and Atlassian come later as plug-ins. The service
   layer is not frozen and has no deletion date (audit Q14).
3. **Upstreams: replace natively.** Jumpstarter, Labgrid, OpenHTF and Allure are replaced by
   native features, with no runtime dependency on any of them. Export or compatibility formats
   (an allure-results exporter, say) are not a goal; they are added where they turn out to be
   useful.
4. **Compatibility.** Before 1.0, anything may break: configs, plan schema, CLI names, the HTTP
   API and the record format, with changelog notes (audit Q16).
5. **Gates.** Phase gates are checked on the reference bench and in CI, as before; a demo to
   potential users is not a gate (audit Q21). Each milestone stops for the maintainer's review
   before the next starts (audit Q22).
6. **Phase 3's M7 (supply chain)** is deferred until after the demo.

## Settled details

| Topic | Decision | Audit Q |
| --- | --- | --- |
| A second lab owner or vendor | Someone informal; needs unknown | 4 |
| Boards for the demo | Today's MCU set (nRF52840/5340 DK, ESP32-C3, FRDM-MCXA153); FRDM-IMX93 as it is; Linux breadth after | 7 |
| Hardware for later milestones | SD mux, smart plug / PDU / relay, J-Link / ST-Link / probe-rs probe: on hand or to buy | 17 |
| Drivers | Open: entry points plus one generic remote call | 18 |
| Laptop access | Console, power and flash from a laptop, through the coordinator only | 8 |
| `fastboot`, PPK2 | Kept, marked experimental until run on hardware | 19 |
| Flaky tests | Muted only by a person, with owner and expiry; a muted test still runs and is recorded but doesn't turn a gate red. Automatic retry stays for station faults | 9 |
| Flaky definition | Cross-run (the same test both passed and failed within a window); a pass on in-run retry is evidence | 20 |
| Reserved test-kit API | Finish most of it; delay the niche parts | 10 |
| `PhaseResult` | Semantics change to match OpenHTF | 10b |
| Authoring | pytest is primary; the test kit becomes a library used from pytest | 12 |
| Docs | The no-decision fixes go first | 23 |
| Records | The audit is kept at `docs/audits/`, the drill files at `docs/evidence/` | 24 |

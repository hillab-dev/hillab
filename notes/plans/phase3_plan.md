# Jigworks: Phase 3 plan (multi-lab service)

> **Retired (Dec 25 2026).** A record of its time, no longer updated; open work is in
> [GitHub issues](https://github.com/hillab-dev/hillab/issues). M1–M6 are done. What was left moved to issues: M7, signing [#164](https://github.com/hillab-dev/hillab/issues/164) and
> provenance [#165](https://github.com/hillab-dev/hillab/issues/165); a lab run by someone else [#171](https://github.com/hillab-dev/hillab/issues/171); the closed pull request noted in M6
> [#172](https://github.com/hillab-dev/hillab/issues/172). From section 4: mixed topologies [#157](https://github.com/hillab-dev/hillab/issues/157), Renode [#161](https://github.com/hillab-dev/hillab/issues/161), physical fixtures [#158](https://github.com/hillab-dev/hillab/issues/158),
> network boot [#153](https://github.com/hillab-dev/hillab/issues/153), LTP and kselftest [#154](https://github.com/hillab-dev/hillab/issues/154), A/B updates [#155](https://github.com/hillab-dev/hillab/issues/155), SD mux [#149](https://github.com/hillab-dev/hillab/issues/149),
> `fastboot` [#151](https://github.com/hillab-dev/hillab/issues/151), `ble_peer` and `medium.services` [#159](https://github.com/hillab-dev/hillab/issues/159), `ieee802154` [#160](https://github.com/hillab-dev/hillab/issues/160), and tests in
> containers [#162](https://github.com/hillab-dev/hillab/issues/162).

**Status: accepted (Dec 12 2026).** The maintainer accepted the scope (sections 1 and 4) and
D39–D48's defaults. Each milestone gets its detail when it starts, as in the
[Phase 2b plan](phase2b_plan.md).

Companion to the [specification](../specification.md) and the
[Phase 2b review](../decisions/0013-phase2b-review.md), whose borrow candidates and open items feed
this plan.

**The claim to prove:** one coordinator can serve labs that belong to different people, on
different networks, and run code it doesn't trust on their boards, without either lab, its
boards or its secrets being exposed to the other, or to the code.

**Exit gate (spec):** two or more labs on one coordinator; untrusted PRs gated in production.

What that means today, and what's missing:

* **Labs are a name, not a boundary.** Station ids carry their lab (`my-bench/nrf5340dk-a`),
  but anyone with a `lab` token can drain any station, every project sees every lab, and the
  coordinator reaches each agent at the URL it advertises: a lab must accept inbound
  connections from the coordinator (on the reference bench, over Tailscale).
* **Test code runs on the coordinator** (D20). Untrusted PRs are gated (Phase 2a: nothing
  untrusted runs until a maintainer approves the commit), but once approved, the PR's test code
  runs in the coordinator's process, next to its tokens and every lab's agent URLs.
* **People are tokens.** Scoped tokens (`read`, `submit`, `lab`, `admin`), no login, no
  per-project or per-lab roles, no audit log beyond the records.
* **One machine.** The reference coordinator is a laptop on SQLite. PostgreSQL works (CI runs
  the suite on both) but has never served a real deployment.

---

## 1. Success criteria

| # | Criterion | How it's checked |
| --- | --- | --- |
| 1 | Two labs on different networks, owned by different people, run on one coordinator; neither accepts inbound connections | A second lab at another site; a 100-run soak across both labs |
| 2 | A lab is a boundary: its admins drain, requalify and see the consoles of its own stations only; a project uses a lab only if the lab allows it | Integration tests per role; on the bench, the second lab's admin token against the first lab |
| 3 | The coordinator never runs project code: builds, simulations and test code run on workers, untrusted ones in a sandbox that reaches only its own leased stations | Integration tests; the coordinator's process tree during the soak |
| 4 | An untrusted PR in production can't escape: a fork PR that tries to read a secret or token, reach another station or lab, or outlive its attempt on the worker fails at each, and its run says so | A live fork PR from a second account with each attempt as a test, on the public demo repo |
| 5 | People log in (OIDC) and act through roles: viewer, developer, maintainer per project; lab-admin per lab. Override and approval follow the project's policy | Integration tests against a fake IdP; live with GitHub as the IdP |
| 6 | Every lease, approval, override, quarantine and secret use is in an audit log that the records reconcile with | The soak's audit log checked against its records |
| 7 | Fair share: two projects that each fill the queue both progress, within their class | A load test on the fake lab; two demo repos' nightlies at once on the bench |
| 8 | The reference coordinator runs on PostgreSQL and survives a restore drill | The bench's coordinator on Postgres; restore from a backup to a fresh machine, the index rebuilt from records |
| 9 | Nothing regresses: Phase 2b's soaks still pass, and plan, inventory and record fixtures still load | The soaks at the gate; the compatibility fixtures in CI |

Like Phases 2a and 2b, the gate is checked on the reference bench and in CI. Criterion 1 needs a
second lab owned by someone else; if there isn't one by M6, the gate needs a decision like
[0005](../decisions/0005-phase2a-gate-without-outside-teams.md) (D47).

---

## 2. Decisions to make (proposed defaults)

Numbered on from Phase 2b's D24–D38.

| # | Question | Proposed default | Needed by |
| --- | --- | --- | --- |
| D39 | Which way agents connect | **Agents dial out.** An agent opens one long-lived WebSocket to the coordinator and carries driver calls, consoles and artifact transfers over it; nothing listens on the bench host. Matches the spec's lab network control (outbound only to the coordinator) and works behind NAT. D18's messages stay as they are; only the transport turns around. Agents that advertise a URL keep working for one release. | M1 |
| D40 | What a lab is | A lab is an owner boundary: its stations and agents, its admins, and an allow-list of projects (or `public`). Lab-scoped agent tokens can register stations in their own lab only. A test's `requires` may name a lab (`lab: oakland-bench`) or a lab label (`region: eu`); by default any lab the project may use. A multi-node job's stations come from one lab unless the plan says otherwise (radio and timing between sites mean nothing). | M2 |
| D41 | Where test code runs (revisits D20) | On a **test worker**: a `jigworks worker` process, like today's build agents, that pulls attempts and runs their test code, calling drivers through the coordinator with the attempt's lease token. The coordinator's own machine may run a worker, as a separate service and user. Builds and simulations go to workers the same way (today's build agents become workers). Timing-sensitive tests still use agent-side primitives (`wait_edge`, `sample`), as under D20. | M3 |
| D42 | The sandbox | Untrusted attempts run in a rootless container per attempt (Podman or Docker, the runtime's image pinned by digest), with no secrets, no home directory, no credentials, and network to the coordinator only. Hardware is reachable only through the lease token's drivers, never by USB passthrough: the spec's "only the leased devices passed through" becomes "only the leased stations reachable". The container is swept like today's runtime containers. Trusted attempts may run without one (per worker). | M3 |
| D43 | Identity and roles | OIDC for people (GitHub first; any OIDC provider by config), short-lived sessions; tokens stay for machines and CI. Roles per project (viewer, developer, maintainer) and per lab (lab-admin), mapped from the IdP's groups or set in config. `jigworks login` for the CLI. The override and approval rules become project policy: `maintainer` by default, `lab-admin` as an option (spec). | M4 |
| D44 | Secrets | Named secrets in the coordinator's config (or a file per secret), each bound to events and trust levels (`trusted` push to `main`, say). A worker gets only the secrets its attempt's run may use, for the attempt's lifetime; untrusted runs never get any. Every use is audited. | M4 |
| D45 | Scheduling across tenants | Fair share per project within a priority class: the next job of a class comes from the project with the least recent station time, weighted (default 1). No preemption (opt-in later). A lab's own projects may get priority on its stations. | M5 |
| D46 | The production coordinator | PostgreSQL as the reference store; records and attachments in a directory or S3-compatible storage (the index rebuilt from them, as today); a container image and a systemd unit; documented backups and restore. Webhooks over HTTPS through a reverse proxy. | M5 |
| D47 | The second lab for the gate | A lab run by someone else, at another site and network, with at least one board family the first lab has. If none by M6: a lab at a second site run by the maintainer under a separate account and tokens, with the gap recorded, as decision 0005 did for outside teams. **Dec 12 2026:** the maintainer offered the Beelink on their guest network, isolated from the main one, as the second lab: a separate network and no inbound path, the same owner and site. Taken as the fallback's lab unless someone else's turns up; it moves there at the end of M1 (agents must dial out first), its lab and tokens separate from the Pi's. | M6 |
| D48 | Supply chain | Releases signed and attested from CI (PyPI attestations, Sigstore through GitHub's OIDC); records already carry artifact hashes, toolchain digests and environment locks, and gain a verifiable provenance statement (SLSA) for artifacts the coordinator builds. | M7 |

---

## 3. Milestones

About 28 weeks for one engineer: the spec's 6–9 person-months, with the core first and the
broader items (section 4) only after the gate's criteria are on track.

### M1 · Agents dial out (3 weeks)

- D39: the agent's WebSocket to the coordinator, driver calls and consoles over it, artifacts
  pushed by hash as today; reconnect with backoff; the lost-agent rules unchanged.
- The reference bench moves (Pi, Beelink, sharedmac, homelab); the advertised-URL mode kept for
  one release.

**Done when:** every agent of the reference bench runs over its own connection, with no port
open on any bench host, and the fake-driver suite passes through it.

**Status (Dec 12 2026): built, the bench moved.** The tunnel is in (faa5753): CI runs the
remote suite through it as well as directly. The four agents (Pi, Beelink, sharedmac, homelab)
dial out with their API on localhost only, and the coordinator shows each as `tunnel`. Through
the tunnels: the Zephyr demo (an nRF52840 DK on the Pi, the nRF5340 DK on the Beelink), the
ESP-IDF demo (both C3s) and the whole Yocto example (built on homelab, the 1 GiB image written
to the FRDM through the Beelink's tunnel), all passing on the first attempt. Then the ESP-IDF
example built for the S3 (the coordinator's ESP-IDF given its Xtensa toolchain) and flashed
through sharedmac's tunnel, 3 runs of 3 passing, once two bugs it found were fixed: a toolchain
installed while the daemon runs wasn't seen, and on macOS a console opened right after power-on
hit the stale USB device macOS keeps while a hub port is off (busy, invalid, or gone for a
moment).

**Done (Dec 12 2026).** The Beelink moved to the maintainer's guest network (D47): TCP is blocked
both ways between it and the main network, and on the tailnet it is `tag:lab2`, which reaches
only the coordinator's port 8780 (and SSH from the maintainer's own devices). Through its tunnel
from there, the Zephyr demo (its nRF5340, with a Pi DK) and the whole Yocto example (the FRDM's
1 GiB image, ptest then oeqa sharing the lease: 1 write) passed on the first attempt.

### M2 · Labs as boundaries (3 weeks)

- D40: labs in config (admins, allowed projects), lab-scoped agent and admin tokens; `lab` in
  `requires`; status, reports and the API filtered by what a caller may see.
- The station commands (`drain`, `requalify`, `undrain`, leases) checked against the lab.

**Status (Dec 12 2026):** **done.** Built as [decision 0014](../decisions/0014-labs.md) (accepted) sets out:
labs in the config (allowed projects, labels), `lab` and lab labels in `requires`, a multi-node
job's stations from one lab, and tokens restricted to labs and projects for every write and
read. On the bench, the Beelink is lab `guest-bench`, its agent's token restricted to it; a
`guest-bench` admin token used from the Beelink was refused every change to `my-bench`'s
stations and every look at them, its runs and its consoles (18 checks), while it could drain
its own board and read the console of a job that ran there.

### M3 · Workers and the sandbox (5 weeks)

- D41: `jigworks worker` pulls builds, simulations and test attempts; build agents become
  workers; the coordinator runs none of them.
- D42: untrusted attempts in a per-attempt rootless container; lease tokens scoped to the
  attempt's stations; secrets never there.
- Console timing (Phase 2a's layers) checked again with test code on a worker.

**Done when:** the coordinator's processes during a soak are its own only, and an untrusted
attempt that tries to read a token or reach a station it didn't lease fails as a test failure
with the attempt recorded.

**Status (Dec 13 2026): closed** (0.14.2). Both done-when checks pass on the bench, and every
part of [decision 0015](../decisions/0015-workers-and-sandbox.md) is built and bench-checked:
workers, the station proxy with attempt tokens and the per-attempt sandbox (0.14.0); sandbox
backends, environments prepared in an egress sandbox, untrusted ESP-IDF and Yocto (0.14.2).
M6 repeats the escape attempts live with a fork PR (criterion 4).

- *The coordinator runs no project code.* With `execution.local: false` and a trusted worker
  beside the daemon (same host and user: a process boundary, not isolation; a worker on another
  host comes with M5/M6), a 14-run soak (Zephyr, ESP-IDF, BabbleSim and two-board BLE on
  hardware) passed with every attempt on the worker and, in 512 samples of the daemon's process
  tree, only its own git. The first soak found the daemon still ran `west` and the tools'
  `--version` while preparing runs; fixed.
- *An escape fails as a test failure.* An approved commit's builds and tests ran in rootless
  Podman sandboxes on a worker, reaching the Pi's and the Beelink's boards through the proxy;
  probes in both found no secrets, network or writable source. A second probe tried a board
  it hadn't leased, another attempt's routes and the coordinator's API: each was refused
  (`not_leased`, in the attempt's `station-proxy.log`) and the test failed as `code`, one
  attempt, no board blamed. Two holes found on the way are fixed: the source packer followed
  symlinks out of the tree, and a commit's `.west/` could choose a worker's workspace.
- *Console timing.* The blink period through a worker: 0.07 to 0.27 ms standard deviation over
  26 runs, as through the daemon (0.16 to 0.21 ms over 223).
- *Since:* untrusted ESP-IDF builds run in the sandbox (`espressif/idf`), and untrusted runs
  prepare the environments they need in a sandbox whose only way out is an egress proxy
  (public HTTPS only); both bench-checked Dec 13.
- *Untrusted Yocto* (Dec 13): on homelab, a worker as its own user (not in the `docker`
  group) fetched through the egress proxy (46 connections, all public HTTPS), then built
  `core-image-minimal` offline in 21 min, 1920 of 1926 sstate objects from the trusted cache,
  mounted read-only. With that, every part of decision 0015 is built.

### M4 · Identity, secrets and audit (4 weeks)

**Status (Dec 14 2026):** built (0.15.0); every part of [decision 0016](../decisions/0016-identity-secrets-audit.md),
reviewed twice for security and fixed. Bench-checked: `jigworks submit`, agent names bound to
their tokens, secrets (delivery to a trusted run only, redaction, refusals) and the audit log.
Logging in through GitHub checked live on Dec 14 (a browser login, a CLI's device login
approved in the browser, fresh-login routes, logout, plain-http refused), after two fixes
(0.15.1: the approval form's Origin; a landing page). **M4 is closed.**

- D43: OIDC login (web and `jigworks login`), roles per project and lab, policy for override
  and approval.
- D44: secrets bound to events and trust levels, delivered per attempt.
- The audit log: leases, approvals, overrides, quarantines, secret uses, logins; in the store
  and as a file; `jigworks audit`.

### M5 · Fair share and the production coordinator (4 weeks)

**Status (Dec 14 2026):** built (0.16.0); every part of [decision 0017](../decisions/0017-fair-share-and-production-store.md),
reviewed by four independent reviewers and fixed. Bench-checked: the reference coordinator's index
on PostgreSQL 18, its records mirrored to an S3-compatible server (RustFS), history and the
timeline on its data; the coordinator under the hardened system unit; the restore drill on
another host (homelab, the published 0.16.0 image and a fresh PostgreSQL: 285 runs, every
count, the audit chain, station states and a token check out, in 22 s). **Closed.**

- D45: fair share per project within a class.
- D46: the reference coordinator on PostgreSQL, records in a directory or object storage,
  backups, a restore drill; a container image.
- Operating several labs needs to see them: the per-test history and the station timeline
  (Allure candidates in 0013, carried twice now).

### M6 · The second lab and production PRs (4 weeks)

**Status (Dec 14 2026):** built (0.16.1) as [decision 0018](../decisions/0018-second-lab-and-production-prs.md)
sets out, and run on the bench. **Closed.**

- The soak: 100 runs (60 Zephyr on both labs, 40 ESP-IDF) in 57 minutes, priority `pr`, three
  waiting per project. Every run finished, no daemon restart; the daemon ran only itself and its
  `git` (664 samples); the audit chain verifies and the log reconciles with the records; each
  project kept starting runs while the other's queue was full. 99 passed. The one failure,
  `my-bench/nrf52840dk-b` (`limit_exceeded`, a 0.2 s blink period), is a lab fault reported as a
  test failure: the probe's serial port held 3.4 s of output and delivered four lines at once,
  and the demo's blink test times toggles by when lines arrive. Seen once in 120 Zephyr test
  jobs. Fixed in the demo's test (jigworks-demo-zephyr 776d683): it measures over toggles that
  didn't arrive together, taking a new window when some did.
- The lab boundary: 30 of 30 checks for each lab's admin token against the other's stations,
  jobs, records and consoles. The agents listen on loopback only; without root the listener
  check can't name port 22 (SSH) and the Beelink's Tailscale ports, none Jigworks.
- The live fork PR (jigworks-demo-zephyr#3, from a second account): held untrusted until
  approved; every escape attempt failed (17 tests, 77 build-time tries), the two that ask for a
  secret refused (`secret_not_bound`); a second push waited again; nothing left on the worker's
  host; `fork_pr_check.py` passes all five items of section 3.
- The second lab has the same owner and site as the first (D47's fallback); the gap stands.
- Follow-up: a waiting run of a PR that is closed stays in the approval-by-review poll's list.

- D47: the second lab joins; a 100-run soak across both labs (criterion 1).
- A live fork PR against the public demo repo, approved, with the escape attempts of criterion 4.

### M7 · Supply chain (2 weeks)

- D48: signed, attested releases; provenance statements on built artifacts; `jigworks verify`.

### M8 · Gate (3 weeks)

- Each criterion run and recorded; Phase 2b's soaks again (criterion 9).
- Docs for each new piece: running a lab for someone else's coordinator, workers and the
  sandbox, identity and roles, secrets, operating the coordinator.
- The gate review with the inspiration review for Phase 4.

---

## 4. Also in the spec's Phase 3, and left over: in or out?

The spec puts more in Phase 3 than the gate needs. Proposed: build these after the gate's
criteria are on track, in this order, and move to Phase 4 whatever hasn't started by M8.

| Item | Source | Proposed |
| --- | --- | --- |
| Mixed topologies: a real board on the lab VLAN with simulated nodes (`ip`), per-node `provider` | Spec | After M6 |
| `jigworks submit`: an existing CI job hands HIL work to Jigworks and waits | Spec | With M4 (it needs tokens and roles) |
| Measurement series and first-class subtests (OpenHTF candidates) | 0013 | After M6 |
| Renode provider | Spec | Phase 4 unless a user asks |
| Physical fixtures as lab resources (shield boxes, attenuators, VLANs, APs) | Spec | Phase 4 |
| Linux: network boot, LTP and kselftest, A/B updates | Spec | Phase 4 |
| The live dashboard (queue view, lab map, flaky board) | Spec | Partly in M5 (history, timeline); rest Phase 4 |
| SD-mux driver, `fastboot` on a board, `ble_peer`, `ieee802154` on BabbleSim, `medium.services`, Twister and command tests in containers | 0013 open items | Phase 4, or when a board or user needs one |

---

## 5. Dependencies and parallel work

- M1 before M6: a lab on another network needs agents that dial out.
- M2 before M4: roles attach to labs and projects.
- M3 before M6: untrusted PRs in production need the sandbox.
- M7 needs nothing else and can run alongside any milestone.
- M5's PostgreSQL move can start at any time; its fair share needs M2.

## 6. Risks

| Risk | Mitigation |
| --- | --- |
| No second lab owned by someone else | D47's fallback, decided early (M2), not at the gate |
| Test code on a worker breaks console timing that works on the coordinator | Phase 2a's layers (bench-host timestamps, `matched_at`) don't depend on where the test runs; M3 reruns the timing tests and the soak before moving on |
| A container sandbox is weaker than a VM | The sandbox holds nothing worth taking (no secrets, a token for its own stations only, network to the coordinator only); a VM per attempt stays an option per worker |
| OIDC and roles add friction for a single-person lab | Tokens keep working; roles default to "the config's admins are everything" with one lab and one project |
| Agents dialing out changes the most-used protocol | D18's messages don't change; the fake-driver suite runs over both transports through M1 |
| Phase 3 is large, and the extras (section 4) crowd the core | The gate's milestones first; section 4's order and cut-off agreed now |

## 7. Needs from the maintainer

| What | Needed by |
| --- | --- |
| Accept the scope (sections 1 and 4) and D39–D48's defaults, or change them | M1 |
| A second lab: who runs it, where, which boards (D47) | M2 (decision), M6 (running) |
| An OIDC provider for the reference coordinator (a GitHub OAuth app) | M4 |
| A public HTTPS endpoint for the coordinator's webhooks and login (a domain and a reverse proxy, or a tunnel) | M4 |
| A second GitHub account for the live fork PR (as in Phase 2a) | M6 |
| Whether the reference coordinator stays on the Lenovo or moves to a server | M5 |

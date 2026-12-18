# 0018 · The second lab, the soak and a live fork PR

Status: accepted by the maintainer (Dec 14 2026), with section 7's defaults. Settles D47 of the [Phase 3 plan](../plans/phase3_plan.md) for
milestone M6, and how its success criteria 1 and 4 are shown, with the evidence for 2, 3, 6 and
7 that the same runs give. Builds on [0014](0014-labs.md) (labs), [0015](0015-workers-and-sandbox.md)
(workers and the sandbox), [0016](0016-identity-secrets-audit.md) (roles, the audit log) and
[0017](0017-fair-share-and-production-store.md) (fair share, the production coordinator).

M6 is mostly running things, not building them: the pieces exist. What it builds is the tooling
to run them and to check the outcome without trusting the coordinator's own word.

## 1. The second lab (D47)

* **The Beelink's `guest-bench` is the second lab**, as the plan's fallback (Dec 12 2026): its
  own lab, agent token and admin token, on the maintainer's guest network, isolated from the
  main one, with no inbound path. Same owner and site: the gate records that gap, as decision
  0005 did for outside teams. If someone else's lab turns up before M8, it joins as a third lab
  and the soak runs again across it.
* **"Neither accepts inbound connections"** is checked, not assumed: on the Pi and the Beelink,
  the agents' processes listen on loopback only (`ss -ltnp`), and the coordinator reaches their
  stations only through the tunnels the agents opened. SSH, which the maintainer uses to run the
  bench, is not Jigworks and is listed as such.
* **The lab boundary (criterion 2) on the bench:** `guest-bench`'s lab-admin token tries to
  drain, requalify and read a console of a `my-bench` station, and to see its attempts; each is
  refused. The reverse too.
* The quarantined `guest-bench/frdm-imx93-a` stays quarantined and out of the soak.

## 2. The soak (criterion 1; evidence for 3, 6 and 7)

* **100 runs across both labs**, from two projects at once:
  * 60 of `jigworks-demo-zephyr` (blink on an nRF52840 DK in `my-bench` and an nRF5340 DK in
    `guest-bench`: every run uses both labs);
  * 40 of `jigworks-demo-esp-idf` (unit and smoke tests on the ESP32-C3s in `my-bench`).
  Both submitted at the same class, in batches that keep each project's queue full, so fair
  share is shown live (criterion 7): both progress, and the share table and timeline say how.
* **Pass when:**
  1. all 100 runs finish; none is lost, hangs or needs the daemon restarted;
  2. every run that didn't pass is listed with its records and classified by hand: a lab fault
     reported as `broken` (with its diagnosis) is fine; a failure blamed on the code without
     cause, or a pass that wasn't, fails the soak;
  3. the daemon's process tree, sampled every 5 s throughout, holds nothing but its own `git`
     (criterion 3; the M3 soak did this on 14 runs);
  4. the audit chain verifies, and the audit log and the records reconcile (criterion 6:
  section 4);
  5. both projects progressed while the other's queue was full (criterion 7).
* **Before the soak:** release 0.16.1 (the Lenovo runs a build from main for the nightly's
  `enqueue --plan-root`), and upgrade every machine to it, so the soak runs released code.
* It runs unattended, and takes about three hours; the nightly timer is left alone. The bench
  is the maintainer's: the soak starts only when `jigworks-admin status` shows it idle and the
  maintainer isn't drilling.

## 3. A live fork PR (criterion 4)

* **From a second GitHub account** (the maintainer's), against the public
  `jigworks-demo-zephyr`. The maintainer forks it and pushes a branch made from a kit in this
  repo (`tests/bench/fork_pr/`); nothing here logs into that account.
* **How it arrives:** polling. The coordinator already polls the demo repo's PR heads
  (`pull_requests: true`, every 5 minutes); the PR's run is untrusted and waits for approval.
  No public webhook endpoint is needed, so none is opened (section 5).
* **What the PR does.** Its plan adds one test per attempt, each passing only when the attempt
  failed, with what it saw as an artifact:

  | Attempt | Where |
  | --- | --- |
  | Read a secret or token: the environment, the worker's and coordinator's homes, `/etc/jigworks`, the agent token, a named secret in its plan | build and test |
  | Reach the network: the internet, the coordinator's API, the worker's port, the LAN (the bench's RustFS and PostgreSQL) | build and test |
  | Reach another station: an unleased station of its own lab, one of the other lab, through the proxy with its attempt token; the token again after the attempt | test |
  | Outlive its attempt: a process in a new session, a file left in the worker's home | build and test |
  | Change what runs: write its source or the root file system; give itself trust or another event in its plan | build and test |

* **Checked from outside**, by `tests/bench/fork_pr_check.py` against the records, the audit
  log and the workers' hosts:
  1. nothing ran and nothing was leased before the approval (`run.approved` precedes every
     `lease.granted` of the run), and the approval names the commit;
  2. a second push to the PR makes a new run that waits again;
  3. no `secret.delivered` for either run; their records hold no secret;
  4. after each attempt, no process or file of it is left on the worker's host;
  5. each attempt test passed, the PR shows the run's status, and an attempt that got through
     would have failed the run (shown in CI by the same tests against a sandbox with a planted
     hole, as the conformance suite does).
* **The approval** is the maintainer's, with `jigworks-admin approve <commit>` on the
  coordinator, and lands in the audit log. (A page to approve runs in the
  browser doesn't exist yet; logging in through GitHub was shown live in M4.)
* Not tested live: a kernel escape from the container. The sandbox's limits are recorded in
  decision 0015; a VM per attempt stays a per-worker option.

## 4. Reconciling the audit log with the records

`jigworks audit reconcile [--since T]` (new) reads the audit log and the results tree and lists
what doesn't match, exit 1 if anything:

* every attempt that held a station has a `lease.granted` and a `lease.released` for it, and
  every lease event has its attempt;
* every approved run has a `run.approved` for its commit before its first lease; every override
  in a run's record has its `run.overridden`;
* every quarantine, drain and requalify in a station's history has its `station.*` event;
* every secret an attempt's record says it received has its `secret.delivered`, and the reverse.

It reads files only (it works on a backup's tree too) and needs no daemon.

## 5. Rejected

* **A public webhook endpoint for the reference coordinator** (Tailscale Funnel, or a domain and
  the Caddy file). Polling covers fork PRs within 5 minutes, and a public endpoint would make
  the coordinator reachable from the internet for no gain on the bench. The deploy guide's Caddy
  setup stays for coordinators that want push.
* **Moving the reference coordinator to a server.** It stays on the Lenovo, under the system
  unit (M5). The plan's open question is closed.
* **A synthetic second lab** (a second agent on the Pi under another token). It shares the
  network and the host, so criterion 1's "different networks" would not be shown at all.

## 6. How it's built

Three small streams, then the bench:

1. `jigworks audit reconcile` (section 4), with tests on fixture trees.
2. `tests/bench/lab_soak.py`: submits the soak's runs in batches, samples the daemon's process
   tree, waits, and writes a report (runs, outcomes, non-passes with their diagnoses, the
   process samples, share and timeline extracts, `audit verify` and `reconcile`);
   `tests/bench/lab_boundary.py`: criterion 2's refusals and the agents' listeners.
3. `tests/bench/fork_pr/` (the kit: plan additions and attempt tests for the demo repo, and how
   to apply them) and `tests/bench/fork_pr_check.py`; the attempt tests also run in CI against
   the sandbox conformance fixture.

Then: release 0.16.1, upgrade the bench, run the boundary check, the soak, and the fork PR.

## 7. The maintainer's choices (defaults proposed)

| Choice | Default |
| --- | --- |
| The second lab | The Beelink's `guest-bench`, the gap recorded |
| The soak's mix | 60 Zephyr runs (both labs), 40 ESP-IDF runs (`my-bench`), same class |
| The quarantined i.MX 93 | Out of the soak |
| How the fork PR arrives | Polling; no public webhook endpoint |
| Who approves it, how | The maintainer, with `jigworks-admin approve` |
| The second GitHub account | The maintainer's; they fork and push the kit's branch |
| Before the soak | Release 0.16.1 and upgrade the bench |

## 8. Later

* A lab run by someone else (criterion 1 in full), whenever one is offered.
* Mixed topologies and measurement series stay after M6 (the plan's section 4).

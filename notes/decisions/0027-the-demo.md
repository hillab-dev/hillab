# 0027 · The demo, scripted

Status: accepted by the maintainer (Dec 16 2026), with section 8's answers: the coordinator gets
a public HTTPS address (Tailscale Funnel on the bench); one new demo repository; the script cuts
the power through the hub. Settles D63 of the [Phase 4 plan](../plans/phase4_plan.md) for milestone
M6 and criterion 8.

## 1. What exists

* **Every piece, apart.** The examples build and test each board family (M5's
  [evidence](../evidence/m5-examples-20261216.json)): Zephyr on nRF52840, ESP32-C3 and
  FRDM-MCXA153; ESP-IDF on ESP32-C3; Yocto ptest and oeqa on the FRDM-IMX93. M4's flaky demo
  showed a muted test. `tests/bench/power_drill.py` cuts a station's hub port mid-test. `jigworks
  lab console` works from a laptop through the coordinator (criterion 4), and reads stdin when
  there's no terminal.
* **`jigworks submit` from another CI**, with a copyable Actions workflow
  (`examples/ci/github-actions.yml`) and [docs](../../docs/ci-submit.md).
* **No one place runs them together**, and the coordinator is reachable only on the
  maintainer's tailnet: a GitHub-hosted runner can't submit to it.
* **No test uses `dut.shell`** outside the unit and integration tests.

## 2. The demo repository

A new public repository, `jigworks-dev/jigworks-demo`, with one plan:

* **Zephyr**: the HIL demo app on nRF52840 DK (two boards, so a pulled one has a sibling),
  nRF5340 DK and ESP32-C3; the ticker app on FRDM-MCXA153. pytest tests: `smoke`, `stability`.
* **ESP-IDF**: the demo app on ESP32-C3, its smoke test and Unity tests.
* **Yocto**: the FRDM-IMX93 image (kas, cached downloads and sstate on the homelab), its ptest,
  and a pytest test that logs in over `dut.shell` and checks the running system (kernel, a
  service, a file written and read back).
* **A flaky test**, failing about half the time, muted in the plan's `known_issues:` with an
  owner and an expiry.
* **`.github/workflows/hil.yml`**: on push and by hand, `jigworks submit` to the coordinator's
  public address; the job fails when the gate does. It needs `JIGWORKS_URL` (a variable) and
  `JIGWORKS_TOKEN` (a secret) in the repository's settings: the maintainer creates the token
  (`submit`, `read`, this project only) and sets the secret; Claude never handles it.
* Until the next release reaches PyPI, the workflow installs Jigworks from this repository at a
  pinned commit.

## 3. The public address

* **The bench**: Tailscale Funnel on the Lenovo, in front of the coordinator's API
  (`https://lenovo-ubuntu.tail4fde9.ts.net`), set by the maintainer. On for the dry runs and the
  demo; the checklist says how to turn it off. The docs keep leading with a reverse proxy
  (Caddy, nginx) and a normal certificate: Funnel is one way to get a public name, not a
  requirement.
* **Before it goes on**, the public surface is reviewed: every route that answers without
  credentials, brute force on tokens, the agent tunnel before authentication, webhooks, trust
  given to loopback (behind a local proxy every caller looks like 127.0.0.1), request sizes and
  long polls, cookies. Whatever the review finds that matters is fixed first.

What the review found (Dec 16 2026), and what changed:

* **Bodies were read before credentials were checked**, with no size limit: FastAPI parses a
  JSON body before a route's dependencies run, and the station proxy read a refused request's
  whole body. Now a middleware caps every TCP request at 1 MiB (5 MiB for `/hooks`) before
  anything reads it, answered `413`, and a refusal reads at most 1 MiB. The proxy's artifact
  uploads are exempt: they check their grant, need a `Content-Length`, have their own cap and
  are streamed.
* **Anyone could block logins**: a thousand pending logins or device codes refused the next
  for ten minutes. Now a full table drops the oldest.
* **`/docs`, `/redoc` and `/openapi.json` answered anyone**: off over TCP.
* **`/hooks` said which repos the coordinator runs** (`404` for an unknown one, `403` naming
  one with no secret): one `401` for every refusal, the reason in the log.
* **Sound as it was**: 256-bit tokens, sessions, grants and device codes compared in constant
  time (no rate limit needed); `__Host-` cookies, Secure, HttpOnly, SameSite=Lax; CSRF checked
  against `auth.public_url`, which must be set to the public name. The agent tunnel needs its
  token before it upgrades.
* **Left as it is**: forwarded headers from loopback are trusted by uvicorn (they only change
  the address shown in the audit log and on the device page); `tokens.json` is read on every
  request; no per-caller limit on long polls and event streams. None lets a caller without a
  credential do more than the above.
* **The device login can be used for phishing**, like every device flow (RFC 8628 section
  5.4): starting one needs no credential, so someone can start one and send a user its link.
  The approval page names the client and says to approve only a code just seen in one's own
  terminal; `docs/deploying.md` says the same.

## 4. `tests/bench/demo.py`

Run from the maintainer's laptop, logged in to the coordinator (`jigworks login --url`), with
`gh` and SSH to the bench hosts. One run:

1. Starts the workflow on the demo repository (`gh workflow run`) and finds the coordinator
   run it submits.
2. When the nRF52840 `stability` test is in its main phase, cuts that station's hub port over
   SSH, as `power_drill.py` does. Checks: that attempt is `broken` with a station diagnosis,
   the job is retried on the sibling and passes, the station goes `suspect` and its canary
   then makes it `ready` or `quarantined`.
3. Checks the flaky test is recorded and muted, and the gate passes either way.
4. Opens a station's console from the laptop through the coordinator (`jigworks lab console`
   on a free station, without a terminal) and checks the board answers.
5. Checks the FRDM-IMX93 ptest and the `dut.shell` test passed, and the other boards' tests.
6. Checks the Actions job passed, prints the report's link and the test history.
7. Requalifies the station it cut, so the next run starts clean.

It is Python, not shell: it follows the run's events through the API and reuses the CLI's
client. It exits non-zero on any miss and writes the run's facts to a JSON file. Criterion 8 is three
such runs in a row. `tests/bench/demo.md` is the checklist for showing it to people: the setup, what
to say at each step, and where to pull the cable by hand instead.

## 5. The quickstart, from a clean machine

`docs/quickstart.md` (included from the README) is followed literally on a clean Ubuntu machine
(a fresh VM or container) and on a clean macOS user, with only what the simple setup needs. What
breaks or isn't said gets fixed in the docs or the code.

## 6. Criterion 9

A docs review at the end: every command, option, driver and route the docs name exists, and
nothing claims what the code doesn't do. The CI check that compares documented commands and
drivers with the code runs as today.

## 7. Not in M6

* A release. Cutting 0.17.0 (PyPI, the image) is the maintainer's call after M6's review.
* Hosting the demo anywhere but the bench.

## 8. Answers (Dec 16 2026)

1. **How GitHub Actions reaches the coordinator**: a public HTTPS endpoint (chosen over joining
   the tailnet from the job, a self-hosted runner, or polling only). The way: Tailscale Funnel
   (chosen over a Cloudflare Tunnel or Caddy with a port forward).
2. **The repository**: one new demo repository (chosen over reusing the existing demo repos).
3. **The power pull**: the script cuts the hub port; by hand is the live option (chosen over by
   hand in every run).

## 9. Results (Dec 16 2026)

Criterion 8 passed: runs 5, 6 and 7 of `tests/bench/demo.py` passed in a row, each through
GitHub Actions and the coordinator's public address
([evidence](../evidence/m6-demo-20261216.json)). In each, the pulled nRF52840's `stability`
attempt was `broken` (`device_gone`) and passed on its sibling; `link` failed and was muted
by issue #1; ptest and the `dut.shell` test passed on the FRDM-IMX93; the console from the
laptop answered.

What the earlier runs found, and fixed:

* Two sends of one image to a worker at once broke one of them, and a worker's failure counted
  against the board (7966903).
* scp to an IPv6 address needs brackets (634abcf).
* A requalified station kept its old fault rate, so its next fault quarantined it (0f1428c).
* The script: its own bugs (9fe09d2), and one lost event read through the public address
  ended it (c7cda27).

Seen and left as they are:

* **The nRF52840 DKs' consoles lose input now and then**: about one ping in 8,000, once per 40
  boots (20 runs of 200 pings on each DK; J-Link MSD was already off). A resend recovers it.
  Jigworks reports it as the test's failure (`failed`), though it is the serial link's;
  telling the two apart is a later diagnosis.
* **After a pull, the J-Link on `nrf52840dk-b` sometimes comes back as product `0101`** without
  its serial port, and stays so; the canary quarantines the station and a requalify brings it
  back. Two of runs 5–7.
* **The Beelink's tunnel to the coordinator dropped once** (a keepalive timeout; twice in three
  days): the attempt was `broken` as a link fault, not the board's, and its retry passed.

### The quickstart on a clean Ubuntu machine (Dec 17 2026)

A fresh Ubuntu 24.04 container on the Lenovo, no board on USB, following Zephyr's getting
started guide and then the README's quickstart word for word, with the dev96 wheel in place of
PyPI's 0.16.1 (the docs describe main). `init` wrote its template and said no board was found;
`check` printed the job graph and why the board job can't run (no `nrfutil`, no serial access);
`lab check` named the missing `nrfutil` and the `CHANGE-ME` console port; `run` built both
targets, passed the QEMU test and ended `incomplete` (exit 3) on the board it lacks; `report`,
the daemon, `status`, `run` through the daemon and `token create` worked as written.

Fixed from it: a station still holding the template's `CHANGE-ME` was tried three times as
`device_gone` and its fault rate raised; it is now `bad_config`, naming what to fill in. Not
ours: Zephyr's guide runs `west zephyr-export` before `west packages pip --install`, which it
needs (`jsonschema`); `west build` works without it.

The board half, on the Pi with its two ESP32-C3 DevKitCs (drained on the coordinator meanwhile):
a fresh home, venv and Zephyr workspace (shallow, only `hal_espressif`, for the Pi's disk; the
system packages were already there), then the README from `pip install` on. `init` found both
boards and their hub ports; `check` placed the board job on them; `lab check` proved each
board's wiring by switching its port; the hardware test passed here, with `--only hardware`,
and through a daemon. The QEMU build failed for want of the `cmsis_6` module the trimmed
workspace left out. Fixed from it: the README now says the emulated test `init` adds needs
the Arm toolchain and QEMU, and how to drop it. Learned: a second Jigworks on a bench host
switches off the ports its inventory says it powers when it tears down, drained or not on the
coordinator; the walk's teardown left both ESP32-C3s off until they were switched back on.
Also: both ESP32-C3s sit on switchable ports (hub 1-1.2, ports 2 and 3) though the bench's
inventory gives them no power control; they have it now.

### The quickstart as a new macOS user (Dec 17 2026)

`jwtest`, a new standard user on the bench's Intel MacBook Pro (macOS 13, its last), with its
ESP32-S3 drained meanwhile, without admin rights. Zephyr couldn't be set up there: Homebrew has
no bottles for macOS 13, so `cmake`, `dtc` and QEMU would build from source, and Zephyr's
Python requirements don't build either (`ruamel.yaml.clib` on Python 3.15, `cbor2` on 3.13),
so no SDK was installed. Jigworks itself installs and runs on 3.15. Its steps did what they
should without a Zephyr: `check` printed the graph, `lab check` named the template's
placeholders, `run` refused for want of the SDK (exit 2, through a daemon too). Fixed from it:
`init`'s template named `/dev/serial/by-id/` ports, which a Mac lacks; without sysfs it names
them `usb:CHANGE-ME` and says detection is Linux's. Also from this walk: the README asks for
Python 3.12+ (Zephyr 4.5's `PYTHON_MINIMUM_REQUIRED`, which `jigworks check` now compares with
the Python it runs on). The maintainer closed M6 with this result: a walk on a current Apple
silicon Mac (builds and QEMU) is not done.

### M6 closed (Dec 17 2026)

Criterion 8 passed three runs in a row; criterion 9's review is done; the quickstart was walked
on a clean Ubuntu machine, with boards on the Pi, and as a new macOS user (as far as that Mac
allows).

### Criterion 9 (Dec 17 2026)

Three reviews of the user docs against the code, each without the others' notes: 34 findings,
all fixed or answered. Code that the docs were right about and the code wasn't: a Linux boot
that fails in a pytest test (`dut.boot_to_shell()`) was `test_error`, never retried; `jigworks
run` through a daemon exited 1, not 2, for a run that never started; the body cap's 413 used a
different error shape from the rest of the API. Docs that had drifted: the API reference (what
answers without a token, optional bodies, the event stream), security (pending logins, scopes,
fresh-login actions), deploying (a table pasted into a sentence), remote agents (where test
code runs), the README's status line, concept mapping (leases, flaky, known issues), adopting,
plan format (variant keys, `secrets`, the `submit` event), record format, Linux boards,
writing drivers, the bench guide, the ip-ping example and the demo checklist. Open: macOS
13 versus 27 in `docs/macos.md` (which Mac verified uhubctl). A variant's `machine` key is
accepted but unused.

# Jigworks

<!-- --8<-- [start:intro] -->

A purpose-built hardware loop for embedded systems, MCU to Linux. Jigworks flashes your firmware
onto real boards (or QEMU and simulators), runs your tests, records measurements and diagnoses,
and tells you whether a failure is **your code** (`failed`) or **the lab** (`broken`). Use it
from the CI you already have (`jigworks submit`), from your laptop, or on its own with one small
coordinator and no other services.

* **Flakiness is first-class.** A lab failure is retried on a sibling board and never turns a run
  red on its own; boards that misbehave are caught by canaries and quarantined.
* **Real device interfaces.** USB power switching, serial consoles, flashing through west,
  pyOCD, esptool and i.MX recovery, GPIO and current meters, on bench hosts that dial out to the
  coordinator, so labs behind NAT just work.
* **One model, MCU to Linux.** The same plan, station handle, test record and report for a Zephyr
  or ESP-IDF board and a Yocto image.
* **Measurements, not just pass/fail.** Tests declare measurements with units and limits; ROM and
  RAM are tracked per target with regression gates.

> **Status: pre-1.0, Phase 4 (the hardware loop) under way.** Zephyr, ESP-IDF and Yocto (kas).
> Proven on a reference bench: nRF52840 DK, nRF5340 DK, ESP32-C3, FRDM-MCXA153 and one Linux
> board (FRDM-IMX93), with power cuts, cable pulls and network cuts mid-test each reported
> `broken`, and a 100-run soak across two labs. Drivers come from any installed package
> ([writing drivers](https://jigworks-dev.github.io/jigworks/writing-drivers/)); the first outside one,
> for a Shelly smart plug, is tested against a simulated plug. Not built yet: SD mux, boot-mode
> control. `fastboot` and PPK2 are experimental (never run on hardware). An optional service layer
> (login and roles, secrets, audit log, fair share, S3, sandboxed workers) is in the box but not
> needed. Anything may change before 1.0 ([decision 0019](https://jigworks-dev.github.io/jigworks/decisions/0019-hardware-loop-identity/),
> [Phase 4 plan](https://jigworks-dev.github.io/jigworks/phase4_plan/)). Documentation:
> **[jigworks-dev.github.io/jigworks](https://jigworks-dev.github.io/jigworks/)**.

<!-- --8<-- [end:intro] -->

## Quickstart (under an hour)

<!-- --8<-- [start:quickstart] -->

**You need**, before starting the clock:

* Linux for hardware (on macOS, builds and QEMU work; hardware is untested there), Python 3.12+:
  Zephyr's minimum (Jigworks alone needs 3.11; `jigworks check` warns if your Zephyr wants newer).
* A working [Zephyr workspace and SDK](https://docs.zephyrproject.org/latest/develop/getting_started/index.html):
  `west build -b <your board> samples/hello_world` works.
* Your app's repo. No app handy? Copy `zephyr/samples/hello_world` into a new git repo.
* A supported board on USB: an nRF52840 DK (also needs [nrfutil](https://www.nordicsemi.com/Products/Development-tools/nRF-Util)
  with its `device` command, and SEGGER J-Link) or an ESP32 DevKitC. Tool installs, permissions
  and pitfalls: the [bench guide](https://jigworks-dev.github.io/jigworks/bench-guide/).
* Optional: `qemu-system-arm` and the SDK's Arm toolchain (`west sdk install -t
  arm-zephyr-eabi`) for the emulated test `init` adds on `qemu_cortex_m3`, whatever your board;
  without them, delete its `emu` variant from `jigworks.yaml`, or it fails the gate. And a USB
  hub that switches per-port power for power-cycling ([bench guide](https://jigworks-dev.github.io/jigworks/bench-guide/#usb-hub-power-switching)).

```sh
# install into the same Python environment as west
pip install "jigworks[hardware]"

cd your-zephyr-app-repo
export ZEPHYR_BASE=~/zephyrproject/zephyr   # if the app lives outside your west workspace
jigworks init --board nrf52840dk/nrf52840   # or esp32c3_devkitc/esp32c3, esp32s3_devkitc/esp32s3/procpu, ...
```

`init` writes `jigworks.yaml` (the plan), `tests/hil/smoke.py` (a hardware test) and
`lab/stations.yaml` (your bench), filled in from the boards it finds on USB: probe serial,
stable console port and, on a switchable hub, the hub port. It prints what it found; plug the
board in first.

1. **Check the plan and the lab.**

    ```sh
    jigworks check            # validates the plan, prints the job graph per event
    jigworks lab check        # driver self-checks, then power-cycles each board and flashes its canary
    ```

    Both say what's missing (a tool, a permission, the workspace) and how to fix it.

2. **Run it.**

    ```sh
    jigworks run                       # build, QEMU and hardware: everything `manual` selects
    jigworks run --only hardware       # just the boards
    jigworks report && xdg-open ~/.local/share/jigworks/report/index.html
    ```

    A first run takes a couple of minutes (builds). Exit codes: `0` passed, `1` failed,
    `3` incomplete (only lab failures), `2` usage or plan error (a run that never started).

3. **Run on every push.** Add your repo to `~/.local/share/jigworks/config.yaml` and start the daemon:

    ```yaml
    repos:
      - url: git@github.com:you/your-app.git
        poll_interval: 60s
    ```

    ```sh
    jigworks daemon                    # queue, scheduler, poller, health checks
    jigworks status                    # queue, stations, recent runs
    ```

    While a daemon runs, `jigworks run` submits to it and streams the output, so CI and people
    never fight over a board.

    Optional, in the same `config.yaml`:

    ```yaml
    api:
      listen: 127.0.0.1:8470             # HTTP API over TCP; every request needs a token
    repos:
      - url: git@github.com:you/your-app.git
        webhook_secret: env:JIGWORKS_HOOK_SECRET   # a verified push webhook polls the repo now
        forge:                           # commit statuses per gate + one PR comment
          token: env:JIGWORKS_GITHUB_TOKEN          # GitHub, GitLab or Forgejo/Gitea
        pull_requests: true              # also run PRs (the plan needs events.pr)
    trust:
      untrusted: wait                    # fork PRs before approval: wait (run nothing) | build
    notify:                              # failures on main, fixes, station quarantines
      - kind: slack                      # slack | matrix (hookshot) | zulip (slack_incoming) | ntfy
        url: env:JIGWORKS_SLACK_WEBHOOK
    report:
      url: https://bench.example.com/jigworks      # where you serve the report; for links
    ```

    `jigworks token create ci --scope submit --scope read` makes a token (scopes: `read`,
    `submit`, `lab`, `agent`, `admin`). Point your forge's push webhook at `/hooks` (GitHub, GitLab,
    Forgejo and Gitea). Plan events with `cron` (`events.nightly: {cron: "0 2 * * *"}`) run on
    the default branch at those times. The API's OpenAPI document is
    [schemas/openapi.json](https://github.com/jigworks-dev/jigworks/blob/main/schemas/openapi.json).

    With `forge` set, each run posts `jigworks/<project>` and `jigworks/<project>/<gate>`
    statuses (an `incomplete` run stays pending: a lab failure proves nothing) and, when the
    commit is on an open PR, one comment that's edited on every run: gates, failures by
    diagnosis, ROM/RAM changes. If the lab blocked a run, `jigworks override <run> --reason R`
    publishes it as success with your name, but only when every failure has a station diagnosis.

    With `pull_requests: true`, PRs run too. A PR from a branch of the repo, or by someone with
    write access, is trusted. A PR from anyone else's fork is not: nothing of it touches a board
    (with `untrusted: build`, its builds and emulated tests run first) until a maintainer reviews
    the commit and comments `/jigworks approve <sha>` on the PR, or runs
    `jigworks approve <sha>`. Approval is for that commit only. Read
    [security](https://jigworks-dev.github.io/jigworks/security/) before
    turning this on for a public repo.

With two boards of the same kind, a lab failure (unplugged board, flash failure, a console that
goes silent) is retried on the other one; add a canary image per station
([how](https://github.com/jigworks-dev/jigworks/blob/main/examples/zephyr-hil-demo/lab/canaries/README.md)) so Jigworks can tell a broken board
from broken code.

A complete example (unit tests on `native_sim`, a smoke test on QEMU and on boards, a
stability test, a timing test with limits, a ROM-growth gate) is in
[examples/zephyr-hil-demo](https://github.com/jigworks-dev/jigworks/tree/main/examples/zephyr-hil-demo).

<!-- --8<-- [end:quickstart] -->

## Writing a hardware test

<!-- --8<-- [start:writing-tests] -->

Hardware tests are pytest tests (`runner: pytest` in the plan). Jigworks leases the station,
gives the tests its nodes through fixtures, and turns each test into a phase of the record:

```python
import pytest


@pytest.fixture(scope="module")
def booted(dut, jigworks):
    dut.power.cycle()
    dut.flash(jigworks.artifact)
    dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")
    yield dut
    dut.power.off()


def test_pair(booted, measure):
    con = booted.console
    con.send(b"ble pair\n")
    con.expect("Connected", timeout="10s")
    # from the send to the reply's arrival, both stamped next to the board (seconds, SI)
    measure("pair_time", con.matched_at - con.sent_at, "s", max="2s")
```

```yaml
tests:
  - id: ble
    build: app
    runner: pytest
    entry: tests/hil/test_ble.py      # a file, a directory or a node id; args: ["-k", ...]
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk } }
    limits:
      pair_time: { max: 1500ms }      # the plan's limits replace the test's
```

The fixtures exist under `jigworks run` (plain `pytest` reports them as not found):

| Fixture | What |
| --- | --- |
| `dut`, `node(role)`, `station` | The device under test, another node of the topology, the station |
| `measure(name, value, unit="", *, min=, max=, marginal_min=, marginal_max=, equals=, matches=, dims=)` | A measurement of the current test, judged by its limits |
| `attach(name, data, mime=None)` | A file (path, bytes or text) on the current test |
| `monitor(name, sample, every="100ms", unit="", **limits)` | `with monitor(...):` samples `sample()` while the block runs |
| `subtest(name)` | `with subtest("wifi"):` a failure inside fails the test, which goes on |
| `params` | The plan's `params:`, the variant's over the test's |
| `jigworks` | The rest: `artifact`, `clock()`, `sleep()`, `meter`, `network`, `variant`, `target` |

A bare number is in SI base units (seconds, amperes); the unit is how it's shown and what the
limits are in. `measure("boot", 0.012, "ms")` and `measure("boot", "12ms", "ms")` are the same.

**Subtests** report parts of a test on their own: each is a case under the test's, and a failure
inside one fails it and the test, while the test goes on to the next:

```python
def test_radios(booted, subtest, measure):
    with subtest("wifi"):
        booted.console.send(b"wifi connect\n")
        booted.console.expect("connected", timeout="15s")
    with subtest("ble"):
        booted.console.send(b"ble adv\n")
        booted.console.expect("advertising", timeout="5s")
```

A **monitor** samples a value while a block runs; its limits apply to every sample, and the
whole series is attached as a CSV. The sampling function runs on its own thread, so it should
read something the test isn't using at that moment (a meter, a gpio, a sysfs file), not the
console:

```python
def test_soak(booted, monitor, jigworks):
    with monitor("vbus", read_vbus, every="500ms", unit="V", min=4.75, max=5.25):
        jigworks.sleep(60)
```

A **measurement with dimensions** takes a value per point; each point is judged by the limits,
and the report tables them:

```python
def test_rssi(booted, measure):
    for ch in (11, 18, 26):
        measure("rssi", read_rssi(booted, ch), "dBm", min=-90, dims={"channel": ch})
```

To time output against output, use when the matched text arrived, not when `expect()`
returned (a line may already be waiting in the buffer): `console.matched_at` is on the same
clock as `jigworks.clock()`, and so is `console.sent_at` (when the last `send()` went out).
Both are stamped on the bench host, so for a remote station the network between it and the
coordinator doesn't count.

Stations with a **meter** (an INA219; a Nordic PPK2 is supported but experimental) or **gpio**
lines wired to the board give tests current and timing on hardware. Both run next to the
board, on the agent for a remote station, so the network doesn't blur them:

```python
def test_idle(booted, jigworks, measure):
    series = jigworks.meter.sample(rate="10kHz", duration="5s")  # attached as meter-1.csv
    measure("idle_current", series.mean(), "uA", max="20uA")  # also p99(), max(), charge()


def test_response(booted, measure):
    t0 = booted.gpio.set("button", 1)  # lines named in the inventory
    t1 = booted.gpio.wait_edge("led", "rising", timeout="100ms")
    measure("button_to_led", t1 - t0, "ms", max="10ms")  # times on the bench host's clock
```

A **Linux node** has a shell, over SSH when the station has a network link to the board, else
over its console. `dut.boot_to_shell()` powers it on and boots it to a root shell (through
U-Boot on a board, straight to the kernel in QEMU), as the `ptest` runner does, and returns the
seconds it took; a boot that stops raises, naming the step (`bootloader_timeout`,
`kernel_panic`, `login_timeout`, ...):

```python
@pytest.fixture(scope="module")
def booted(dut, jigworks, measure):
    dut.flash(jigworks.artifact)  # the image on the board's storage
    measure("boot_to_shell", dut.boot_to_shell(), "s", max=120)
    yield dut
    dut.power.off()


def test_service(booted):
    rc, out = booted.shell.run("systemctl is-active app")
    assert rc == 0, out
    booted.shell.put("fixtures/config.json", "/etc/app/config.json")
    log = booted.shell.get("/var/log/app.log")
```

Driver errors become **diagnoses** (`flash_failed`, `device_gone`, `console_silent`, ...) that
mark the result `broken` instead of `failed`, retry it on a sibling station and send the
station for a canary. An `assert` is the code's fault (`failed`); an error in a fixture or the
test's own code is the test's (`broken`).

### The test kit, as a library

The same building blocks without pytest (`runner: jigworks`, `entry: path.py:name`): phases
with a kind, declared measurements, and OpenHTF's phase results. `examples/zephyr-hil-demo`'s
`smoke-kit` is one:

```python
from jigworks import Measurement, measures, phase, subtest, test, units


@phase(kind="setup")
def flash_and_boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect(r"\*\*\* Booting Zephyr", timeout="10s")


@phase(timeout="30s")
@measures(Measurement("pair_time").with_unit(units.SECOND).in_range(maximum="2s"))
def pair(t):
    con = t.dut.console
    con.send(b"ble pair\n")
    con.expect("Connected", timeout="10s")
    t.measure("pair_time", con.matched_at - con.sent_at)


@phase(kind="teardown")
def power_off(t):
    t.dut.power.off()


ble = test("ble", phases=[flash_and_boot, subtest("radio", [pair]), power_off])
```

A phase returns a `PhaseResult`: `CONTINUE` (or nothing), `FAIL_AND_CONTINUE` (it failed, the
next phase runs), `REPEAT` (up to its `repeat_limit`), `SKIP`, `STOP` (the test ends, and
fails), or `FAIL` (it failed and the rest of its scope is skipped, as after an exception or a
measurement out of limits). Teardown phases run whenever setup completed, even after failures
and timeouts. `t.params`, `@monitors(...)`, `checkpoint()` and `Measurement(...)
.with_dimensions(...)` with `t.measure(name, value, channel=11)` are there too.

<!-- --8<-- [end:writing-tests] -->

## Commands

<!-- --8<-- [start:commands] -->

**Core**

| Command | Does |
| --- | --- |
| `jigworks init [--board B]` | Scaffold a plan and a sample test; write the inventory from the boards on USB |
| `jigworks check [--event E]` | Validate the plan; print the job graph |
| `jigworks run [--event E] [--only KIND] [--test T] [--variant V] [--target X] [--station S]` | Run now (or through the daemon) |
| `jigworks submit --url URL [--test T] [--only KIND] ...` | From an existing CI job: start a run on a coordinator and wait for its gate ([CI submit](https://jigworks-dev.github.io/jigworks/ci-submit/)) |
| `jigworks daemon` | Queue, scheduler, poller, health checks, local API |
| `jigworks enqueue <repo> <ref> [--event E]` | Queue a run on the daemon |
| `jigworks githook [--install BARE_REPO]` | A `post-receive` hook that enqueues pushes |
| `jigworks status [run-id]` | Queue, stations, recent runs, or one run |
| `jigworks events [--url URL]` | The lab's changes as they happen, one JSON line each (the stream behind the [dashboard](https://jigworks-dev.github.io/jigworks/dashboard/)) |
| `jigworks agent -i lab/ --coordinator URL` | Serve this host's stations to a coordinator daemon ([remote stations](https://jigworks-dev.github.io/jigworks/remote-agent/)) |
| `jigworks agent adopt NAME --token TOKEN` / `disown NAME` | Give an agent's name to the token that may register it, or take it back (on the coordinator; decision 0016) |
| `jigworks logs <job-id> [-f]` | Console and runner logs of a job |
| `jigworks report [--out DIR]` | Generate the static HTML report |
| `jigworks history [TEST] [--since 7d] [--failures] [--runs FILE] [--url URL]` | Tests' results across runs per project: pass rates, retries, durations; a soak's failures ([history](https://jigworks-dev.github.io/jigworks/history/)) |
| `jigworks timeline [--since 24h] [--lab L] [--url URL]` | Stations' use over time: busy and held share, states and attempts |
| `jigworks lab list \| show \| check \| requalify \| drivers` | Inventory, state, self-checks, requalification; the drivers installed |
| `jigworks lab drain \| undrain <station>` | Take a station out of scheduling (after its current job), or return it |
| `jigworks lab lease <station\|labels> [--for 30m] [--hold] [--url URL]` | Lease a station: a Python shell with its handle, or `--hold` it for the commands below. With `--url`, a coordinator's station from your laptop (see the "Working from your laptop" guide) |
| `jigworks lab power\|reset\|console <station>` | Drive a leased station from any terminal (`power on\|off\|cycle`; `console`: Ctrl-] leaves) |
| `jigworks lab flash <station> <image>` · `lab forward <station> 2222:22` | Flash, or forward a local port to a device's port, on a station you hold a lease on |
| `jigworks repro <job-id> [--station S]` | Rebuild a job's commit, rerun it on the same station, compare outcome, toolchain and environment |
| `jigworks env show \| list \| diff A B \| adopt PATH \| forget PATH \| prune` | Environments: what a project's builds resolve to here, by key; what changed between two (keys or run ids); register a workspace so plans naming it can use it; delete built ones unused for 90 days |
| `jigworks netns install \| uninstall \| check` | The helper behind simulated IP networks for `native_sim` topologies (install with sudo) |
| `jigworks token create \| list \| revoke` | API tokens for the daemon's TCP listener |
| `jigworks override <run-id> --reason R` | Publish a run the lab blocked as success (station failures only) |
| `jigworks triage link \| unlink \| list` | Show a known issue next to failures matching a diagnosis code or test; the failures still count |
| `jigworks index rebuild` | Rebuild the index from `results/` (and the audit log) |
| `jigworks health [--ready] [--url URL]` | Exit 0 if the daemon is healthy (ready); for probes and containers |
| `jigworks mcp [--url URL]` | Serve MCP over stdio: run, status, records, attachments, repro and leases as tools ([MCP](https://jigworks-dev.github.io/jigworks/mcp/)) |

**Optional service** (each does nothing until configured; [deploying](https://jigworks-dev.github.io/jigworks/deploying/), [security](https://jigworks-dev.github.io/jigworks/security/))

| Command | Does |
| --- | --- |
| `jigworks worker --coordinator URL [--sandbox podman]` | Run test code, simulations and builds for a coordinator, untrusted ones in a rootless container |
| `jigworks approve <sha>` | Let a fork PR's commit run on hardware (after you've reviewed it) |
| `jigworks login \| logout \| whoami [--url URL]` | Log in to a coordinator through its OIDC provider; who it thinks you are |
| `jigworks session list \| revoke` | People's sessions on a coordinator (admins) |
| `jigworks secret set \| list \| rm` | Secrets for trusted runs, bound to events and trust levels ([secrets](https://jigworks-dev.github.io/jigworks/secrets/)) |
| `jigworks audit [--since 7d] [--kind K] ...` | The audit log: who did what |
| `jigworks store status \| pull` | The production store: status, and runs restored from the S3 mirror |
| `jigworks backup [-o FILE\|-] [--no-secrets]` | A tar.gz of what the home must keep, taken while the daemon runs ([deploying](https://jigworks-dev.github.io/jigworks/deploying/#backups)) |
| `jigworks restore FILE [--force]` | A backup into an empty home and index: checked, rebuilt, verified |

Commands that report results take `--json` (versioned envelopes, `{"schema": "jigworks.cli.<cmd>/1", ...}`)
and commands that touch results take `--home` (default `$JIGWORKS_HOME` or `~/.local/share/jigworks`).

<!-- --8<-- [end:commands] -->

## Docs

The documentation site is **[jigworks-dev.github.io/jigworks](https://jigworks-dev.github.io/jigworks/)**
(built from `docs/` and this README with MkDocs; `uv run --group docs mkdocs serve` previews it).

* [Plan format](https://jigworks-dev.github.io/jigworks/plan-format/) · [Inventory format](https://jigworks-dev.github.io/jigworks/inventory-format/) · [Record format](https://jigworks-dev.github.io/jigworks/record-format/)
* [Bench guide](https://jigworks-dev.github.io/jigworks/bench-guide/) · [Remote stations](https://jigworks-dev.github.io/jigworks/remote-agent/) · [macOS](https://jigworks-dev.github.io/jigworks/macos/) · [Security and trust](https://jigworks-dev.github.io/jigworks/security/) · [Adopting Jigworks](https://jigworks-dev.github.io/jigworks/adopting/)
* [Operating Jigworks](https://jigworks-dev.github.io/jigworks/operating/) · [HTTP API reference](https://jigworks-dev.github.io/jigworks/api/) · [MCP server](https://jigworks-dev.github.io/jigworks/mcp/)
* [Concept mapping to Jumpstarter, Labgrid, OpenHTF and Allure](https://jigworks-dev.github.io/jigworks/concept-mapping/)
* JSON Schemas for every format: [schemas/](https://github.com/jigworks-dev/jigworks/tree/main/schemas)
* Decisions: [docs/decisions/](https://github.com/jigworks-dev/jigworks/tree/main/docs/decisions)

## Developing Jigworks

<!-- --8<-- [start:developing] -->

```sh
uv sync --group dev
uv run pytest                 # unit + integration tests on fake boards and a fake QEMU
uv run pytest -m e2e_qemu     # real west + QEMU (needs ZEPHYR_BASE and the SDK)
uv run ruff check . && uv run pyright
python -m jigworks.plan.schema   # regenerate schemas/ after changing a model
```

Jigworks tests itself with fake drivers (`driver: fake` in an inventory) whose state lives in
files, so faults (unplugged board, flash failures, silent console) can be injected from tests.

The web UI, report, docs site and logo follow the design language in
[DESIGN.md](https://github.com/jigworks-dev/jigworks/blob/main/DESIGN.md) (tokens in
`design/tokens.css`, everything rendered in `design/specimen.html`). Check it with
`npx @google/design.md lint DESIGN.md`.

Apache-2.0.

<!-- --8<-- [end:developing] -->

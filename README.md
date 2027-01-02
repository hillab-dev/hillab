<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/hillab-dev/hillab/main/design/logo/hillab-wordmark-on-dark.svg">
    <img alt="HIL Lab" src="https://raw.githubusercontent.com/hillab-dev/hillab/main/design/logo/hillab-wordmark.svg" width="280">
  </picture>
</p>

<p align="center"><strong>Continuous verification infrastructure for embedded systems.</strong></p>

<p align="center">
  <a href="https://hillab.run/">Website</a> ·
  <a href="https://hillab.run/docs/">Documentation</a> ·
  <a href="https://hillab.run/docs/quickstart/">Quickstart</a> ·
  <a href="https://hillab.run/docs/changelog/">Changelog</a> ·
  <a href="https://github.com/hillab-dev/hillab/blob/main/CONTRIBUTING.md">Contributing</a>
</p>

<!-- --8<-- [start:intro] -->

HIL Lab builds your firmware, flashes it onto real boards, emulators and simulators, and runs
your tests on every change. It keeps a record of each run, including console logs,
measurements, and ROM and RAM sizes, and tells you whether a failure came from **your code**
or from **the lab**. Run it from the CI you already have, from your laptop, or on its own with
one small coordinator and no other services.

## What you get

### One model, MCU to Linux

A Zephyr app, an ESP-IDF project and a Yocto image use the same plan, the same test API, the
same records and the same report. One pytest test can run on a board, under QEMU and on a
simulator, and a test can drive several boards or simulated nodes at once.

### Real hardware, real interfaces

HIL Lab switches USB power, opens serial consoles, and flashes through west, pyOCD, probe-rs,
esptool and i.MX recovery. Tests can read GPIO lines and current meters, timed on the host the
board is plugged into rather than across the network. Bench hosts connect out to the
coordinator, so a lab behind NAT or a firewall needs no inbound access. Drivers for other
equipment can come from any installed Python package.

### Your code or the lab

A failure caused by the lab, such as a failed flash, a board that dropped off USB or a console
that went silent, is marked `broken` and retried on a sibling board. It never turns a run red
on its own. A misbehaving board is checked by flashing its known-good image (its canary), and
quarantined if it keeps failing. When a run is red, it's your code.

### Measurements and history

Tests record values with units and limits: boot time, pairing time, idle current. Builds record
ROM and RAM per target, and gates catch regressions against the base branch. History shows
each test over time, and flags the flaky ones.

### No AI required, ready for it

Results are deterministic: fixed rules decide them, and by default HIL Lab calls no AI model.
It's also built to work well with AI tools. An assistant can run the CLI, which has JSON output,
and read the docs as Markdown, or use the MCP server to start runs, read why a test failed and
try firmware on a board, within the access you give it.
[What decides a result](https://hillab.run/docs/concepts/#what-decides-a-result).

## Status

HIL Lab is pre-1.0, and anything may change before 1.0. It supports Zephyr, ESP-IDF and Yocto
(through kas).

[Platform support](https://hillab.run/docs/platform-support/) lists the boards, drivers, tool
versions and host systems tested in this release, and what isn't supported.

The optional service layer (logins and roles, secrets, an audit log, fair share between
projects, S3 storage, sandboxed workers) ships in the package, but you don't need any of it to
get started.

<!-- --8<-- [end:intro] -->

## A quick look

Install with [uv](https://docs.astral.sh/uv/):

```sh
uv tool install "hillab[hardware]"
```

or with pipx:

```sh
pipx install "hillab[hardware]"
```

To try it without installing anything, run `uvx hillab --help` (or `pipx run hillab --help`).
Then, in your project, use `hil`, an alias for `hillab`:

```sh
cd your-project
hil init --board nrf52840dk/nrf52840      # a Zephyr app; for ESP-IDF: hil init --chip esp32c3
hil lab check                             # power-cycles each board and flashes a known image
hil run                                   # builds, flashes and runs the tests
```

A hardware test is a pytest test. Here `booted` is a fixture in the project's `conftest.py` that
flashes the board and waits for its banner:

```python
def test_pair(booted, measure):
    con = booted.console
    con.send(b"ble pair\n")
    con.expect("Connected", timeout="10s")
    measure("pair_time", con.matched_at - con.sent_at, "s", max="2s")
```

`init` writes a plan, a first test and your bench's inventory. Yocto projects start from
[the example](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu) instead. The [guides](https://hillab.run/docs/guides/)
cover a first run in an emulator with no board, a board on your desk, your CI and a shared lab.
Start with the [quickstart](https://hillab.run/docs/quickstart/) or pick the one that matches your setup.

## Documentation

The documentation is at **[hillab.run/docs](https://hillab.run/docs/)**:

- [Installing HIL Lab](https://hillab.run/docs/install/): uv or pip, extras, pinning a version per project
- [How HIL Lab works](https://hillab.run/docs/concepts/): plans, stations, and telling your code from the lab
- Platforms: [Zephyr](https://hillab.run/docs/zephyr/), [ESP-IDF](https://hillab.run/docs/esp-idf/),
  [Yocto and embedded Linux](https://hillab.run/docs/linux-boards/)
- [Writing a hardware test](https://hillab.run/docs/writing-tests/)
- [Running from your CI](https://hillab.run/docs/ci-submit/) with `hil submit`
- [Building a bench](https://hillab.run/docs/bench-guide/) and [running a lab](https://hillab.run/docs/operating/)
- Reference: [commands](https://hillab.run/docs/commands/), [plan format](https://hillab.run/docs/plan-format/),
  [inventory format](https://hillab.run/docs/inventory-format/), [HTTP API](https://hillab.run/docs/api/)
- [Extending HIL Lab](https://hillab.run/docs/extending/) with your own drivers, runners,
  simulators, build systems and plug-ins

Complete example projects: [Zephyr](https://github.com/hillab-dev/hillab/tree/main/examples/zephyr-hil-demo), [ESP-IDF](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo)
and [Yocto](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu).

## Contributing

Bug reports, questions and pull requests are welcome. [CONTRIBUTING.md](https://github.com/hillab-dev/hillab/blob/main/CONTRIBUTING.md) explains
how to set up a development environment and run the tests.

HIL Lab, formerly Jigworks, took its current name in 0.17.0. [What changed](https://hillab.run/docs/name/).

## License

[Apache-2.0](https://github.com/hillab-dev/hillab/blob/main/LICENSE)

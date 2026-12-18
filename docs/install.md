# Install HIL Lab

HIL Lab is one Python package, `hillab`, that needs Python 3.11 or newer. We recommend installing
it with [uv](https://docs.astral.sh/uv/), which also fetches a suitable Python for you. pip and
pipx work just as well. Every command in these docs comes in both forms: pick a tab once and
every page follows.

## Try it without installing

=== "uv"

    ```sh
    uvx hillab --help
    ```

=== "pip"

    ```sh
    pipx run hillab --help
    ```

This is also the simplest way to run one-off commands, such as `hillab submit` in a CI job.
Don't run the daemon, an agent or a worker this way: they need a stable install.

## Install on a workstation or bench host

=== "uv"

    ```sh
    uv tool install "hillab[hardware]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[hardware]"
    ```

Both put `hillab` (and its short alias `hil`) in `~/.local/bin`, each in an environment of its
own. Run `hillab --version` to check that it's on your `PATH`.

### Extras

The base package has everything a coordinator needs. Extras add what particular hardware or
features need:

| Extra | Adds | You need it for |
| --- | --- | --- |
| `hardware` | esptool, pyOCD, the PPK2 library, and on Linux gpiod and smbus2 | A bench host: flashing ESP32 and CMSIS-DAP boards, GPIO and current meters |
| `esptool` | esptool only | A host that only flashes ESP32 boards |
| `pyocd` | pyOCD only | A host that only flashes through CMSIS-DAP probes |
| `mcp` | The MCP server's library | [`hillab mcp`](mcp.md) |
| `postgres` | The PostgreSQL driver | An index in [PostgreSQL](operating.md#postgresql) |

To add an extra later, install again with the full list. uv replaces the environment; pipx needs
`--force`:

=== "uv"

    ```sh
    uv tool install "hillab[hardware,mcp]"
    ```

=== "pip"

    ```sh
    pipx install --force "hillab[hardware,mcp]"
    ```

### Packages your tests and drivers use

pytest tests run inside HIL Lab's own Python, and HIL Lab finds drivers and runners in the
packages installed next to it. So anything your tests import, and any driver package such as
[the Shelly example](https://github.com/hillab-dev/hillab/tree/main/examples/driver-shelly),
goes into HIL Lab's environment:

=== "uv"

    ```sh
    uv tool install "hillab[hardware]" --with numpy --with ./my-bench-drivers
    ```

=== "pip"

    ```sh
    pipx install "hillab[hardware]"
    pipx inject hillab numpy ./my-bench-drivers
    ```

uv remembers the `--with` packages, so a later upgrade keeps them.

## Pin HIL Lab in your project

To give everyone on a project, and its CI, the same HIL Lab version and the same test
dependencies, declare them in the repo itself. With uv, a small `pyproject.toml` and its
`uv.lock` do this; with pip, a requirements file.

=== "uv"

    ```sh
    uv init --bare                       # a minimal pyproject.toml, if the repo has none
    uv add --dev "hillab[hardware]" numpy
    uv run hillab run
    ```

    `uv add` records the dependencies in `pyproject.toml` and the exact versions in `uv.lock`.
    Commit both. `uv run` keeps a `.venv` in the repo in step with them, so `uv run hillab ...`
    always runs the pinned version with your test dependencies, on any machine.

=== "pip"

    ```sh
    python3 -m venv .venv
    echo 'hillab[hardware]==0.17.0' > requirements-hil.txt
    echo 'numpy' >> requirements-hil.txt
    .venv/bin/pip install -r requirements-hil.txt
    .venv/bin/hillab run
    ```

    Commit `requirements-hil.txt`, and add `.venv/` to `.gitignore`.

## Zephyr: finding west

HIL Lab runs `west` to build and flash Zephyr apps, and looks for it on your `PATH` first, then
next to its own Python. When HIL Lab has its own environment, as above, `west` has to be on the
`PATH`: activate your Zephyr virtual environment before running `hillab`, or add that
environment's `bin` directory to the `PATH` of the [daemon's service](bench-guide.md#run-the-daemon-as-a-service).
`hillab check` tells you if it can't find west.

Alternatively, install HIL Lab into your Zephyr virtual environment itself:

=== "uv"

    ```sh
    source ~/zephyrproject/.venv/bin/activate
    uv pip install "hillab[hardware]"
    ```

=== "pip"

    ```sh
    source ~/zephyrproject/.venv/bin/activate
    pip install "hillab[hardware]"
    ```

A plan that pins its Zephyr version (`zephyr: v4.5.0`) doesn't depend on your workspace at all:
HIL Lab builds an environment for it, with its own west. See [Zephyr](zephyr.md).

## Upgrade

=== "uv"

    ```sh
    uv tool upgrade hillab
    ```

=== "pip"

    ```sh
    pipx upgrade hillab
    ```

A coordinator and its agents must run the same version, so upgrade them together. See
[upgrading](operating.md#upgrading).

## Run it as a service

A daemon, agent or worker that runs under systemd needs a fixed path to `hillab`.

- **As your own user**, which is enough for a bench at your desk: both installs above put it at
  `~/.local/bin/hillab`. The [bench guide](bench-guide.md#run-the-daemon-as-a-service) has a
  systemd user unit.
- **As a system service**, for a shared coordinator: install into `/opt/hillab`, which the
  service's own user can read. See [deploying a coordinator](deploying.md#a-system-service).

There's also a container image, `ghcr.io/hillab-dev/hillab`; see
[the image](deploying.md#the-image).

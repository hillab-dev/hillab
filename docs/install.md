---
description: Install HIL Lab with uv, pip or pipx on a workstation or bench host, add the extras your hardware needs, and upgrade it.
---

# Install HIL Lab

HIL Lab is one Python package, `hillab`, that needs Python 3.11 or newer. We recommend installing
it with [uv](https://docs.astral.sh/uv/), which also fetches a suitable Python for you. pip and
pipx work too. Where a page shows both forms, pick a tab once and every page follows.

## Try it without installing

=== "uv"

    ```sh
    uvx hillab --help
    ```

=== "pip"

    ```sh
    pipx run hillab --help
    ```

This is also the simplest way to run one-off commands, such as `uvx hillab submit` in a CI job.
Don't run the daemon, an agent or a worker this way: they need a stable install.

With `uvx` and `pipx run`, use `hillab`: `uvx hillab submit`. To run `hil`, an alias for `hillab`,
name the package: `uvx --from hillab hil submit` or `pipx run --spec hillab hil submit`.

## Install on a workstation or bench host

=== "uv"

    ```sh
    uv tool install "hillab[hardware]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[hardware]"
    ```

Both put `hillab` and `hil` in `~/.local/bin`, each in an environment of its own. The docs use `hil`. Run `hil --version` to check that it's on your `PATH`.

On Windows, install with Python 3.12 as [HIL Lab on Windows](windows.md#install) shows. A
Windows PC can run `hil run`, be a bench host and run the client commands, but not the coordinator or
a worker.

### Extras

The base package has everything a coordinator needs. Extras add what particular hardware or
features need:

| Extra | Adds | You need it for |
| --- | --- | --- |
| `hardware` | esptool, pyOCD, the PPK2 library, and on Linux gpiod and smbus2 | A bench host: flashing ESP32 and CMSIS-DAP boards, GPIO and current meters |
| `esptool` | esptool only | A host that only flashes ESP32 boards |
| `pyocd` | pyOCD only | A host that only flashes through CMSIS-DAP probes |
| `mcp` | The MCP server's library | [`hil mcp`](ai-tools.md#mcp-server) |
| `postgres` | The PostgreSQL driver | An index in [PostgreSQL](storage.md#postgresql) |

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

### Packages your tests and extensions use

pytest tests run inside HIL Lab's own Python, and HIL Lab finds drivers, runners, providers,
build systems and plug-ins in the packages installed next to it. So anything your tests import,
and any [extension](extending.md) package such as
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

With uv, give the whole list every time: the extras and every `--with` package. Running
`uv tool install hillab --with ./another-package` replaces the environment, so it drops the
extras and the packages you added before. uv remembers the list, so `uv tool upgrade hillab`
keeps it. `pipx inject` adds to the environment, so you can inject one package at a time.

A daemon installed as a system service runs from its own virtualenv in `/opt/hillab`
([deploying a coordinator](deploying.md#a-system-service)). Install packages into that one
with its own pip, which adds them to what's there:

=== "uv"

    ```sh
    sudo "$(command -v uv)" pip install --python /opt/hillab/bin/python ./my-lab-plugins
    ```

=== "pip"

    ```sh
    sudo /opt/hillab/bin/pip install ./my-lab-plugins
    ```

[Extending HIL Lab](extending.md#where-to-install-it) says which machines need each kind of
extension. Restart a daemon, agent or worker after installing, since each loads its extensions
once and keeps them.

## Pin HIL Lab in your project

To give everyone on a project, and its CI, the same HIL Lab version and the same test
dependencies, declare them in the repo itself. With uv, a small `pyproject.toml` and its
`uv.lock` do this; with pip, a requirements file.

=== "uv"

    ```sh
    uv init --bare                       # a minimal pyproject.toml, if the repo has none
    uv add --dev "hillab[hardware]" numpy
    uv run hil run
    ```

    `uv add` records the dependencies in `pyproject.toml` and the exact versions in `uv.lock`.
    Commit both. `uv run` keeps a `.venv` in the repo in step with them, so `uv run hil ...`
    always runs the pinned version with your test dependencies, on any machine. An extension
    package in the repo goes in the same way: `uv add --dev ./tools/my-runner`.

=== "pip"

    ```sh
    python3 -m venv .venv
    echo 'hillab[hardware]==0.26.0' > requirements-hil.txt
    echo 'numpy' >> requirements-hil.txt
    .venv/bin/pip install -r requirements-hil.txt
    .venv/bin/hillab run
    ```

    Commit `requirements-hil.txt`, and add `.venv/` to `.gitignore`.

## Zephyr: finding west

HIL Lab runs `west` to build and flash Zephyr apps, and looks for it on your `PATH` first, then
next to its own Python. When HIL Lab has its own environment, as above, `west` has to be on the
`PATH`: activate your Zephyr virtual environment before running `hil`, or add that
environment's `bin` directory to the `PATH` of the
[daemon's service](bench-guide.md#run-the-daemon-as-a-service). `hil check` tells you if it
can't find west.

Or install HIL Lab into your Zephyr virtual environment itself:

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
HIL Lab builds an environment for it, with its own west. To build that environment, HIL Lab still needs
a `west` it can find, but not Zephyr's Python modules: `pip install west` is enough. See
[Zephyr](zephyr.md).

## Upgrade

=== "uv"

    ```sh
    uv tool upgrade hillab
    ```

=== "pip"

    ```sh
    pipx upgrade hillab
    ```

Run the same version on a coordinator and its agents, and upgrade them together. See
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

## Next

[Try it, no hardware](quickstart.md) runs your first test in an emulator with no board. The
[guides](guides.md) cover what comes after it.

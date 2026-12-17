# Jigworks is now HIL Lab

From 0.17.0 the project is **HIL Lab**, `hillab` for short. Only the name changes: the plan,
inventory and record formats, the drivers and the API work as they did under the old name.

## Why

The project grew from a CI service into a hardware-in-the-loop lab ([decision
0019](decisions/0019-hardware-loop-identity.md)): it flashes real boards, runs tests on them and
tells a failure of your code from a failure of the lab. The new name says that.

## What changed

| Was | Now |
| --- | --- |
| `pip install jigworks` | `pip install hillab` |
| the `jigworks` command | `hillab`, or `hil` for short |
| `jigworks.yaml` | `hillab.yaml` |
| `JIGWORKS_*` environment variables | `HILLAB_*` |
| `~/.local/share/jigworks`, `/etc/jigworks`, `/var/lib/jigworks`, `/opt/jigworks` | the same under `hillab` |
| `import jigworks`, plug-in groups `jigworks.drivers`, `.runners`, `.plugins` | `import hillab`, `hillab.drivers`, `.runners`, `.plugins` |
| `runner: jigworks` (the test kit) | `runner: hillab` |
| `X-Jigworks-*` headers, `jwt_` and `jwsess_` tokens | `X-Hillab-*`, `hlt_` and `hlsess_` |
| github.com/jigworks-dev, the docs at jigworks-dev.github.io | github.com/hillab-dev, the docs at [hillab.run](https://hillab.run) |
| `ghcr.io/jigworks-dev/jigworks` | `ghcr.io/hillab-dev/hillab` |

The old names aren't read any more. To move an install: install `hillab`, rename your
`jigworks.yaml` files and environment variables, move the home and config directories, and make
new tokens (`hillab token create`); old tokens stop working. The `jigworks` package on PyPI gets
no further releases.

---
description: What changed when Jigworks became HIL Lab, and how to move an existing project or lab to the new names.
---

# Jigworks is now HIL Lab

As of 0.17.0, the project formerly called Jigworks is **HIL Lab**, or `hillab` for short. Only
the names changed. The plan, inventory and record formats, the drivers and the API work as they
did before.

The project started as a CI service and grew into a hardware-in-the-loop lab: it flashes real
boards, runs tests on them, and tells a failure in your code apart from a failure in the lab. The
new name describes that.

## What changed

| Was | Now |
| --- | --- |
| `pip install jigworks` | `pip install hillab` |
| the `jigworks` command | `hil`, an alias for `hillab` |
| `jigworks.yaml` | `hillab.yaml` |
| `JIGWORKS_*` environment variables | `HILLAB_*` |
| `~/.local/share/jigworks`, `/etc/jigworks`, `/var/lib/jigworks`, `/opt/jigworks` | the same under `hillab` |
| `import jigworks`, plug-in groups `jigworks.drivers`, `.runners`, `.plugins` | `import hillab`, `hillab.drivers`, `.runners`, `.plugins` |
| `runner: jigworks` (the test kit) | `runner: hillab` |
| `X-Jigworks-*` headers, `jwt_` and `jwsess_` tokens | `X-Hillab-*`, `hlt_` and `hlsess_` |
| github.com/jigworks-dev, the docs at jigworks-dev.github.io | github.com/hillab-dev, the docs at [hillab.run](https://hillab.run) |
| `ghcr.io/jigworks-dev/jigworks` | `ghcr.io/hillab-dev/hillab` |

HIL Lab doesn't read the old names. The `jigworks` package on PyPI will get no more releases.

## Moving an install

1. Install `hillab`.
2. Rename your `jigworks.yaml` files and your `JIGWORKS_*` environment variables.
3. Move the home and config directories to their `hillab` paths.
4. Create new tokens with `hil token create`. Old tokens stop working.

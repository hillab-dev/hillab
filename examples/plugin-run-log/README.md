# hillab-runlog: an outside plug-in package

A HIL Lab plug-in that adds a line to a file for every finished run. It is packaged on its own,
as a team's own plug-in would be. HIL Lab doesn't import it. It registers one plug-in, `runlog`,
in the `hillab.plugins` entry-point group, with one hook, `after_run`.

## Install

On the coordinator. Restart its daemon afterwards.

With uv, add it to HIL Lab's tool environment. `uv tool install` replaces that environment, so
give it the extras and every `--with` package you already had (see
[packages your tests and extensions use](https://hillab.run/docs/install/#packages-your-tests-and-extensions-use)):

```sh
uv tool install "hillab[hardware]" --with /path/to/examples/plugin-run-log   # plus your other --with packages
```

With pipx:

```sh
pipx inject hillab /path/to/examples/plugin-run-log
```

`hillab extensions` then lists it.

## Configure

In the coordinator's `config.yaml`:

```yaml
plugins:
  runlog:
    path: /var/log/hillab/runs.log
```

| Key | Meaning |
| --- | --- |
| `path` | Required. The file, as an absolute path. Its directory is made if it isn't there, so the user HIL Lab runs as must be able to write there |
| `format` | `text` (the default) or `json`, an object per line |

A text line has the time the run finished, its id, project, commit (`-` when there is none) and
outcome:

```text
2026-01-02T03:04:05Z r_1 demo abc failed
```

If the file can't be written, HIL Lab reports the error and the run keeps its outcome. The file
isn't rotated: use a tool such as logrotate.

## Tests

From the HIL Lab repository's root:

```sh
uv pip install -e examples/plugin-run-log
uv run --no-sync pytest examples/plugin-run-log/tests
```

They call the hook on its own, and through a run with the plug-in on.

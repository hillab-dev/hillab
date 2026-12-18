# 0035 · Report exporters, container engines, shell transports

Status: proposed (Dec 18 2026), for the maintainer's review. Items 9 and 10 of the
[extensibility audit](../audits/2026-12-18-extensibility.md): three small seams that were closed
in core.

## 1. What the code looked like

At `6065fbe`:

* **Report output.** `report/generate.py` builds one HTML site over every run in a home. There
  was no other output, and some CI systems show test results only from JUnit XML.
* **Container engines.** `ENGINES = ("docker", "podman")`, and `if self.name == "podman"` in
  `ContainerEngine.rootless` and `_registry_config`, and `if n == "podman"` in
  `placement._engine_arch`. Another engine meant finding those three places.
* **Shell transports.** `NodeShell._shell` chose SSH (the flash driver has `ssh_host`) or the
  console, and `get` checked `isinstance(shell, ConsoleShell)` because the two `get`s differ. A
  board reached some other way (adb, telnet) had no shell.

## 2. Report exporters

An exporter is a class with `name` and `write(run, tree, out_dir) -> list[Path]`, registered
under the entry point group `hillab.reporters` (`report/exporters.py`). It is loaded the way
runners are: an invalid or duplicate name, a failing import or a missing `write` is a warning
and the exporter is skipped. `write` reads only the run record and the results tree, so it works
on any copy of a home.

**The HTML report stays out of the seam.** It is a site over every run (index, tests, stations,
timeline, trends) that reads the index, the scheduler's state and the triage links; an exporter
is one run's file. Forcing the site through `write(run, ...)` would make it worse. `html` is a
reserved name, and `hillab report` keeps building the site by default.

**CLI.** `hillab report --format NAME [--run RUN] [--out DIR]`, on the existing command rather
than a sibling, since it is the same verb with a different output. `--run` defaults to the
newest run (run ids are ULIDs). The default directory is `<home>/report/<format>`. An unknown
format exits 2 and lists the known ones.

**JUnit (`report/junit.py`), the first exporter.** One `<testsuite>` per test job, one
`<testcase>` per leaf of the last attempt's `cases`:

| HIL Lab | JUnit |
| --- | --- |
| `passed` | bare `<testcase>` |
| `failed` | `<failure type="failed">`, the case's message |
| `failed`, muted by `known_issues:` | still `<failure>`; the message starts `known issue <id>:` |
| `broken` | `<error type="<diagnosis code>">`, body: every diagnosis of the attempt |
| `skipped` | `<skipped>`, the reason |
| `queued`, `running` (an incomplete run) | `<skipped message="not finished: still ...">` |

`suspect`, `quarantined` and `drained` are station states, not results: they never reach a
record. A job a bad station spoiled is `broken`, so an `<error>`. A muted failure stays a
failure because the JUnit file reports what happened; the gate already decides what counts, and
hiding a failure as `<skipped>` would break "honest about state". A failure outside every case
(a fixture, the boot) gets a testcase named after the test, so the counts always agree with the
job's status. Builds are left out; their tests carry the reason. Suite properties carry the run
and job ids, station, commit, attempts, flaky, retried pass and muted.

The shape follows Jenkins' `junit-10.xsd`, which GitLab also reads: `properties` first, only the
schema's attributes, `timestamp` without zone or fraction (UTC). The tests check the structure
against that shape; there is no network or schema download in them. Control characters that
XML 1.0 can't carry are dropped from messages.

Not done: `hillab submit` doesn't fetch results back to the CI job, so with a coordinator the
export runs where the results are. A `--junit FILE` on `submit` would need an API route for a
run's records.

## 3. Container engines

`EngineKind` (a Protocol) holds what differs between engines with Docker's command line:
`rootless_format` and `is_rootless`, `arch_format`, and `registry_config_argv` (Docker's
`buildx imagetools inspect`; Podman has none). `Docker` and `Podman` implement it, `KINDS` maps
names to them, and `ENGINES = tuple(KINDS)` keeps the order one is looked for on `PATH`.
`ContainerEngine.kind` is a property over `KINDS[name]`; `placement._engine_arch` asks the
kind too. No entry point: an engine is rare, and its name must also be added to the plan's
`runtime.engine` Literal, so it is a core change either way. Behaviour is unchanged; the
sandbox's own checks (`service/workers/sandbox.py`) were left alone.

## 4. Shell transports

`ShellTransport` (`station/shell.py`, a runtime-checkable Protocol): `via`, `run(command,
timeout_s) -> Result`, `put(local, remote, timeout_s)`, `get(remote, timeout_s) -> bytes`.
`SshTransport` wraps `SshShell` (its `get` goes through a temporary file, as `NodeShell.get` did)
and `ConsoleTransport` wraps `ConsoleShell`. `NodeShell` picks, on first use:

1. the flash driver's `shell_transport()`, then the console driver's (read through
   `node.console`, which opens it). `None` falls through. Anything without `via`, `run`, `put`
   and `get` is `bad_config`;
2. SSH, if the flash driver has `ssh_host` (unchanged);
3. the console, if the node has one (unchanged).

`dut.shell.via` is the transport's `via`. Errors still go through `ShellError` and become
`DriverError`s with the same codes, so a driver's transport is diagnosed like SSH's. The remote
path is unchanged: the agent's `NodeShell` does the choosing, the coordinator's proxy forwards.

## 5. To check on the bench

* The FRDM-IMX93 (`recovery` flash, SSH over USB): `dut.shell` should still report `via: ssh`,
  and `put`/`get` still go through scp. No built-in driver has `shell_transport`, so nothing
  should change, but it is the only real board on the SSH path.
* A rootless Podman worker and Docker Desktop: rootless detection and the image architecture
  now read their format strings from the kind; they are the same strings.

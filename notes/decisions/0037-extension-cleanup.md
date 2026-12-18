# 0037 · Extension cleanup: notify events, engines in plans, JUnit from submit, first-wins hooks

Status: proposed (Dec 18 2026), for the maintainer's review. Four small gaps found while the
earlier extensibility work (0029 to 0035) was built, and listed after the
[extensibility audit](../audits/2026-12-18-extensibility.md). Each is closed in core.

## 1. Notify events

`NotifyEvent` was `main_failed`, `main_fixed`, `quarantined`. A lab that wanted a message for
every run, or for a station going suspect, had no way to ask.

**Design.** The `events` list stays the one knob; no outcome filter. New events:

* `run_passed`, `run_failed`, `run_incomplete`, `run_error`: a finished run on the room's
  `branches`, by outcome. `run_failed` is the code and `run_incomplete` the lab (jobs
  `broken`); they are separate events, so a room can follow one without the other. Run
  outcomes are `passed`, `failed`, `incomplete`, `error` (and `awaiting_approval`, which the
  PR comment covers), so the event names follow them and not the job statuses. There is no
  `run_broken`: a run is never `broken`, its jobs are.
* `suspect`, `drained`: beside `quarantined`, a station becoming that state.

**One message per run per room.** `chat_events(run, previous, branches)` lists the events a
run is, most specific first (`main_failed` before `run_failed`, `main_fixed` before
`run_passed`); a room gets the first it listens for. A room listing both `main_failed` and
`run_failed` gets one message for a failure on `main`.

**Defaults unchanged**: `main_failed`, `main_fixed`, `quarantined`. Overridden and partial runs
still send nothing. `health.notify_command` still runs for quarantines only (widening it
would surprise an existing script that ignores `HILLAB_EVENT`).

**Stations.** `HealthKeeper(on_quarantine=...)` became `on_station(sid, state, detail)`, called
for `quarantined`, `suspect` and `drained` (`health.ANNOUNCED`). A publisher gets
`station(station, state, detail)`. Plug-in publishers written before it have only
`quarantined(station, detail)`: `FanOutPublisher.station` calls `station` where it exists, and
`quarantined` for a quarantine where it doesn't. `station` is optional in the `Publisher`
Protocol's docstring, not a Protocol member, so existing publishers still type-check.

**Notifiers.** A `hillab.notifiers` class needs nothing: `send(..., event)` already gets the
event as a string. ntfy has a tag and priority for each new event.

## 2. Container engine in plans

`ContainerRuntime.engine` was `Literal["docker", "podman"]` while `station/container.py` had
one class per engine in `KINDS` (0035). Adding an engine meant a class and a plan-model edit.

Now `engine: str | None`, with a validator that checks it against `container.KINDS` and lists
the known names. The import is inside the validator: `container` imports `plan.models`, so a
module-level import would be a cycle; by validation time both are loaded. `lint-imports` has
no rule between `plan` and `station`. `hillab check` reports the error because it's a load
error. The JSON Schema loses its enum and gets `examples: [docker, podman]` for editors.

The worker sandbox's `OciBackend.ENGINES = ("podman", "docker")` was a second list of names;
it is now `container.ENGINES`. Its `cli.endswith("podman")` check (`--userns keep-id`, to run
as the worker's uid in a rootless engine) branches on something the engine classes don't
know, so it stays. Moving it would mean a new `EngineKind` member (a keep-id argv or None);
worth doing when a third engine arrives, not before.

## 3. JUnit from `hillab submit`

`hillab report --format junit` ran only where the results are kept, so a CI job using
`hillab submit` couldn't show results in its test view.

* `GET /runs/{run_id}/export/{fmt}`: runs an installed exporter (`report.exporters.get`) on
  a finished run into a temporary directory and returns the file as an attachment
  (`Content-Disposition` names it, type from its suffix). Scope `read`, and the whole run must
  be visible, as for `/runs/{run_id}/events`: a lab admin who sees only some of a run's jobs
  gets 404, since an export is the whole run. 404 for an unknown format or `html`, 409 while
  queued or running, 501 if the exporter wrote more than one file.
* `hillab submit --junit PATH`: after the run, fetch `/export/junit` and write it. A failed
  fetch is a warning; the exit code is still the run's. With `--no-wait`, a usage error. The
  `--json` envelope has `junit` (the path) or `junit_error`.
* `hillab report --format junit --url URL --run R [--out DIR]`: the same fetch, with
  `submit`'s credentials (`HILLAB_TOKEN` or a login session). `--url` has no environment
  variable, so a CI job with `HILLAB_URL` set still exports locally unless asked.

## 4. First-wins docstrings

`decide_pr`, `stored_credential` and `mirror_status` now say why one answer is right, and
"Extending HIL Lab"'s table lists the latter two. All three should stay first-wins:

* `decide_pr`: a PR head runs once, with one trust. A "most cautious wins" merge is
  conceivable, but the decision also says whether to run at all, and there's one forge per
  repo, so no second answer exists today.
* `stored_credential`: a request carries one bearer.
* `mirror_status`: `config.yaml` has one `store.mirror`. If several mirrors were ever allowed,
  this would become a list, not a merge.

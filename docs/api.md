---
description: Every route of the coordinator's HTTP API, with its parameters, responses and the token scope it needs.
---

# HTTP API reference

The coordinator's daemon serves this API on its Unix socket, `<home>/daemon.sock`. The CLI, `hil`
(an alias for `hillab`), talks to it there, and needs no token.

With `api.listen` set in `config.yaml`, the daemon also serves the API over TCP. There, each call
needs `Authorization: Bearer <token>` with the scope listed for it, or a person's login session
(its cookie or bearer; see [logging in and roles](identity.md)). A token with `admin` has every
scope. [The API, tokens and TLS](operating.md#the-api-tokens-and-tls) says what each scope is
for and how to create tokens. A few routes need neither, such as `/hooks`, which is verified by
the webhook's secret, `/healthz` and `/readyz`;
[exposing the whole API](deploying.md#exposing-the-whole-api) lists them all.

Put TLS in front of the TCP listener with a reverse proxy mounted at the root of its name
([HTTPS and webhooks](deploying.md#https-and-webhooks)).

Errors are JSON, `{"error": "..."}`, with the matching HTTP status. Over TCP:

* A request body can be at most 1 MiB, or 5 MiB for `/hooks`. A larger body gets 413
  `too_large`. Artifact uploads through the station proxy are streamed instead, and a lease or
  attempt may upload up to 8 GiB in all (`limits.upload_gb`).
* `POST /runs` only accepts the daemon's configured repos. `plan_root` and `inventory` work only
  on the Unix socket.
* `by` fields are replaced with the token's name.

This page leaves out the dashboard's pages under `/ui` (see [the live dashboard](dashboard.md)),
the agents' tunnel `/agents/{name}/tunnel`, a WebSocket (see
[remote stations and workers](remote-agent.md)), and the station proxy that leases use to drive
boards (see [working from your laptop](remote-access.md)).

This page is generated from [`schemas/openapi.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/openapi.json).
Regenerate both with `python -m hillab.plan.schema` and `python -m hillab.api.reference > docs/api.md`.

## Runs

### `GET /events`

The lab's changes as server-sent events: a `snapshot` first, then `station`, `agent`, `queue`, `run` and `job` events, each showing what the route it comes from would show the token. Reconnecting starts with a new snapshot.

Scope: `read`.

Returns 200: a stream of server-sent events.

### `GET /me`

Who the caller is and where it may act: for each action the dashboard offers (`submit`: cancel a run; `station.operate`: drain, undrain, requalify; `approve`: approve a fork's commit; `override`: publish a lab-blocked run as passed; `rerun`: repro a job; `sessions.manage`: see people and end their sessions; `access.manage`: manage everyone's access; `access.project`: manage a project's viewers and developers; `tokens.manage`: manage everyone's API tokens; `tokens.own`: make personal tokens; `audit.read`: read the audit log), whether it may anywhere, and the projects and labs it may in (null: all). The routes still decide: a person's override or repro has checks this can't summarise. `report`: whether it may open the whole static report at `/report` (it shows every project and lab). `version`: the coordinator's build (only for a caller with a credential; the public routes never say it). `days`: how long invitations and personal tokens last here (`auth.invite_days` and so on).

Scope: `read`.

Returns 200: object.

### `GET /runs`

Recent runs, newest first (those the token sees). `project`: a policy project's runs (its repos'), not a plan's name.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `limit` | query | integer |  | `50` |
| `project` | query | string |  |  |

Returns 200: list of object.

### `POST /runs`

Start a run: one of the daemon's repos at a ref or commit (or, locally, a plan directory).

Scope: `submit`.

Body: `SubmitRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `commit` | string |  |  |  |
| `event` | string |  | `"manual"` | Over TCP always manual (another is refused) |
| `filters` | FiltersIn |  |  |  |
| `inventory` | string |  |  | Local inventory path (Unix socket only) |
| `plan_root` | string |  |  | Local plan directory (Unix socket only) |
| `priority` | `release` \| `interactive` \| `pr` \| `nightly` \| `background` |  | `"interactive"` |  |
| `project` | string |  |  |  |
| `ref` | string |  |  |  |
| `repo` | string |  |  | Repo URL; over TCP one of the daemon's repos |
| `requested_by` | string |  |  | Set from the token over TCP |
| `station` | string |  |  |  |
| `trigger` | `manual` \| `api` \| `hook` |  |  | hook: a git post-receive hook (hil enqueue); over TCP always api |

`filters` (`FiltersIn`):

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `builds_only` | boolean |  | `false` |  |
| `kinds` | list of string |  |  |  |
| `targets` | list of string |  |  |  |
| `tests` | list of string |  |  |  |
| `variants` | list of string |  |  |  |

Returns 201: `SubmitResponse`.

### `GET /runs/{run_id}`

A run record: outcome, jobs, gates. A token that sees only some of its jobs (a lab's admin) gets those, and no gates.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |

Returns 200: `RunRecord`.

### `POST /runs/{run_id}/cancel`

Cancel a queued, running or held run: queued, it leaves the queue; held for approval, it stops waiting, and approving its commit later doesn't start it; running, its jobs stop and end `skipped` (`cancelled`), and each station gets its known-good image back. The run ends `incomplete`. 409 when it has already finished.

Scope: `submit`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |

Returns 200: object.

### `GET /runs/{run_id}/events`

A run's events after `after`; waits up to `wait` seconds for new ones (long poll). The whole run's: a token must see its project.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |
| `after` | query | integer |  | `0` |
| `wait` | query | number |  | `10` |

Returns 200: `RunEvents`.

### `GET /runs/{run_id}/export/{fmt}`

A finished run's results in another format: the file that `hil report --format <fmt>` writes, such as `junit` (JUnit XML), sent as an attachment. The whole run's: a token must see its project. 404 for a format no installed exporter has, 409 while the run is queued or running.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |
| `fmt` | path | string | yes |  |

Returns 200: a file.

### `GET /runs/{run_id}/jobs`

A run's jobs, as indexed (status, station, attempts, timings).

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |

Returns 200: list of object.

### `POST /runs/{run_id}/override`

Publish a run the lab blocked as success, with who and why; refused if any failure is the code's or the test's.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `run_id` | path | string | yes |  |

Body: `OverrideRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  | Who decided; set from the token over TCP |
| `reason` | string | yes |  |  |

Returns 200: object.

### `GET /status`

The queue, running jobs, stations, active leases and agents (those the token sees).

Scope: `read`.

Returns 200: object.

## Jobs and records

### `GET /jobs/{job_id}`

A job and its diagnoses.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |

Returns 200: object.

### `GET /jobs/{job_id}/artifact`

The firmware a job built, or a test job ran: its files, for flashing them on a leased station. 409 for an untrusted run's, until its commit is approved; 410 once the artifact has been removed.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |

Returns 200: `JobArtifact`.

### `GET /jobs/{job_id}/artifact/{name}`

One file of the firmware a job built or ran.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |
| `name` | path | string | yes |  |

Returns 200: the file's bytes.

### `GET /jobs/{job_id}/attachments`

The files of a job attempt.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |
| `attempt` | query | integer |  |  |

Returns 200: object.

### `GET /jobs/{job_id}/attachments/{name}`

One file of a job attempt (a console log, say).

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |
| `name` | path | string | yes |  |
| `attempt` | query | integer |  |  |

Returns 200: the file's bytes.

### `GET /jobs/{job_id}/explain`

The evidence behind a job that didn't pass: the failing phases, measurements and cases of its last attempt that didn't pass (or `attempt`), the diagnoses, up to `lines` lines of each log around the failure, the last comparable pass and what changed since. It doesn't name a cause.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |
| `attempt` | query | integer |  |  |
| `lines` | query | integer |  | `60` |

Returns 200: `Explanation`.

### `GET /jobs/{job_id}/record`

A job's test record (the last attempt unless `attempt` is given).

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |
| `attempt` | query | integer |  |  |

Returns 200: `TestRecord`.

### `POST /jobs/{job_id}/repro`

Rebuild the job's commit and rerun it, on the same station unless told otherwise.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `job_id` | path | string | yes |  |

Body: `ReproRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `any_station` | boolean |  | `false` |  |
| `by` | string |  |  |  |
| `station` | string |  |  |  |

Returns 201: object.

## Stations and leases

### `GET /equipment`

Shared equipment (hubs, hub ports, network plugs) and the stations behind each, as far as the token sees them. In the routes below, write a piece's id with `~` for `/` and `%23` for `#`, such as `bench-pi~hub-port:1-1.2%234`.

Scope: `read`.

Returns 200: list of EquipmentOut.

### `POST /equipment/{piece_id}/drain`

Take a piece out of service: its stations get no jobs or canaries.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `piece_id` | path | string | yes |  |

Body: `DrainRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |
| `reason` | string |  | `""` |  |

Returns 200: object.

### `GET /equipment/{piece_id}/events`

A piece's history: faults by station, state changes, requalifications.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `piece_id` | path | string | yes |  |
| `limit` | query | integer |  | `50` |

Returns 200: list of object.

### `POST /equipment/{piece_id}/requalify`

Run the piece's check, then one canary per port behind it with a station; it returns its stations if they all pass.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `piece_id` | path | string | yes |  |

Returns 200: object.

### `POST /equipment/{piece_id}/undrain`

Return a drained piece to service.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `piece_id` | path | string | yes |  |

Body: `ByRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |

Returns 200: object.

### `GET /leases`

Active leases (on the stations the token sees).

Scope: `read`.

Returns 200: list of object.

### `POST /leases`

Lease a station to a person for interactive work (`hil lab lease`).

Scope: `lab`.

Body: `LeaseRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |
| `seconds` | number |  | `1800` | How long; at most a day |
| `selector` | string | yes |  | A station id, or labels: board=nrf52840dk[,k=v] |
| `via_proxy` | boolean |  | `false` | The holder drives the station only through the station proxy, with the lease's token (from any machine): the canary runs at the end only if it flashed or forwarded a port, and the lease ends after leases.idle without use |

Returns 201: object.

### `POST /leases/{lease_id}/end`

End a lease: the station's teardown (and canary reflash) runs.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `lease_id` | path | string | yes |  |

Returns 200: object.

### `POST /leases/{lease_id}/heartbeat`

Keep a lease alive; 410 once it has ended or was revoked.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `lease_id` | path | string | yes |  |

Returns 200: object.

### `GET /stations`

Stations with their state, health, owner and labels.

Scope: `read`.

Returns 200: list of StationOut.

### `POST /stations/{station_id}/drain`

Take a station out of scheduling; a busy one drains when its job or lease ends.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `station_id` | path | string | yes |  |

Body: `DrainRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |
| `reason` | string |  | `""` |  |

Returns 200: object.

### `GET /stations/{station_id}/events`

A station's recent events (state changes, canaries, quarantines). Use `~` for `/` in the id.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `station_id` | path | string | yes |  |
| `limit` | query | integer |  | `50` |

Returns 200: list of object.

### `POST /stations/{station_id}/forget`

Forget a station that's no longer in the inventory: it leaves the station list and the report; its events and results stay. 409 while an agent or station file still offers it.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `station_id` | path | string | yes |  |

Body: `ByRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |

Returns 200: object.

### `POST /stations/{station_id}/requalify`

Return a quarantined or suspect station to ready after repeated canary cycles pass.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `station_id` | path | string | yes |  |

Body: `RequalifyRequest` (optional)

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |
| `cycles` | integer |  |  | Canary cycles; the config's default if unset |
| `drained_for` | string |  |  | End only the drains asked for with this reason. If there are others, the station stays drained and no canary runs |

Returns 200: object.

### `POST /stations/{station_id}/undrain`

Return a drained station to scheduling.

Scope: `lab`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `station_id` | path | string | yes |  |

Body: `ByRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |

Returns 200: object.

## History

### `GET /tests`

Every test's results over a window, a series per (project, test, variant, target): runs, passed, failed, broken, pass rate, first-try passes, retries, flaky, durations and per-station counts (emulated runs apart); a tally of the runs by outcome; with `failures`, every job that didn't pass, with its reason, station, attempts and diagnoses. Only what the caller sees.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `since` | query | string |  |  |
| `until` | query | string |  |  |
| `ref` | query | string |  |  |
| `event` | query | string |  |  |
| `project` | query | string |  |  |
| `lab` | query | string |  |  |
| `station` | query | string |  |  |
| `run` | query | list of string |  |  |
| `limit` | query | integer |  | `50` |
| `failures` | query | boolean |  | `false` |

Returns 200: `SummaryOut`.

### `GET /tests/{test_id}/history`

A test's results across runs, newest first, a series per (project, variant, target), each row with its attempts, stations, diagnoses and final attempt's numeric measurements. `test_id`: the plan's test id, or `<plan>/<test>` (`~` for `/`). With `case`: that case's results instead, a row per job that recorded it, with its status, duration and message, and the same figures. 404 if the caller sees no run of the test at all.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `test_id` | path | string | yes |  |
| `since` | query | string |  |  |
| `until` | query | string |  |  |
| `ref` | query | string |  |  |
| `event` | query | string |  |  |
| `project` | query | string |  |  |
| `lab` | query | string |  |  |
| `station` | query | string |  |  |
| `run` | query | list of string |  |  |
| `limit` | query | integer |  | `50` |
| `variant` | query | string |  |  |
| `target` | query | string |  |  |
| `measurement` | query | list of string |  |  |
| `case` | query | string |  |  |

Returns 200: HistoryOut \| CaseHistoryOut.

### `GET /timeline`

The stations' use over a window (at most 7 days and 5000 attempts): per lane, its attempts and state bands (leased, resetting, held for a run's next job, restoring the known-good image, suspect, quarantined, drained), and its busy and held seconds. Another project's attempt on a station the caller sees is a `busy` bar.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `since` | query | string |  |  |
| `until` | query | string |  |  |
| `lab` | query | string |  |  |
| `station` | query | string |  |  |
| `project` | query | string |  |  |

Returns 200: `TimelineOut`.

## Report

### `GET /report.tar.gz`

The static report as a gzipped tar of its folder, to publish elsewhere. Without `project`: the whole report, for a caller that may read every project and lab. With it: that project's runs only (no stations or equipment pages), built on demand, for any caller that may read the project.

Scope: `read`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `project` | query | string |  |  |

Returns 200: a file.

### `POST /report/session`

A cookie that opens the whole report at `/report/` in a browser, for an API token sent as `Authorization: Bearer`, never in the URL or a form. Only for a token that may read every project and lab (403 otherwise). The cookie is `HttpOnly`, `SameSite=Strict`, `Path=/report`, `Secure` over https, and lasts 15 minutes (`expires_at`); it stops working as soon as the token is revoked. It opens the report's pages only, not `/report.tar.gz` or any other route. A login's session cookie opens the report already, so a session gets no report cookie.

Scope: `read`.

Returns 200: object.

## Decisions

### `POST /approvals`

Approve an untrusted commit (a fork PR head): its hardware jobs run (D17).

Scope: `lab`.

Body: `ApproveRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `by` | string |  |  |  |
| `commit` | string | yes |  | SHA (or a 7+ digit prefix) |
| `repo` | string |  |  | The repo the commit waits in; needed if it waits in more than one |

Returns 200: object.

### `POST /submit`

Start a run for a CI job (`hil submit`): one of the coordinator's repos at a ref or commit. The coordinator sets the event, trigger and trust.

Scope: `submit`.

Body: `SubmitIn`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `ci_url` | string |  |  | The CI job that submits the run, an http(s) URL; the run links back to it |
| `commit` | string |  |  | Commit SHA; else the ref's head |
| `filters` | FiltersIn |  |  |  |
| `plan` | string |  |  | The plan's path in the repo; must be the one the coordinator's config names |
| `ref` | string |  |  | Branch or tag, e.g. refs/heads/main |
| `repo` | string | yes |  | Repo URL: one of the coordinator's repos |

`filters` (`FiltersIn`):

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `builds_only` | boolean |  | `false` |  |
| `kinds` | list of string |  |  |  |
| `targets` | list of string |  |  |  |
| `tests` | list of string |  |  |  |
| `variants` | list of string |  |  |  |

Returns 201: `SubmitOut`.

## Imported results

### `POST /imports/junit`

Add a CI job's JUnit results to an imported run (`hil import junit`), and close the run when asked. Each suite becomes a job, each test case a case. Imported runs have no station and no lab diagnosis.

Scope: `submit`.

Body: `ImportRequest`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `ci_url` | string |  |  | The CI job the results came from, an http(s) URL; the run links back to it |
| `close` | boolean |  | `false` | Close the run and judge its gate afterwards |
| `commit` | string |  |  | Commit SHA |
| `event` | string |  |  | push, pr or manual; default: from the ref |
| `known_issues` | list of KnownIssue |  |  | Mutes, as a plan's known_issues: a failed job that one matches is recorded failed and muted, and the run's gate counts it neither way |
| `labels` | object |  |  | Labels for every job |
| `plan` | string | yes |  | The plan name the results go under (the run's project) |
| `ref` | string |  |  | Branch or tag, e.g. refs/heads/main |
| `repo` | string |  |  | Repo URL; required over TCP |
| `run_id` | string |  |  | Import into this open run |
| `run_key` | string |  |  | Import into the open run with this key (made if there is none) |
| `source` | string |  |  | The JUnit file's name |
| `suites` | list of ImportedSuite |  |  | The top-level test suites, each a job |
| `target` | string |  |  | The board or target; needed with suites |
| `test` | string |  |  | Every suite's test id; default: its name |
| `variant` | string |  | `"ci"` | The variant name |

Returns 201: `ImportOut`.

## API tokens

### `GET /tokens`

Every API token, people's personal ones (`owner`) and expired ones too until they're revoked. Never their secrets.

Scope: `admin`.

Returns 200: list of TokenOut.

### `POST /tokens`

Make a token. The answer has its secret, shown once. A token made by another token can't do more than that one or expire later (403 `beyond_yours`), and revoking the first revokes it too.

Scope: `admin`.

Body: `TokenCreate`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `expires_in_days` | integer |  |  | Left out: it never expires |
| `labs` | list of string |  |  | Restrict it to these labs' stations |
| `name` | string | yes |  | Who or what uses it, e.g. ci or alice |
| `projects` | list of string |  |  | Restrict it to these projects' runs |
| `scopes` | list of string | yes |  | Some of read, submit, lab, agent, admin |

Returns 201: `TokenCreated`.

### `DELETE /tokens/{token_id}`

Revoke a token by its id, and every token it made. Requests using them fail at once. If the audit log can't be written, they're still revoked, and the answer is a 503 that says it isn't recorded.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `token_id` | path | string | yes |  |
| `dry_run` | query | boolean |  | `false` |

Returns 200: `TokenRevoked`.

## People's access

### `GET /access`

Every grant, and what one can be for: `projects`, `labs`, and the `groups` (teams, orgs and groups) people had at their last login. A grant's `known` is false when config no longer has its project or lab: it gives nothing. `config_admins` are the admins `auth.admins` names, who can be changed only there. `roles`: those the caller may give and take away; a grant's `changeable`, whether it's one of them. A maintainer (`all` is false) gets the projects they maintain, with their grants; `groups` are then those with a grant there, and `labs` and `config_admins` are empty.

Scope: `admin`.

Returns 200: object.

### `POST /access/grants`

Give a role, in place of every one that names the same person there, by id or by login. Someone known here is stored by their id. Roles from their teams and groups stay. It applies from their next request. If the audit log can't record it, nothing changes (503). A maintainer may make viewers and developers of their projects, and gets 403 for anything else, a grant that would replace a maintainer's included. The subject is then stored as given, unless a grant in that project already has their id.

Scope: `admin`.

Body: `GrantIn`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `lab` | string |  |  |  |
| `project` | string |  |  |  |
| `role` | `viewer` \| `developer` \| `maintainer` \| `lab-admin` \| `admin` | yes |  |  |
| `subject` | string | yes |  | `github:alice`, `github:@org/team`, `github:id/<n>` or `*` (viewer only) |

Returns 201: object.

### `DELETE /access/grants/{grant_id}`

Take a role away, from their next request. `also` names more grants there, such as one by a person's login and one by their id: all of them go, or none if one can't. The last admin can't go while `auth.admins` names none (409 `last_admin`). A removal the audit log can't record still happens: 503 `not_recorded`. `still`: a sentence for each other grant of their own that names them there, by id or by login, and stays. `tokens`: if it takes away someone's last admin role, the tokens they made that still work. With `dry_run` nothing changes, and for a team's or group's grant `people` are those seen here whose role there it would change, as of their last login: `was` and `now`, null for none. `people` is null for a maintainer. A maintainer may take away viewer and developer in their projects (403 for any other grant, or one that isn't there).

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `grant_id` | path | string | yes |  |
| `also` | query | list of string |  | `[]` |
| `dry_run` | query | boolean |  | `false` |

Returns 200: any.

### `GET /access/invites`

The open invitations, newest first: never their links, which are shown only once. A maintainer gets those for viewers and developers of their projects. `works` is false for one whose link is refused now, because whoever made it could no longer give that role; `problem` says why. It works again if they can again.

Scope: `admin`.

Returns 200: list of object.

### `POST /access/invites`

Make a link that gives one role to whoever accepts it first, within `auth.invite_days`, even if the provider's allow-list wouldn't let them in. `url` is shown only in this answer. If the audit log can't record it, none is made (503). A maintainer may invite viewers and developers to their projects (403 for anything else); in other projects, someone the allow-list refuses who comes in that way doesn't count as "everyone who can log in".

Scope: `admin`.

Body: `InviteIn`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `lab` | string |  |  |  |
| `note` | string |  |  |  |
| `project` | string |  |  |  |
| `role` | `viewer` \| `developer` \| `maintainer` \| `lab-admin` \| `admin` | yes |  |  |

Returns 201: object.

### `DELETE /access/invites/{invite_id}`

Cancel an invitation: its link stops working at once, also for someone who is logging in with it now. One the audit log can't record is still cancelled: 503 `not_recorded`. A maintainer may cancel those they're shown (403 for others).

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `invite_id` | path | string | yes |  |

Returns 200: any.

### `POST /access/people/{person}/restore`

Restore someone who is suspended: they can log in again, with the roles they have now. Sessions from before stay ended. If the audit log can't record it, nothing changes (503).

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `person` | path | string | yes |  |

Returns 200: object.

### `POST /access/people/{person}/suspend`

Suspend someone who has logged in: their sessions end, and their logins and requests are refused whatever roles they have. `person`: their id, with `~` for `/`. An admin named in config can't be suspended (409 `config_admin`), nor the last admin (409 `last_admin`). A suspension the audit log can't record still happens: 503 `not_recorded`. `tokens`: those they made, or made with one they made, that still work: a suspension doesn't stop them, so revoke them with `revoke_tokens` or one by one. `paused_tokens`: their personal tokens, which work again if they're restored. `expired_tokens`: those of either kind that have expired. `revoke_tokens` revokes all three. `tokens_revoked`: what it revoked. With `dry_run` nothing changes, and `sessions_ended` is how many would end.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `person` | path | string | yes |  |

Body: `SuspendIn` (optional)

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `dry_run` | boolean |  | `false` | Say what it would do, and change nothing |
| `reason` | string |  |  |  |
| `revoke_tokens` | boolean |  | `false` | Also revoke every token they made |

Returns 200: any.

### `POST /access/preview`

What a grant would change, without making it: `gains` and `loses`, a sentence for each thing. For someone known here, their other roles count: they gain only what they couldn't do already. `replaces_all`: every grant it would replace, highest role first; `replaces`: the first of them, or null. `still`: a sentence for each higher role they keep there, from a team, a group or being an admin, which this grant doesn't lower. `suspended`: they are now, so nothing here applies until they're restored. For a maintainer, only the grants in that project that name the subject count: `still` is always empty and `suspended` always null, since what else is so of the person is not theirs to know.

Scope: `admin`.

Body: `GrantIn`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `lab` | string |  |  |  |
| `project` | string |  |  |  |
| `role` | `viewer` \| `developer` \| `maintainer` \| `lab-admin` \| `admin` | yes |  |  |
| `subject` | string | yes |  | `github:alice`, `github:@org/team`, `github:id/<n>` or `*` (viewer only) |

Returns 200: object.

## Secrets

### `GET /secrets`

Secrets' names and bindings (never a value): those of the projects the caller acts for.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `project` | query | string |  |  |

Returns 200: list of SecretOut.

### `DELETE /secrets/{project}/{name}`

Remove a stored secret (audited). Config secrets: 409.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `project` | path | string | yes |  |
| `name` | path | string | yes |  |

Returns 200: object.

### `PUT /secrets/{project}/{name}`

Set a stored secret's value and binding (audited). Config secrets: 409.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `project` | path | string | yes |  |
| `name` | path | string | yes |  |

Body: `SecretIn`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `as` | `env` \| `file` |  | `"env"` |  |
| `events` | list of `push` \| `tag` \| `pr` \| `schedule` \| `manual` \| `submit` |  |  |  |
| `jobs` | `tests` \| `builds` \| `both` |  | `"tests"` |  |
| `refs` | list of string | yes |  | Branches or tags (globs): refs/heads/main |
| `value` | string | yes |  |  |
| `workers` | list of string |  |  | Empty: any that takes secrets |

Returns 200: `SecretOut`.

## Audit log

### `GET /audit`

Audit events, oldest first, with the filters given; `next` continues the page. Only the events the caller may read.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `since` | query | string |  |  |
| `until` | query | string |  |  |
| `kind` | query | string |  |  |
| `actor` | query | string |  |  |
| `run` | query | string |  |  |
| `station` | query | string |  |  |
| `lab` | query | string |  |  |
| `project` | query | string |  |  |
| `outcome` | query | `ok` \| `refused` \| `error` |  |  |
| `after` | query | string |  |  |
| `limit` | query | integer |  | `100` |
| `order` | query | `asc` \| `desc` |  | `"asc"` |

Returns 200: `AuditPage`.

## Store

### `GET /store`

The index's backend, schema version and store id, its counts, and the mirror's state (runs pending, last success, last error).

Scope: `admin`.

Returns 200: `StoreStatus`.

## Agents and workers

### `GET /agents`

Registered agents (they serve stations) and their link health: those serving the token's labs. A worker that serves no station is under `/workers`.

Scope: `read`.

Returns 200: object.

### `POST /agents/register`

A `hil agent` offers its stations; repeated every few seconds as its heartbeat. A token restricted to labs registers stations in those labs only.

Scope: `agent`.

Body: `AgentRegistration`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `builds` | list of string |  | `[]` |  |
| `busy` | list of string |  | `[]` |  |
| `consoles` | object |  | `{}` |  |
| `equipment` | list of object |  |  |  |
| `holds` | list of string |  | `[]` |  |
| `key` | string | yes |  |  |
| `leases` | object |  | `{}` |  |
| `name` | string | yes |  |  |
| `profile` | object |  | `{}` |  |
| `protocol` | integer |  | `1` |  |
| `runs` | list of string |  | `[]` |  |
| `sandbox` | string |  |  |  |
| `secrets` | boolean |  | `false` |  |
| `stations` | list of object |  | `[]` |  |
| `untrusted_only` | boolean |  | `false` |  |
| `url` | string | yes |  |  |
| `version` | string |  | `""` |  |

Returns 200: object.

### `POST /agents/{name}/adopt`

Bind an agent name to the token it registers with (`hil agent adopt`; Unix socket only). A name the coordinator knows with no owner is refused to every token until then.

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `name` | path | string | yes |  |

Body: `AgentAdopt`

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `token` | string | yes |  | The token's name or id, as `hil token list` shows it |

Returns 200: object.

### `POST /agents/{name}/disown`

Unbind an agent name from its token (`hil agent disown`; Unix socket only).

Scope: `admin`.

| Parameter | In | Type | Required | Default |
| --- | --- | --- | --- | --- |
| `name` | path | string | yes |  |

Returns 200: object.

### `GET /workers`

Registered workers (they take builds, tests or simulations) and their link health. One that also serves stations is under `/agents` too.

Scope: `read`.

Returns 200: object.

## Webhooks

### `POST /hooks`

Forge webhooks (GitHub, GitLab, Forgejo/Gitea), verified by the repo's shared secret instead of a token: a push makes the daemon poll that repo now.

No token: verified by the webhook's secret.

Returns 200: `HookResult`.

## Daemon

### `GET /healthz`

Liveness: 200 while the daemon serves and isn't stopping, else 503. Public.

No token: public.

Returns 200: `Health`.

### `GET /readyz`

Readiness: 200 once started, with the index answering and the audit log writable; else 503 and the failing checks' codes (`starting`, `stopping`, `index`, `audit`). Public.

No token: public.

Returns 200: `Readiness`.

### `POST /shutdown`

Stop the daemon (running jobs finish their teardown).

Scope: `admin`.

Returns 202: `Ok`.

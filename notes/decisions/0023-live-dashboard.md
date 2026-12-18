# 0023 · The live dashboard

Status: accepted by the maintainer (Dec 16 2026), with section 9's answers: server-sent events
for live updates; plain HTML and our own JavaScript; Floor tape on the dashboard only; cancel
stops running jobs too. Settles D64 of the [Phase 4 plan](../plans/phase4_plan.md) for milestone M3b
and criterion 10.

## 1. What the code does today

* **No browser view of the lab.** Operators use `jigworks status`, `lab list`, `timeline` and
  the static report. The auth plug-in serves a few pages (login, device approval) and nothing
  else under `/`.
* **Events exist per run and per station, not for the lab.** `GET /runs/{id}/events` is a long
  poll over a run's in-memory log (`sched/runstate.py`); `GET /stations/{id}/events` returns a
  station's recent history. Nothing streams agent changes, link quality, the queue, or several
  runs at once.
* **Cancelling exists inside the scheduler, not in the API.** Each running run has an engine
  (`Daemon.engines`); `Engine.cancel()` stops it and its jobs end `skipped` with reason
  `cancelled` (gates count them as unknown, `records/gates.py`). The daemon only calls it when
  it stops. A queued run can't be taken out of the queue.
* **A plug-in can add routes** (`plugins.routers`, decision 0020) and is active when installed
  and configured.
* **The design language exists** (`DESIGN.md` at the repository's root, `design/`): tokens, fonts,
  status glyphs, logo. Nothing uses it yet.

## 2. The dashboard plug-in

* A plug-in named `dashboard` in the `jigworks.plugins` group, code in
  `jigworks.integrations.dashboard`, served under `/ui` on the coordinator's TCP API (not the
  Unix socket). **Active whenever installed**, like `workers` and `secrets` (0020 section 10);
  `dashboard: { enabled: false }` turns it off.
* **It uses only the public HTTP API.** The server renders each page's frame (header, navigation,
  empty regions, templates) with Jinja, as the report does; the page's JavaScript fills it from
  the API and keeps it current from `GET /events`. Anything the page shows, a script can get the
  same way, and the dashboard needs no access of its own.
* **Plain HTML, CSS and our own JavaScript**: no Node, no bundler, no third-party front-end code.
  The wheel stays pure Python. Target: a few hundred lines of JS, modern browsers only.
* **Pages**: the lab (stations by lab with state, health and last event; agents with version,
  drivers and link quality), the queue and running jobs, recent runs (linking into the static
  report where it's published, and to the API record otherwise), and one station's history.
* **Actions**: drain, undrain, requalify a station; cancel a run. Each is the API's own route
  under its own scope, audited when the audit plug-in is installed. A control a caller's scopes
  don't allow is drawn disabled, and the API refuses it anyway.

## 3. The event stream: `GET /events`

* **Server-sent events**, scope `read`, `text/event-stream`. One event per change:
  `station` (state, health, owner), `agent` (ok/lost, version, link quality every few seconds),
  `run` (queued, started, finished, outcome), `job` (started, finished, status). Each carries
  the same JSON as the API's own resource for it, so a client applies it without another call.
* **Filtered per caller**: a token limited to projects or labs gets only what `GET /stations`,
  `/agents` and `/runs` would show it (`api/visibility.py`).
* **Resumable**: events are numbered; a reconnect with `Last-Event-ID` gets what it missed from
  a bounded in-memory ring (a few thousand events), or a `reset` event telling it to reload.
  A comment line every 15 s keeps proxies from closing an idle stream.
* **One hub in core** (`sched/events.py`): the daemon's existing change points publish to it;
  subscribers each get a bounded queue, and one that can't keep up is dropped and reconnects.
* A browser's `EventSource` can't send an `Authorization` header, so the page reads the stream
  with `fetch` and parses it itself (with the auth plug-in's cookie, `EventSource` would work,
  but one code path serves both).
* The CLI uses it too: `jigworks events [--url]` prints one JSON line per event.

## 4. Cancelling a run: `POST /runs/{id}/cancel`

* Scope `submit`, and the caller must see the run's project, as for submitting it.
* A **queued** run leaves the queue; its jobs are recorded `skipped` (`cancelled`) and the run
  ends `incomplete`.
* A **running** run's engine is cancelled: running jobs stop at once and end `skipped`
  (`cancelled`), the run ends `incomplete`, and each station it held runs its canary before its
  next job (a job cut off mid-flash leaves the board unknown).
* A finished run: 409. Cancelling twice is not an error.
* The record names who cancelled it; the audit plug-in logs it.

## 5. Login

* With the auth plug-in, the browser login it already has; the session cookie works on the API
  (with its Origin check on changes).
* Without it, a token: the page asks for one, keeps it in the tab's `sessionStorage` (gone when
  the tab closes, never in a cookie or `localStorage`) and sends it as `Authorization: Bearer`.
* `/ui` itself is public (it's a frame with no data); every byte of data comes through the API.

## 6. The look

* **Floor tape** (`DESIGN.md`), on the dashboard only; the static report and
  the docs site adopt it later, as their own work.
* The package carries copies of `design/tokens.css`, the fonts, the status glyph sprite and the
  logo files it uses (under `integrations/dashboard/static/`); a test fails when a copy differs
  from `design/`, so DESIGN.md stays the one source.
* Every status on the page is its tape colour with its glyph and its word; aisle yellow is the
  header, navigation, focus and selection only. Light and dark follow the system.
* No fonts, scripts or styles from a CDN: the dashboard works on a lab network with no internet.

## 7. Order of work

1. The event hub and `GET /events`, with `jigworks events`.
2. `POST /runs/{id}/cancel`.
3. The plug-in: `/ui`, static assets with the sync test, the frame, login by token or session.
4. The pages: lab and agents, queue and running, recent runs, station history; live updates.
5. The actions: drain, undrain, requalify, cancel.
6. Docs (a guide page, the API reference) and CI: the core-only job also runs the dashboard's
   tests (`JIGWORKS_PLUGINS=dashboard`: no service plug-ins, so a token).
7. The bench: criterion 10 from the maintainer's laptop.

## 8. Not in M3b

* A console in the browser, leases from the page, editing inventory or config (D64).
* The static report and docs site in Floor tape (section 6).
* Charts of health or link quality over time: the numbers now, charts later.

## 9. Questions for the maintainer (answered Dec 16 2026)

1. Live updates: **server-sent events, `GET /events`**.
2. Front end: **plain HTML and our own JavaScript**, no third-party front-end code.
3. Design scope: **the dashboard only**; the report and docs later.
4. Cancel: **stops running jobs too**, and their stations run their canaries.

## 10. Decisions made during the work

* **No hub; each connection compares snapshots** (section 3). The change points a hub would
  need are spread across the scheduler, health checks, agents and leases, and a missed one would
  be a silent gap. Instead each `/events` connection reads what its caller may see once a
  second, through the same functions as `/status`, `/runs` and `/runs/{id}/jobs`, and sends the
  differences (`api/events.py`). Visibility is then the routes' own by construction. The cost is
  a read per connection per second, small for a lab's handful of viewers.
* **A reconnect gets a new snapshot, not a replay.** With no ring there is nothing to replay
  from; the first event of every connection is a `snapshot`, and the page redraws from it.
  Events still carry an `id`.
* **Agents' link quality and last contact** change every ping; they are sent at most every
  5 s, while an agent's other changes are sent at once.
* **Running jobs come from the run's live log** (`GET /runs/{id}/events`), folded into one row
  per job. A token that sees only part of a run (a lab-restricted token) gets no job events for
  it, as that route refuses it too.
* **`GET /me`** (scope `read`) was added so a page can know which actions to offer: the
  credential's name and kind, and for `submit` and `station.operate` whether it may act at all
  and on which projects and labs. Controls the credential may not use are left out rather than
  drawn disabled (section 2): a disabled button with no way to say why was noise in a
  read-only view. The API refuses them regardless.
* **A person's cancel keeps the canary.** The engine already skipped a station's reflash when
  cancelled, because the only cancel was the daemon stopping. Now `Engine.cancel(by)` records
  who; the reflash is skipped only for the daemon's own stop (no `by`), so a cancelled run's
  stations run their canaries (section 4).
* **Cancel is decided by the record**: a run whose outcome is no longer queued, running or
  awaiting approval is finished (409), even if its thread has not exited yet.
* **The page redraws only what a change touches, and never while a control is pressed.**
  Redrawing a whole table every second swapped buttons out from under clicks on the bench
  check. Each page now names the changes it shows; the lab page replaces only the agents table
  for agent changes; a redraw waits while a pointer is down or a confirmation is open.
* **Copies of the design assets.** The wheel can't reach `design/`, so `tokens.css`, the fonts,
  the glyph sprite and the logo files are copied into the plug-in's `static/`, and a test fails
  when a copy differs from `design/`.
* **Runs link to the static report only with `report.url`**; without it the runs page says how
  to set it. The run's jobs open in place, from `/runs/{id}/jobs`.

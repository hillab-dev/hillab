# 0040 · The dashboard's next actions: approve, logs, override, repro, equipment

Status: accepted by the maintainer (Dec 20 2026), with section 11's answers: logs shown on the
dashboard; "Publish as passed"; repro on the same station only; the attachment headers.
Follows [the dashboard audit](../audits/2026-12-20-dashboard.md) and extends decision 0023.

## 1. What the code does today

* **The dashboard shows problems it gives no way to act on.** A run waiting for approval is
  tagged "held" and told "Waiting for a maintainer to approve it", with no button. A failed job
  shows its state and reason, and the evidence (console log, record) is only in the static
  report, so only when `report.url` is set. An equipment piece has no page: its tile links to
  the Lab page filtered to the stations behind it.
* **The API already does all of it**: `POST /approvals`, `GET /jobs/{id}/attachments[/{name}]`
  and `/jobs/{id}/record`, `POST /runs/{id}/override`, `POST /jobs/{id}/repro`,
  `GET /equipment/{id}/events`. Each has its scope (`approve`, `override` and `rerun` are all
  `lab`; `policy.ACTION_SCOPE`) and its audit entry.
* **`GET /me` reports two actions**: `submit` (cancel) and `station.operate`. The page offers
  only what `/me` says it may, so new actions need new entries there.
* **The page's credential is a bearer token in `sessionStorage`** (or a session cookie with
  logins). A plain `<a href>` to an attachment sends no token, so it fails with a token and
  works with a login.
* **Attachments are served as files** (`FileResponse`) from the coordinator's own origin. An
  attachment a test wrote as HTML, opened directly, would run on that origin.

## 2. Fix first: the audit's defects

One change before the features, so they start on a clean page:

* **The stray "null"** on the Station page and above the Runs table (`replaceChildren` given
  `null`). One helper that drops falsy children; a test that renders each page and finds no
  "null" text.
* **Failed-red only for failures and input errors.** Jobs that didn't load show as plain text.
  The sign-in error keeps `text-failed`, as DESIGN.md's `input-error-message` specifies; refusals
  from the new actions below go in the toast, in ink.
* **Counts that agree**: the lab zone says "on the coordinator" when no agent serves it.
* **Sign out at 24 px or more.**
* **One name per column**: a job's result is "Status" everywhere, a run's "Outcome";
  "Attempts"; "Where" (station, agent or worker) on both pages.
* **Station history in words**: `drain->drained` becomes "drained", with the kind in the tip.
* **Copy**: "Log in" on the page as in the CLI and docs; the four strings the audit lists;
  `hil status` in the noscript line.

## 3. `GET /me`: three more actions

`may` gains `approve`, `override` and `rerun`, each `{any, projects, labs}` as now, from the
same `policy.visible()`. Additive: a client that ignores them is unaffected. The docstring and
`docs/api.md` (regenerated) list five actions.

The API stays the judge. For a person, override and repro have checks `/me` can't summarise
(a lab admin may repro on their lab's stations; override needs every failure to be the lab's).
The page offers the control when `/me` says the action is possible for the project, and shows
the API's refusal when it isn't.

## 4. Approve a fork PR's commit

* **Where**: the Runs page, on a run whose outcome is `awaiting_approval`, and on the Queue
  page for the same run. Beside Cancel: **Approve**.
* **Confirm inline**, as the other actions do: "Run this commit's hardware jobs? It comes
  from a fork. Approve it only after you've read the change." Buttons: "Approve" and "Not yet".
  The commit's short SHA and the repo show in the question.
* **Calls** `POST /approvals {commit, repo}` from the run's own record. A 409 (already
  approved, waits in more than one repo) and a 403 show as the toast, in ink.
* **After**: the run's next `run` event moves it on; nothing else to do.
* **Shown only** when `/me` says `approve` for the run's project.

## 5. A job's logs and files

The most-used addition, and the one with a security edge.

* **Where**: every job row (Runs, expanded; Queue, running jobs) gets its job name as a
  button. Pressing it opens a row beneath it, as a run row opens its jobs.
* **What the row shows**: the attempts, one button each with its status and station (DESIGN.md's
  attempt strip is a test's jobs across runs, sized by duration: not this), the chosen attempt's diagnosis and
  measurements from `/jobs/{id}/record`, and its files from `/jobs/{id}/attachments`. The console
  log opens by default.
* **Fetched, never linked.** The page fetches a file with its credential and shows it as text
  in a `<pre>` (the "Evidence block"). It never puts an attachment in an `<iframe>` or `<img>`,
  and never inserts it as HTML. A file that isn't text (by type or a NUL byte in the first
  4 KiB) gets a Download button that saves it through a blob URL.
* **Big logs**: show the last 2,000 lines, with "Show all (N lines)". A failure is almost
  always at the end.
* **Running jobs**: a Queue row is folded from the run's live log and keyed by the job's key,
  and a job has no record until it finishes. So a Queue job opens once it has finished (its id
  found in `GET /runs/{id}/jobs`); a running job's console waits for the live consoles 0023
  deferred. (Changed during the work: the plan first offered "the files so far" and Refresh.)
* **The API's side**: attachment responses get `Content-Disposition: attachment`,
  `X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox`, so a direct visit
  can't run anything either. This protects scripts and the CLI too.
* With `report.url` set, the row also links to the attempt's page in the report.

## 6. Override a lab-blocked run

* **Where**: Runs, on a finished run whose outcome is `incomplete` or `failed` and that hasn't
  been overridden. **Publish as passed**.
* **Confirm inline with a reason** (required, as the API requires it): "Publish this run as
  passed? Only if every failure was the lab's. Your name and reason go on the run." Buttons:
  "Publish" and "Keep it blocked".
* **Calls** `POST /runs/{id}/override {reason}`. A 409 lists why it was refused (a failure
  that's the code's); the toast shows that list.
* **After**: the run's row shows its overridden state and who did it. The run record already
  carries `override`; the row adds a plain tag "overridden" with the reason in its tip. It's a
  plain tag, not a status colour: the run's outcome is unchanged.
* **Shown only** when `/me` says `override` for the run's project.

## 7. Repro a job

* **Where**: in a finished run's job rows, on a job that `failed`, `broken`, or is tagged
  flaky. **Run again**.
* **Confirm inline**: "Rebuild this commit and run the job again on {station}? The result is
  compared with this one." Buttons: "Run again" and "Back". A job that had no station (a build,
  a QEMU test) says "…run the job again?".
* **Calls** `POST /jobs/{id}/repro {}`: the same station, as `hil repro` does. Choosing
  another station is left to the CLI for now.
* **After**: the response names the new run; the toast links to it on the Runs page.
* **Shown only** when `/me` says `rerun` for the run's project or the station's lab.

## 8. The equipment page

* **At** `/ui/equipment/<agent>~<piece>`, like a station's page: the piece's kind and state,
  its tape, its actions (drain, undrain, requalify, as in the Lab table), the stations behind
  it with their states (each a link), and its history from `GET /equipment/{id}/events`.
* Every link to a piece (the Lab graph's equipment list, the Lab table, a station's "On hold
  behind …") goes here instead of the filtered Lab view. The filter stays available from the
  page: "Show these stations in the lab".
* The route and template follow `/ui/stations/{id}`; `SHOWS` gains `equipment:<id>`.

## 9. Order of work

One step at a time, each its own PR and reviewed before the next:

1. **The audit's defects** (section 2), with the "no null" test.
2. **`/me`'s three actions** (section 3) and the attachment headers (section 5's last bullet):
   API only, with tests.
3. **Approve** (section 4).
4. **Logs and files** (section 5).
5. **Override and repro** (sections 6 and 7): both are buttons on Runs rows behind inline
   confirmations.
6. **The equipment page** (section 8).

Each step updates `docs/dashboard.md` (pages, the actions table) and
`tests/integration/test_dashboard.py`. Steps 3 to 6 are rendered on the fake lab in light
and dark before review, at desktop width and at 640 px.

## 10. Not in this work

* Test history, the station timeline, runs paging and filters, JUnit export (the audit's 6 to
  9). Next, once this lands.
* An admin view (audit log, sessions, forget, adopt, store status).
* Triage: it needs an API route first.
* Choosing a station for a repro; streaming a running job's console.

## 11. Questions for the maintainer (answered Dec 20 2026)

1. Logs: **shown on the dashboard** (section 5), so it's useful with no `report.url`.
2. Override's label: left to the plan. **"Publish as passed"**, the words `docs/commands.md`
   already uses for `hil override`; the tag on the run says "overridden".
3. Repro: **the same station only**, as the CLI's default.
4. The attachment headers: **fine**, in step 2.

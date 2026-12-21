# Dashboard audit · Dec 20 2026

Three passes over the live dashboard (`src/hillab/integrations/dashboard/`): what the API and
CLI offer that it doesn't, a design audit against DESIGN.md (Impeccable's audit), and a copy
review (Humanizer). The work that follows from it is planned in
[decision 0040](../decisions/0040-dashboard-actions.md).

Rendered on a local fake lab (`tests/fixtures/fake_lab`, two stations, three runs, one
station drained), light and dark, at 1280 px. The narrow-width pass was read from the CSS: the
browser window wouldn't go below 606 px.

## 1. Features the API has and the dashboard doesn't

The dashboard calls six routes (`/me`, `/stations`, `/events`, `/stations/{id}/events`,
`/runs/{id}/jobs`, `/auth/session`) of about 45, and offers seven actions (drain, undrain,
requalify for stations and equipment; cancel a run).

| # | Feature | API | CLI | Where it fits |
| --- | --- | --- | --- | --- |
| 1 | Approve a fork PR's commit | `POST /approvals` | `hil approve` | Runs: an `awaiting_approval` run shows "held" and says it waits for a maintainer, with nothing to press |
| 2 | A job's logs and files | `GET /jobs/{id}/attachments[/{name}]`, `/jobs/{id}/record` | `hil logs` (local only) | Runs and Queue: the job row stops at state and reason |
| 3 | Override a lab-blocked run | `POST /runs/{id}/override` | `hil override` | Runs: on a finished run the lab failed |
| 4 | Repro a job | `POST /jobs/{id}/repro` | `hil repro` | Runs: on a failed or flaky job |
| 5 | An equipment page | `GET /equipment/{id}/events` | `hil lab show <piece>` | Equipment only links to a filtered Lab view; stations have a page |
| 6 | Test history | `GET /tests`, `/tests/{id}/history` | `hil history` | From a job's `flaky` tag |
| 7 | Station timeline | `GET /timeline` | `hil timeline` | Station page |
| 8 | Runs filter and paging | `GET /runs?project=&limit=` | | Runs |
| 9 | Export JUnit | `GET /runs/{id}/export/junit` | `hil report --format junit` | Runs |
| 10 | Audit log, sessions, forget a station, adopt an agent, store status | `/audit`, `/auth/sessions`, `/stations/{id}/forget`, `/agents/{name}/adopt`, `/store` | various | An admin view, if there is one |

Out of scope by decision 0023: leases from the page, a console in the browser, editing
inventory or config. CLI-only with no API: `triage`, `env`, `secret`, `token`, `index`,
`backup`, `restore`, `netns`, `extensions`; of these only triage belongs on the dashboard, and
it needs a route first.

## 2. Design audit (Impeccable)

| # | Dimension | Score | Key finding |
| --- | --- | --- | --- |
| 1 | Accessibility | 3 | Sign out is a 50×17 px target; contrast passes (muted text 6.7:1 dark, 7.4:1 light) |
| 2 | Performance | 3 | Fine for a lab's handful of viewers; whole views redraw on each change |
| 3 | Theming | 4 | Tokens only, no raw colours; light and dark both follow the system |
| 4 | Responsive | 3 | One 640 px breakpoint; tables scroll in `.wrap`; not checked at phone width |
| 5 | Implementation integrity | 3 | A stray "null" on the Station page; failed-red for jobs that didn't load |
| **Total** | | **16/20** | **Good** |

**Integrity verdict: pass.** It's recognisably Floor tape: tape states with glyph and word,
yellow kept to the header, navigation and selection, the station plate, no shadows or rounded
cards. The detector found nothing in the source. The issues below are isolated.

### Findings

- **[P1] "null" printed on the page.** `renderStation` passes `s.held ? h(...) : null`, and
  `renderRuns` passes `REPORT ? null : h(...)`, straight to `view().replaceChildren()`, which
  turns `null` into the text "null". It shows before the station plate on every station that
  isn't on hold, and above the Runs table whenever `report.url` is set (so on every coordinator
  that publishes a report). `app.js:1029`, `app.js:1051`. Fix: filter falsy children before
  `replaceChildren`, in one helper. `/impeccable harden`
- **[P2] Failed-red for an error that isn't a failure.** `.err` (`dashboard.css:240`) is
  `--text-failed`, and it was used when a run's jobs didn't load (`app.js:1024`). That isn't a
  test failure (DESIGN.md's One Meaning Rule). The sign-in error keeps it: DESIGN.md's
  `input-error-message` component specifies `text-failed` for an input's error, so that use
  follows the spec. `/impeccable colorize`
- **[P2] The lab's counts disagree.** The heading line says "1 lab · 0 agents · 2 stations"
  while the lab zone says "2 stations on 1 agent": the zone counts the coordinator as an agent
  and the heading doesn't. Say "on the coordinator" in the zone when there is no agent.
  `/impeccable clarify`
- **[P2] Sign out is too small.** 50×17 px, under WCAG 2.5.8's 24 px and next to the user's
  name. `/impeccable adapt`
- **[P3] One idea, three column names.** A job's result is "Status" on Runs, "State" on the
  Queue, and a run's is "Outcome"; "Attempt" on the Queue, "Attempts" on Runs; "Station" on
  Runs, "Where" on the Queue. Pick one each. `/impeccable clarify`
- **[P3] Raw event kinds in station history.** The History table shows `drain->drained`. Map
  kinds to words ("drained"), keep the raw kind in a tooltip. `/impeccable clarify`

Worth keeping: inline confirmations in place of the control (no browser dialogs), focus moved
into them, the live/stale state that dims the page, controls left out rather than drawn
disabled, tooltips that also show on keyboard focus, the filter kept in the address.

## 3. Copy review (Humanizer)

The dashboard's copy is plain and specific, in the docs' voice. No stock phrases, sales words
or staged openers. What's worth changing:

- **The docs and the page name sign-in differently.** `docs/dashboard.md` says the page offers
  "Log in"; the page says "Sign in" and "Sign in with your account", and the CLI is
  `hil login`. Pick one word. "Log in" matches the CLI and `identity.md`.
- **"A test failed: the code under test."** (`app.js:77`) reads as two fragments. "A test
  failed because of the code under test." The `broken` line beside it ("The lab failed …, not
  the code under test.") is a real contrast and stays.
- **"No run is going."** (`app.js:995`) → "Nothing is running."
- **"Machines that build, and run tests and simulations."** (`app.js:762`): the comma splits
  the list oddly. "Machines that build and run tests and simulations."
- **"Hover a state for what it means." / "Hover an outcome for what it means."** These are
  column hints that only help with a mouse; the tips also open on focus and touch. "What each
  state means" reads right on every input.
- **The noscript line says `hillab status`.** The other copy and the docs write `hil`; it
  should say `hil status` (with the alias said once, or not at all on a one-line fallback).
- **The station facts mix case.** "Health" and "Held by" are capitalised; the label keys next
  to them (`board`, `rev`, `radio`) are not. They're data, so set them in mono rather than
  recasing them.

`docs/dashboard.md` itself needs no rewrite. Its actions table says cancel has no CLI, which is
true and a gap on the CLI's side.

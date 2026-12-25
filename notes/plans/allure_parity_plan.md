# Allure parity: assessment and plan

> **Retired (Dec 25 2026).** Done, and no longer updated; new work is in [GitHub issues](https://github.com/hillab-dev/hillab/issues).
> The one follow-up listed as open, how the Stations card counts boards whose agent went away, is
> built too.

Written 2026-12-21. Question: would a team that uses Allure for embedded CI still need it once
it has HIL Lab? Reference case: Golioth's setup, described in "How we use Allure Report to
understand continuous integration tests" (blog.golioth.io, Dec 2024).

## The reference case

Golioth runs 541 pytest HIL tests on every PR of its firmware SDK: 8 boards (3 ESP-IDF, 5
Zephyr), two Zephyr native-sim targets and Linux, on self-hosted and GitHub-hosted runners in a
GitHub Actions matrix. Their workflow:

1. Each matrix job runs `pytest --alluredir=...` and uploads its results as an artifact, pass
   or fail.
2. A `merge_reports` job downloads every `allure-reports-*` artifact into one folder.
3. A publish job checks out `gh-pages` for the previous history, generates the report and
   pushes it back. The site keeps the last 20 runs, with `main` kept apart from other branches.
4. A pytest plugin sets the board, platform and runner as Allure tags and parameters, and makes
   `hil.<platform>.<board>` the parent suite, so results group by board.
5. A composite action masks secrets in logs first, because the site is public.

What they say they get from it: a summary of hundreds of results, error output and logs "at the
click of a button", and per-test history to tell an environment failure (cellular, WiFi,
flashing tools, latency) from a rare real bug, and to see how often a failure recurs.

## Verdict

On the hard part HIL Lab is ahead of Allure. Golioth uses Allure's history to work out by eye
whether a failure was the environment or the code. HIL Lab answers that at the source: diagnoses
make it `broken` or `failed`, a lab failure is retried on a sibling board, flakiness is judged
on the same commit and stored, and failing stations are quarantined. Allure has no equivalent;
its regex categories come closest.

On the reporting surface around that, a team would still miss Allure. The gaps are
practical ones. The report can't be published as a folder without its log links breaking. There
is no overview page. 541 tests would be a flat list with no filter. A pytest file's individual
tests have no history of their own. And there is no way in for results that didn't run through
HIL Lab.

## Scorecard

| Allure feature | HIL Lab today | Gap |
| --- | --- | --- |
| Statuses: passed, failed, broken, skipped | Same words. `broken` means the lab, decided by diagnoses | None. Ahead |
| Retries view | Every attempt, its station and diagnoses on the test page; attempt count on the run page | None |
| Flaky marker | Judged on the same commit, stored, per job and per case; weekly flaky-rate chart | None. Ahead |
| Categories (regex over messages) | "Failures by cause" on each run, by diagnosis code, with known-issue links | Per run only, no view across runs |
| Known issues, mute | `hil triage link`, plan `known_issues:` with expiry | None |
| History per test | Status strip, pass rate, retries, per-station share, measurement and duration charts | Job level only. Cases (a pytest file's tests, a Twister suite's cases) have none |
| Trend graph on the overview | None | No status-count trend across runs, no overview page |
| Suites, Behaviors, Packages trees | Flat Tests table, failures first | No grouping, filter or search |
| Tags, parameters, parent suite (board) | Series per test, variant and target. Board grouping is built in | Grouping is in the data but the Tests page doesn't use it |
| Severity, owner | Labels on the record; owner shown as a chip | Can't filter or group by them |
| Steps | Phases, subtests, nested cases | Shown as flat tables, readable enough |
| Attachments shown inline | Linked files; CSV traces drawn as charts | No inline log or image. The live dashboard has an inline log, the static report doesn't |
| Environment widget | Provenance (toolchain, west lock, tools, environments) and link quality are recorded | The run page doesn't show provenance |
| Executors (CI build link) | None | Runs don't record the CI job that submitted them |
| Timeline | Per-station timeline with state bands | None. Ahead |
| Self-contained output to publish anywhere | One stylesheet with embedded fonts, works offline | Attachment and repro links point outside the report folder (below) |
| Merging results from many CI jobs | Not needed when a coordinator schedules everything | No path for a team that keeps its own CI matrix |
| Branch separation (`main` vs PRs) | Runs carry ref and event; history is grouped by project | No ref or event filter on the report |
| Works with any test framework | pytest, Twister, ptest, oeqa, JUnit-emitting commands, but only inside a HIL Lab run | No import of results produced elsewhere |
| Measurements with limits, ROM/RAM, equipment | Built in | Allure has nothing similar |

### The publishing bug

`ReportBuilder.build_test` and `build_run` (`src/hillab/report/generate.py`) link attachments,
traces and `repro.sh` with `os.path.relpath(attempt_dir, out/"tests")`. With the default
layout that is `../../results/...`, outside `<home>/report`. `docs/operating.md` tells operators
to serve `<home>/report` with a static file server and set `report.url`; done that way, every
log and attachment link returns 404. Uploading the folder as a CI artifact or to Pages fails the
same way. This contradicts the report's main promise (works from disk or as a CI artifact). Fix
it before anything else.

## Plan

Milestones in priority order. Each is a thin slice that ends with the user's review, as in
Phase 4. All report work follows DESIGN.md: status colours only for statuses, aisle yellow only
for navigation, focus and selection, light and dark from the system, offline, no framework (the
small inline scripts the report already uses are fine).

### R1. A portable report (fixes the bug)

- `hil report` copies the attempt files it links (console log, attachments, traces, repro
  script) into `<out>/files/<run>/<job>/<attempt>/` and links there. Only the attempts the
  pages show: the latest attempt and earlier attempts of each series' newest run, and the
  run-page traces. Copies are incremental (skip when size and mtime match), so `report.auto`
  stays cheap.
- `--project P` builds a report of one project's runs only, for publishing beyond the
  operators. Without it the report keeps showing everything, as documented.
- Check that the secret redaction already applied to logs covers every copied file. Say in the
  docs that a published report is public, as Golioth learned.
- A test opens the generated folder after moving it elsewhere and checks that every relative
  link resolves.
- Docs: a "Publish the report" section (static server, CI artifact, GitHub Pages), with the
  GitHub Actions steps to fetch a report from the coordinator. That needs R1b.
- R1b (decided: the coordinator serves it): the coordinator serves the report at `/report` on
  its TCP listener, behind the `read` scope, and only to tokens that may read every project
  (the report is unfiltered). When it does, `report.url` defaults to the coordinator's public
  URL plus `/report`, so statuses, PR comments, chat and the dashboard link there with no extra
  setup. The report is built on the coordinator already (`report.auto`), so this is a static
  route over `<home>/report`, not a new renderer. `hil report --url ... --project P --out DIR`
  also downloads a one-project report into a CI job, for teams that publish to Pages.

Done when: the folder works opened from disk, served alone, and uploaded as an Actions artifact
or to Pages, with every log link working.

### R2. An overview page

A new landing page answering "how is it going" across runs, as Allure's summary does, built
from the index. It replaces the runs list as `index.html` (decided). The runs list moves to
`runs.html` beside the existing `runs/` folder, and "Runs" stays in the header. Nothing outside
the report breaks: statuses, PR comments, chat and the dashboard all link to
`runs/<run>.html`, never to `index.html` (`integrations/publish.py`, the dashboard's
`app.js`). The overview has:

- The newest run per project and branch, with its outcome and counts.
- Status counts over the last `report.history` runs as stacked bars per run (passed, failed,
  broken, skipped, each with its status colour and a legend that pairs glyph and word), with
  `main` and other refs kept apart (default: watched branches; a ref switch for the rest).
- Failures by cause across the window: diagnosis codes ranked by count, with a sparkline each
  and their known-issue links. This is Allure's categories page, using diagnoses instead of regex.
- Newly failing (passed last time, fails now), most flaky, and stations that went suspect or
  quarantined in the window.
- Runs index: filter by project, ref and event.

The charts are the core of R2, since they are most of what Allure's front page is. Each one is
inline SVG drawn at build time, needs no network, has a data table under it or a fold that
gives the same numbers, and pairs every status colour with its glyph and word. Use the
`dataviz` skill for form and colour, inside DESIGN.md's tokens:

- **Status of the newest run**: a single stacked bar or a donut of passed, failed, broken and
  skipped, with the count beside each. This is Allure's summary pie.
- **Status trend**: counts per run over the window, stacked, with `main` and other refs kept
  apart. This is Allure's history trend.
- **Duration trend**: total and median job duration per run; **duration distribution**: a
  histogram of job durations in the newest run, with the slowest named.
- **Retries and flaky trend**: per run, jobs that needed a retry, jobs that passed only on a
  retry, and flaky jobs.
- **Causes trend**: the top diagnosis codes per run, as small multiples, not one tangled chart.
- **Severity and owner**: failing and broken jobs by `severity` label and by `owner`, as bars.

The run page gets the status bar and the duration distribution of its own jobs.

### R3. Finding a test among hundreds

- Tests page grouped as a tree: project, plan, test, then each variant and target (the board)
  as rows. Group counts by status. This replaces Golioth's parent-suite plugin with no test-side
  code.
- Filter chips for status, flaky, muted and owner/severity labels, plus a text search, as one
  small inline script over data in the page. The page reads fine without the script.
- An alternative grouping by target (board), for "what's wrong on the ESP32-C3".
- Check that a page with 1,000 series stays under a size budget (say 1.5 MB) and renders fast.

### R4. Case-level history

The gap that matters most for pytest and Twister users: `smoke-pytest` with 50 tests is one job,
and its tests have no history of their own.

- A case page per case path inside a series: status strip, pass rate, flaky count, duration
  chart, last messages, and the attempts that ran it. The index already has `case` with an
  index on `path` (decision 0024); `records.history` needs a case query to match.
- The test page's Cases table links each leaf to its page and shows its own history strip.
- `hil history <test> --case <path>` and the API's `/tests` take the same filter, so the CLI,
  API, MCP and report agree, as they do for jobs.
- A cap on case pages per series (the failing, flaky and recently changed ones first) if the
  numbers blow up; measure on a 500-case Twister run first.

### R5. Evidence inline

- The console log inline on the test page and on case pages: the last 200 lines, escaped, in
  a collapsed block, with a link to the whole file (copied by R1). For cases, the slice of the
  log between the case's start and end where the runner records them.
- Image attachments (PNG, JPEG, SVG as `<img>`) shown inline; text attachments under 64 KiB
  shown in a collapsed `<pre>`; anything else stays a link.
- Phases and subtests as an indented tree with durations instead of the flat table, once R3
  shows how much nesting real plans have.

### R6. Environment and executor

- Run page: a "Built and ran with" card from the run's provenance (commit, dirty, toolchain,
  west lock, SDK environments, tools, builder) and the stations and agents its jobs used.
- `hil submit` records the CI job that submitted the run: GitHub
  (`GITHUB_SERVER_URL/GITHUB_REPOSITORY/actions/runs/GITHUB_RUN_ID`), GitLab (`CI_JOB_URL`),
  and a generic `HILLAB_CI_URL`. The field is added to the run record (record format docs and
  schema updated), shown on the run page and the overview, and included in PR comments.

### R7. Results from outside HIL Lab: `hil import junit` (decided)

Teams like Golioth already have a CI matrix with their own runners and pytest plugins. Today
their only way in is to move test execution into HIL Lab. `hil import junit` gives them one,
under decision 0019's allowance for importers that turn out to be useful.

- `hil import junit FILE... --plan P --target T [--variant V] [--label k=v]` reads JUnit XML
  into a run, locally or on a coordinator with `--url`. From CI it takes the commit, ref and
  CI job link from the environment, as `hil submit` will after R6. Each matrix job imports its
  own file into the same run with `--run-key`, a key the jobs share, such as the workflow run
  id. That replaces Golioth's `merge_reports` job. The run's gates are judged when the run is
  closed, either by `hil import junit --close` or after an idle timeout.
- Each `<testsuite>` becomes a job and each `<testcase>` a case, reusing
  `runners/caseutil.parse_junit`, which the `command` runner already uses. `<failure>` maps
  to `failed`, `<skipped>` to `skipped`, and `<error>` to `broken` with the diagnosis
  `imported_error`. The `<system-out>`, `<system-err>` and attachment paths a file names (the
  pytest-junit and Jenkins conventions) are copied in as attachments.
- Imported runs are marked `trigger: import` and say so in the report: no station, no lab
  diagnosis, and a `broken` result there is only as good as the framework's error/failure
  split. They feed history, flaky detection (same commit, case by case), the overview and case
  pages like any other run. They never count toward station health.
- Docs: a guide, "Bring results from your CI", with the GitHub Actions matrix as its example,
  and a section in the concept-mapping page on moving from Allure.

Merging results trees from many `hil run` homes (option B) is dropped unless a user asks for it.
An Allure-results exporter or importer also stays out unless a user asks.

## Core or plug-in

Everything in this plan is core under decision 0020. `report` and `records` are core, and so
are the API's runs, records and history routes, tokens with scopes, and `submit`. Nothing here
needs auth, secrets, a forge or workers, and a lab with no plug-ins installed gets all of it.
That matches the product: the report is where `failed` and `broken` become visible, so it
can't be an extra.

| Piece | Where | Why |
| --- | --- | --- |
| R1 portable report, `--project` | core (`report`) | The report is core |
| R1b `/report` route, `hil report --url` | core (API, CLI) | A static route behind the core `read` scope; per-project token limits are core too |
| R2–R5 overview, test tree, case pages, inline evidence | core (`report`, `records.history`) | Report pages and the shared history layer the CLI, API and MCP use |
| R6 provenance card, CI job link on the run | core (`records`, `submit`) | A field on the run record, set by `submit` |
| R6 CI link in PR comments and chat | plug-in (forge, chat), as today | Those plug-ins read the new field; core does not depend on them |
| R7 `hil import junit`, its API route | core (`records`, CLI, API) | A way to start a run, like `submit` |
| Login-based access to `/report` (OIDC sessions, project roles) | plug-in (auth), with no new work | The auth plug-in already decides who a request is; the route just asks |

Two constraints follow. First, the `import-linter` contract and the `HILLAB_PLUGINS=none` suite
must pass for every milestone. Second, the dashboard plug-in may link to the new pages, but no
core page may depend on the dashboard.

## Order and size

R1 first (a bug, and every other milestone's links depend on it), then R4 and R3 (what a
pytest-heavy team hits first), then R2, R5, R6. R7 is decided separately and can run in
parallel with R2 once decided. Rough size: R1 and R6 small, R3 and R5 medium, R2 and R4 medium
to large, R7 medium.

## Not in scope

- Allure's results format, its Java generator, TestOps, manual test cases.
- Allure's look (DESIGN.md already rules out its violet buttons).
- A live web UI for the report. The dashboard is the live view; this plan keeps the report
  static.

## Decisions (2026-12-21)

1. R7: `hil import junit`. Merging results trees is dropped.
2. R1b: the coordinator serves the static report at `/report`.
3. R2: the overview replaces the runs list as the landing page; the runs list moves to
   `runs.html`.
4. All of it is core, as the table above sets out.
5. The dashboard stays the live lab view. History, case pages and charts go in the static
   report only; the dashboard links to them.

## Carried into wave 2

- The dashboard's top bar gets a **Report** link to `/report`, shown only when the coordinator
  serves the report and the caller may open it.
- Wide report tables (Size, Failures by cause) are cut at the card's edge on a phone.
- The run page's counts card shows red and blue status tags at a count of 0.
- An imported run shows "Failures by cause" with only "failed: no diagnosis"; say something
  useful there or leave the section out.

## Follow-ups after wave 2

Done in the follow-ups PR, after a real-CI trial (hillab-demo's `ci-results.yml`: a three-runner
pytest matrix importing into one run with `--run-key`, closed by a last job) found the first gap:

- **Mutes for imported runs.** `hil import junit --known-issues FILE` reads a `known_issues:`
  list (a plan file works) and sends it with each job; a matching failure is `muted` and the
  closed run's gate counts it neither way, as for a native run. Without it a known flaky test
  failed every imported run's gate.
- **A report cookie for token users.** `POST /report/session` (bearer header only) gives a token
  that may read every project a 15-minute, opaque, HttpOnly, SameSite=Strict cookie on
  `Path=/report`, checked against the token on every request; the dashboard's Report tab fetches
  it first. `/report.tar.gz` stays bearer-only.
- **A failing engine in its own words.** A sandbox whose `podman info` fails is
  `sandbox_engine_failed` with the engine's error and a user-namespace hint, no longer "runs as
  root" (homelab hit this after a reboot: AppArmor's `kernel.apparmor_restrict_unprivileged_userns`).
- **Report polish:** keyboard readout on every line chart (one readout script), one chart-title
  style, a table for "Flaky rate by week", one `tests/helpers/records.py`, the duration
  histogram falls back to the newest run with 3 or more timed jobs, docs/operating.md lists the
  Equipment page, "native" reworded (jobs that ran under emulation are left out; imported runs
  count), and tables show a case message's first line.

Still open:

- The overview's Stations card counts every `suspect`, including those an agent's disconnect
  caused (after a coordinator restart every station of every agent shows up). Decide whether an
  agent going away should count there, or be shown apart.

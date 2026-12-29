---
description: Keep running hardware tests in your own CI, and import their JUnit files for history, flaky test detection, reports and a gate.
title: Bring hardware test results from your CI
---

# Bring results from your CI

Maybe your CI already runs the hardware tests: a GitHub Actions or GitLab matrix with one job
per board, on runners wired to the boards, and pytest or Twister writing JUnit XML. You can
keep all of that: HIL Lab doesn't run the tests. Each job runs `hil import junit` (`hil` is an
alias for `hillab`) on its JUnit file, and the results go into HIL Lab, where they get:

- history per test, board and variant, with pass rates and durations ([history](history.md))
- flaky detection, test by test and case by case, on the same commit ([flaky tests](flaky-tests.md))
- the static report and the live dashboard
- a gate, so one CI step can pass or fail on all the boards' results together

<figure class="diagram">
--8<-- "docs/diagrams/import-results.html"
</figure>

## Before you start

The results go into a HIL Lab home: a coordinator's, over its API, or one on the machine that
runs the command.

- **On a coordinator**, the usual case for CI. Pass its address with `--url` or `HILLAB_URL`.
  [Your bench in CI](bench-in-ci.md) and [deploying a coordinator](deploying.md) set one up.
  For imports alone it needs no stations and no entry for the repo in its config. You need a
  token with the `submit` scope, limited to the project:

  ```sh
  hil token create ci-import --scope submit --project fw
  ```

  Store it in your CI's secrets as `HILLAB_TOKEN`. If you also want `hil submit` to run tests on
  the coordinator's own stations, give the same token the `read` scope too
  ([running from your CI](ci-submit.md)).
- **In a local home.** Without `--url`, the command writes into `$HILLAB_HOME` (or the
  default home), through its daemon if one is running. The history lives in that home, so this
  is only worth doing on a machine that keeps it between jobs.

## Import one file

```sh
hil import junit results.xml --plan fw --target nrf52840dk
```

- `--plan` names the plan the results go under. Imported results share a history with the runs
  HIL Lab ran itself under the same plan name. Any name will do, and you don't need a plan file.
- `--target` is the board or target the tests ran on.
- `--variant` says how they ran. It defaults to `ci`.
- `--test` sets the test id. Without it, each `<testsuite>`'s name is the test id, so pytest's
  default suite name gives you a test called `pytest`. Set `junit_suite_name` in pytest's config
  or pass `--test smoke` to get a better one.
- `--label owner=radio` puts a label on every job, as a plan's `owner:` and `severity:` do.

The repo, ref and commit come from the CI job's variables in GitHub Actions and GitLab CI, as
with `hil submit`. Anywhere else they come from the git checkout in the current directory, or
you pass `--repo`, `--ref` and `--commit`. The event is `pr` for a pull or merge request ref,
`push` for a branch or tag, and `manual` without a ref. `--event` overrides it. The run links
back to the CI job the same way a submitted run does
([link back to the CI job](ci-submit.md#link-back-to-the-ci-job)).

Without `--run-key`, that file is the whole run. The run is closed and its gate judged as soon
as the file is in, and the command exits with the result.

## One run for the whole matrix

Jobs that pass the same `--run-key` import into one run. Use something every job in a workflow
run shares and that changes when you re-run it, such as the workflow's run id and attempt. A
run stays open until a last step closes it:

```sh
hil import junit --plan fw --run-key "$KEY" --close
```

That step needs no file. It judges the run's gate and exits with the run's outcome, so the CI
step passes or fails on every board's results at once.

If nothing closes a run, the coordinator closes it once no file has come for two hours
(`imports.close_after` in [`config.yaml`](config-format.md#imports)). A local home without a
daemon has no timer, so close local runs with `--close`.

A run holds one commit. It takes each test, variant and target once: a second file for the same
board is refused, and so is a file from another commit. Re-running a workflow gives it a new
attempt number, so it gets a new key and a new run.

### GitHub Actions

One job per board on self-hosted runners, each importing its own file, and a last job that
closes the run. The import steps run even when the tests fail (`!cancelled()`), so failures
get recorded too.

```yaml
name: hardware
on:
  push:
    branches: [main]
  pull_request:

env:
  HILLAB_URL: ${{ vars.HILLAB_URL }}
  HILLAB_TOKEN: ${{ secrets.HILLAB_TOKEN }}
  RUN_KEY: gh-${{ github.run_id }}-${{ github.run_attempt }}

jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        board: [esp32c3_devkitm, nrf52840dk, frdm_mcxa153]
    runs-on: [self-hosted, "${{ matrix.board }}"]
    steps:
      - uses: actions/checkout@v4
      - run: pytest tests --junitxml=results.xml -o junit_logging=all
        env:
          BOARD: ${{ matrix.board }}  # however your tests pick their board
      - uses: astral-sh/setup-uv@v5
        if: ${{ !cancelled() }}
      - name: Import into HIL Lab
        if: ${{ !cancelled() }}
        run: >
          uvx --from hillab hil import junit results.xml
          --plan fw --target ${{ matrix.board }} --run-key "$RUN_KEY"

  results:
    needs: test
    if: ${{ !cancelled() }}
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@v5
      - run: uvx --from hillab hil import junit --plan fw --run-key "$RUN_KEY" --close
```

The `results` job fails when a test failed on any board, and passes when the run passed. It
also prints a link to the run on the coordinator.

### GitLab CI

```yaml
variables:
  RUN_KEY: gitlab-$CI_PIPELINE_ID

stages: [test, results]

hardware:
  stage: test
  parallel:
    matrix:
      - BOARD: [esp32c3_devkitm, nrf52840dk]
  tags: [$BOARD]
  script:
    - pytest tests --junitxml=results.xml -o junit_logging=all
  after_script:
    - uvx --from hillab hil import junit results.xml --plan fw --target "$BOARD" --run-key "$RUN_KEY"

results:
  stage: results
  when: always
  script:
    - uvx --from hillab hil import junit --plan fw --run-key "$RUN_KEY" --close
```

Set `HILLAB_URL` and `HILLAB_TOKEN` as CI/CD variables, the token masked. A retried pipeline
gets a new id, so it gets a new run.

## Mute known failures

A test that fails for a reason you already know about fails every imported run's gate until
someone fixes it. Pass `--known-issues FILE` to mute it. The command reads the file's
`known_issues:` list, in the same format as a plan's ([known issues](plan-format.md#known_issues)),
so your plan file works, and so does a small file of its own:

```yaml
known_issues:
  - test: pytest::tests.test_board.test_wifi   # a test id, test::case, or a glob of either
    issue: https://github.com/acme/fw/issues/42
    owner: radio
    expires: 2027-01-15         # the last day it mutes; at most 90 days ahead
    match: "no AP"              # optional: only failures whose message contains this
    target: nrf52840dk          # optional, as is variant (globs)
```

```sh
hil import junit results.xml --plan fw --target nrf52840dk --run-key "$KEY" \
  --known-issues known-issues.yaml
```

The test id is the one the job gets: the suite's name, or `--test`. A case is named
`classname.name`, as in [How a JUnit file maps](#how-a-junit-file-maps), with the names of any
nested suites in front (`group/classname.name`). With `test::case`, every failing case of the job
must match, so another failure in the same suite still counts. An imported job ran on no
station, so an entry with `station:` never mutes one.

A muted job is still recorded `failed`, with the issue next to it, and the command prints it
as `failed   test:pytest:ci:nrf52840dk (muted: https://...)`. The run's gate counts it neither
way and lists it. Only `failed` is muted: a `broken` job (an `<error>`) still counts. Mutes are
decided as each file is imported, so pass the flag to the jobs that import files; the step
that only closes the run doesn't need it.

The command checks the entries before it sends anything. It refuses a file with more than 200
entries, and an entry without an owner or one that expires more than 90 days ahead, naming the
file and line. An expired entry mutes nothing, and the command warns about it.

## How a JUnit file maps

| JUnit | HIL Lab |
| --- | --- |
| `<testsuite>` (top level) | A job: its test id is the suite's name (or `--test`), on `--target` and `--variant` |
| `<testsuite>` inside another | A group of cases within the job |
| `<testcase>` | A case, named `classname.name` |
| No child element | `passed` |
| `<failure>` | `failed`. Its message and text become the case's message |
| `<error>` | `broken`, with the diagnosis `imported_error` |
| `<skipped>` | `skipped` |
| `<system-out>`, `<system-err>` | Attachments, on the case or on the job |
| `[[ATTACHMENT\|path]]` in the output, or an `attachment` property | The file is copied in as an attachment of its case |

A job is `broken` if any of its cases is, else `failed` if any failed, else `passed`. A job
whose cases were all skipped is `skipped`. Twister's report, pytest's `--junitxml`, and other
tools that write the same format all work.

Attachment paths are looked up next to the XML file, then under the current directory. A path
that leads outside the current directory is refused with a warning, so a file can't pull in
`/etc/passwd`. Use `--dir` to name another directory. Each attachment can be up to 4 MiB and a
suite's files 12 MiB in all; output longer than 1 MiB keeps its end. Anything left out is
listed as a warning. If the coordinator sits behind a proxy that limits request size, let
`/imports/junit` through with 24 MiB ([exposing the API](deploying.md#exposing-the-whole-api)).

## What's different about an imported run

An imported run is marked `imported` in the report and on the dashboard, and its run page says
where the results came from. HIL Lab only knows what the file says, so:

- **No station and no lab diagnosis.** HIL Lab didn't watch the board, so a flash that failed
  or a console that went silent is whatever your test framework made of it. Instead of
  "Failures by cause", the report's run page has "Failures by message": the cases that failed
  or broke, grouped by status and by the first line of the message the file gave them.
- **`broken` is the framework's `<error>`.** In runs HIL Lab ran itself, `broken` means the lab
  failed. Here it means the test framework reported an error, not a failure: in pytest, an
  exception in a fixture rather than in the test. It is only as reliable as the framework's
  split. A run with a `broken` job and no failure is `incomplete`, as in any other run.
- **No retries.** Each job has one attempt. Retry in your CI if you need to; a re-run with a
  new key is a new run, and the two count as evidence for flaky detection when they're on the
  same commit.
- **No effect on station health.** Imported results never count toward a station's or a piece
  of equipment's health, and `hil repro` refuses to rerun an imported job.
- **One gate over every job.** The plan file isn't read, so a plan's gates and measurements
  don't apply, and its `known_issues:` apply only when you pass them with `--known-issues`
  ([mute known failures](#mute-known-failures)). The run passes if no job failed or broke,
  muted failures aside. On a branch push, failures are still marked new or persistent against
  the branch's last imported run.
- **Nothing is published.** The coordinator posts no commit status, PR comment or chat message
  for an imported run. Your CI already reports on the commit, and the closing step's exit code
  is the gate.

Flaky detection works as for any other run. An imported job is flaky when the same test,
variant and target passed and failed on the same commit within the window, and each case is
judged the same way, so `flaky_cases` names the test cases that flip.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The import worked and the run is still open, or the run was closed and passed |
| `1` | The run was closed and failed |
| `2` | Nothing was imported: a file that isn't JUnit XML, a usage error, or a refusal (no token, a token without `submit`, a closed run, a board that's already in the run) |
| `3` | The run was closed and is incomplete: a job is `broken` and none failed |
| `4` | The coordinator couldn't be reached |

## Moving from Allure

If you merge Allure results from a CI matrix today, [moving from
Allure](concept-mapping.md#moving-from-allure) says what carries over.

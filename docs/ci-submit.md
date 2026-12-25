# Running from your CI

If you already build and test in GitHub Actions, GitLab CI or Jenkins, keep that setup and add
one step that runs `hil submit` (`hil` is an alias for `hillab`). It hands the hardware tests to a
HIL Lab coordinator, follows the run, and exits with the result, so your CI job passes or fails with
the hardware tests.

```sh
HILLAB_TOKEN=hlt_... hil submit --url https://ci.example.com
```

The coordinator fetches the commit itself and runs the plan on its own stations. Your CI runner
needs no boards, toolchains or checkout.

## Before you start

You need three things:

1. The repo listed under `repos` in the coordinator's `config.yaml`. The coordinator runs the
   plan its config names for that repo.
2. A token with the `submit` and `read` scopes. `submit` starts the run and `read` lets the
   command follow it. Limit the token to the project:

   ```sh
   hil token create gh-actions --scope submit --scope read --project fw-app
   ```

   Store it in your CI's secrets as `HILLAB_TOKEN`. When you run `hil submit` from a laptop,
   you can use a session from `hil login` instead, if your role is `developer` or higher.
3. The coordinator's address. Pass it with `--url` or set `HILLAB_URL`. If the coordinator is
   reachable over the internet, put it behind TLS
   ([HTTPS and webhooks](deploying.md#https-and-webhooks)), and read what a
   [public API](deploying.md#exposing-the-whole-api) exposes.

## GitHub Actions

Copy [`examples/ci/github-actions.yml`](https://github.com/hillab-dev/hillab/blob/main/examples/ci/github-actions.yml)
to `.github/workflows/hil.yml` in your repo. Then, in the repo's settings, add a variable named
`HILLAB_URL` and a secret named `HILLAB_TOKEN`.

=== "uv"

    ```yaml
    name: hil
    on:
      push:
        branches: [main]
    jobs:
      hil:
        runs-on: ubuntu-latest
        timeout-minutes: 90
        steps:
          - uses: astral-sh/setup-uv@v5
          - run: uvx hillab submit --timeout 60m
            env:
              HILLAB_URL: ${{ vars.HILLAB_URL }}
              HILLAB_TOKEN: ${{ secrets.HILLAB_TOKEN }}
    ```

=== "pip"

    ```yaml
    name: hil
    on:
      push:
        branches: [main]
    jobs:
      hil:
        runs-on: ubuntu-latest
        timeout-minutes: 90
        steps:
          - uses: actions/setup-python@v5
            with:
              python-version: "3.12"
          - run: pip install hillab
          - run: hil submit --timeout 60m
            env:
              HILLAB_URL: ${{ vars.HILLAB_URL }}
              HILLAB_TOKEN: ${{ secrets.HILLAB_TOKEN }}
    ```

To run the same HIL Lab version every time, pin it: `uvx hillab@0.22.0 submit`, or
`pip install hillab==0.22.0`. Use the version your coordinator runs.

The job doesn't check out the code. `hil submit` reads the repo, ref and commit from the
variables GitHub Actions sets, and the coordinator fetches the commit.

Run this workflow on pushes to your own branches. Don't use it for pull requests. In a
`pull_request` workflow, `GITHUB_SHA` is a merge commit the coordinator can't fetch, and
workflows for fork PRs don't get the token anyway. To test pull requests, let the coordinator
watch the repo itself with `pull_requests: true`. It then decides each PR's trust from the
forge, and a fork's PR waits for a maintainer's approval.

## GitLab CI

Copy [`examples/ci/gitlab-ci.yml`](https://github.com/hillab-dev/hillab/blob/main/examples/ci/gitlab-ci.yml)
into your repo's `.gitlab-ci.yml`. Then, under **Settings > CI/CD > Variables**, add `HILLAB_URL`
and a masked `HILLAB_TOKEN`. The coordinator's `config.yaml` must list the repo by its GitLab URL,
the one in `CI_PROJECT_URL`.

```yaml title="examples/ci/gitlab-ci.yml"
--8<-- "examples/ci/gitlab-ci.yml"
```

The job runs on pushes to the default branch and when you start a pipeline by hand. It sets
`GIT_STRATEGY: none`, because the coordinator fetches the commit, and passes the repo, branch and
commit from GitLab's own variables. Releases before 0.19.0 need those three flags. Later ones read
the same variables by themselves, so `uvx hillab submit --timeout 60m` is enough. With a checkout,
an earlier release can work without the flags too, but GitLab puts a job token in the checkout's `origin` URL.
The flags keep that token out of the request.

The JUnit report shows each test case in the pipeline's **Tests** tab, and `when: always` keeps it
when the hardware tests fail.

Not yet verified on GitLab itself. The job's command ran in the same image with GitLab's
variables set by hand, against a real coordinator: with 0.18.1 and the flags, and with a build
that reads the variables. Both runs passed and wrote the report. Merge request pipelines are not
covered either. As with GitHub, let the coordinator watch the repo with `pull_requests: true` to
test merge requests.

## Other CI systems

Outside GitHub Actions and GitLab CI, `hil submit` reads the git checkout in the current directory: the URL
of `origin`, the current branch and `HEAD`. Any CI job that has a checkout, uv or Python, and the
token can run it:

=== "uv"

    ```sh
    uvx hillab submit --url "$HILLAB_URL" --timeout 60m
    ```

=== "pip"

    ```sh
    pip install hillab
    hil submit --url "$HILLAB_URL" --timeout 60m
    ```

If the project [pins HIL Lab](install.md#pin-hil-lab-in-your-project) in its own
`pyproject.toml`, use `uv run hil submit` instead, so CI runs the pinned version.

The job fails when the command exits with anything other than 0. The exit codes are listed
[below](#exit-codes).

## Test results in your CI

Many CI systems show test results they read from JUnit XML. `--junit PATH` writes the finished
run's results there, fetched from the coordinator:

```sh
hil submit --url "$HILLAB_URL" --timeout 60m --junit results/hil.xml
```

The file is written whatever the run's result, so the CI job can collect it from a failed run
too. If it can't be fetched, for example from a coordinator older than this option, the command
prints a warning and still exits with the run's result. `--junit` needs the command to wait, so
it can't be used with `--no-wait`.

In GitLab CI, collect it even when the job fails:

```yaml
hil:
  script:
    - uvx hillab submit --url "$HILLAB_URL" --timeout 60m --junit results/hil.xml
  artifacts:
    when: always
    reports:
      junit: results/hil.xml
```

In Jenkins, the `junit` step reads the same file: `junit 'results/hil.xml'`.

The gates still decide whether a run passed. The JUnit file is for showing results where your
CI shows them.

### Exporting a run as JUnit XML {#junit}

`hil report --format junit` writes one run as `junit-<run-id>.xml`, in `<home>/report/junit`
or in the directory you give with `--out`. On the coordinator it exports the newest run unless
you name one with `--run`:

```sh
hil report --format junit --run r_01JF... --out results/
```

From another machine, `--url` fetches the file from the coordinator. It needs `--run` and a
token with the `read` scope in `HILLAB_TOKEN`, or a session from `hil login`. Use it to export
a run later, or one started some other way:

```sh
hil report --format junit --url "$HILLAB_URL" --run r_01JF... --out results/
```

A CI job that runs `hil run` on the bench host itself can export the run the same way. In
GitLab:

```yaml
hil:
  tags: [bench]
  script:
    - hil run --event push
  after_script:
    - hil report --format junit --out results/
  artifacts:
    when: always
    reports:
      junit: results/junit-*.xml
```

Each test job becomes a `<testsuite>`, and each of its cases a `<testcase>`. The cases come from
the job's last attempt. HIL Lab's results map onto JUnit like this:

| Result | JUnit |
| --- | --- |
| `passed` | A plain `<testcase>` |
| `failed` | `<failure>` with the case's message. A failure that a plan's `known_issues:` entry mutes is still a `<failure>`, and its message names the issue |
| `broken` | `<error>`. Its `type` is the diagnosis code, such as `flash_failed`, and its text lists the attempt's diagnoses |
| `skipped` | `<skipped>` with the reason |
| Still queued or running | `<skipped>`, saying the job didn't finish |

`suspect`, `quarantined` and `drained` are station states, not results, so they don't appear.
A job that a failing board spoiled is `broken`, which is an `<error>`. A job that failed outside
its cases, in a fixture or while booting, gets one more `<testcase>` named after the test, so
the counts match the job's result. Builds are left out. When a build fails, its tests are
`skipped` and say why. Each suite's `<properties>` carry the run and job ids, the station, the
commit, the number of attempts, and whether the job was flaky or muted.

## Publish the report {#publish-the-report}

By default, the coordinator rebuilds its HTML report after every run, with each test's
history, logs and attachments. A workflow can download one project's report and publish it with
GitHub Pages for people who can't reach the coordinator. The workflow needs a token with the `read` scope,
limited to the project:

```sh
hil token create gh-pages --scope read --project fw-app
```

Store it as the secret `HILLAB_REPORT_TOKEN`, and under **Settings > Pages** choose
**GitHub Actions** as the source. This job runs after the `hil` job, whether it passed or not:

```yaml
  report:
    needs: hil
    if: ${{ always() }}
    runs-on: ubuntu-latest
    permissions:
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{ steps.deploy.outputs.page_url }}
    steps:
      - uses: astral-sh/setup-uv@v5
      - run: uvx hillab report --url "$HILLAB_URL" --project fw-app --out site
        env:
          HILLAB_URL: ${{ vars.HILLAB_URL }}
          HILLAB_TOKEN: ${{ secrets.HILLAB_REPORT_TOKEN }}
      - uses: actions/upload-pages-artifact@v3
        with:
          path: site
      - id: deploy
        uses: actions/deploy-pages@v4
```

Anything on GitHub Pages is public unless your plan offers private Pages, and the report
includes your tests' logs ([publishing the report](operating.md#publish-the-report)). To keep it
inside GitHub instead, replace the last two steps with `actions/upload-artifact` and
`path: site`: the artifact is a zip that opens from disk.

## Choosing what to run

With no options, `hil submit` submits the commit the CI job is building:

| Where | Repo | Ref | Commit |
| --- | --- | --- | --- |
| GitHub Actions | `GITHUB_SERVER_URL` and `GITHUB_REPOSITORY` | `GITHUB_REF` | `GITHUB_SHA` |
| Anywhere else | `origin`'s URL | The current branch | `HEAD` |

`--repo`, `--ref` and `--commit` override these. If `--repo` names a different repo, nothing is
taken from the environment. Give `--ref` or `--commit` as well, or the coordinator runs the
head of that repo's default branch.

To run part of the plan, use `--test`, `--variant`, `--only`, `--target` and `--builds-only`.
They work as they do for `hil run`. A narrowed run is partial, so it posts no commit status
of its own.

## Link back to the CI job

The run records the CI job that submitted it. Its page in the report, the dashboard's list of
runs, the PR comment and failure messages in chat all link back to that job, so you can get
from a red hardware result to the pipeline that started it.

| Where | The link |
| --- | --- |
| GitHub Actions | The workflow run: `GITHUB_SERVER_URL/GITHUB_REPOSITORY/actions/runs/GITHUB_RUN_ID`, with `/attempts/N` added for a re-run |
| GitLab CI | The job: `CI_JOB_URL` |
| Anywhere | `HILLAB_CI_URL`, if set. It wins over the two above |

On other CI systems, set `HILLAB_CI_URL` to the job's page. In Jenkins, that's `BUILD_URL`:

```sh
HILLAB_CI_URL="$BUILD_URL" hil submit --url "$HILLAB_URL" --timeout 60m
```

The link must be an `http` or `https` URL with no spaces, quotes, angle brackets, parentheses,
backticks or pipes. If it isn't, `hil submit` prints a warning and submits the run without it.
An older coordinator doesn't record the link, and the run still goes ahead.

## What the coordinator decides

Some things are always up to the coordinator, whatever the caller asks for.

The coordinator decides whether the commit is trusted. A commit on one of the repo's branches
or tags is trusted. Any other commit, such as the head of a pull request from a fork, is
untrusted. It waits for a maintainer's approval just as a fork PR does, and the command exits
with 4. A token can't make fork code trusted.

The run is recorded with event `submit`, as submitted by the token or person that called it.

`--plan` must name the plan the coordinator's config names for the repo. Any other plan is
refused.

## Waiting and exit codes

The command prints the run's id and URL, then streams its progress until the run finishes: jobs
starting, passing and failing, then the gates.

### Exit codes

| Exit code | Meaning |
| --- | --- |
| 0 | The run passed. |
| 1 | The run failed: a test or a gate failed. |
| 2 | The run ended in `error` (for example, the commit couldn't be fetched or the plan is invalid). Also used for usage errors: no credentials, a token without the needed scope, or a repo the coordinator doesn't have. |
| 3 | The run is `incomplete`: the only failures were the lab's, so it proves nothing either way. |
| 4 | No result yet: `--timeout` ran out, the coordinator couldn't be reached, or the run waits for approval. |

These are the codes `hil run` uses too, with 4 added for a run still going.

`--timeout 60m` stops waiting after an hour, but the run itself carries on. If the coordinator is
unreachable for a minute while the command waits, it also exits with 4.

`--no-wait` prints the run and exits with 0 straight away.

`--json` prints one envelope at the end, with schema `hillab.cli.submit/1`. It holds the run's
id, URL, outcome, exit code and the run's record, and the CI job's link as `ci_url` when there
is one. With `--junit`, it also holds the file's path as `junit`, or why it couldn't be written
as `junit_error`.

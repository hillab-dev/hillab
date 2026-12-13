# Running hardware tests from another CI (`jigworks submit`)

Your project may already build and test in GitHub Actions, GitLab CI or Jenkins. `jigworks
submit` lets such a job hand the hardware tests to a Jigworks coordinator and wait for them.
The coordinator fetches the commit itself, runs the plan on its stations, and the command exits
with the gate's result, so the CI job passes or fails with it.

```sh
JIGWORKS_TOKEN=jwt_... jigworks submit --url https://ci.example.com
```

## What you need

- **The repo on the coordinator.** It must be one of the coordinator's repos (`config.yaml:
  repos`). The coordinator runs the plan its config names for that repo.
- **A token** with the `submit` and `read` scopes: `submit` starts the run, `read` follows it.
  Limit it to the project:

  ```sh
  jigworks token create gh-actions -s submit -s read --project fw-app
  ```

  Put it in the CI's secrets as `JIGWORKS_TOKEN`. On a laptop, a session from `jigworks login`
  works too, if your role is `developer` or more.
- **The coordinator's address**, by `--url` or `JIGWORKS_URL`. Over the internet, put it behind
  TLS (see [Security](security.md)).

## What it submits

With no options, the command submits the commit the CI job is building:

- **In GitHub Actions:** the repo from `GITHUB_SERVER_URL` and `GITHUB_REPOSITORY`, the ref from
  `GITHUB_REF` and the commit from `GITHUB_SHA`. The job doesn't need a checkout.
- **Elsewhere:** the git checkout in the current directory: `origin`'s URL, the current branch
  and `HEAD`.

`--repo`, `--ref` and `--commit` override them. With `--repo` naming another repo, nothing is
taken from the environment: give `--ref` or `--commit` too, or the coordinator runs the head of
the repo's default branch.

`--test`, `--variant`, `--only`, `--target` and `--builds-only` narrow the run, as for
`jigworks run`. A narrowed run is partial: it posts no commit status of its own.

## What it can't choose

The coordinator decides, never the caller:

- **Trust.** A commit on one of the repo's branches or tags is trusted. Any other commit (a fork's
  pull request head, say) is untrusted: it waits for a maintainer's approval as a fork PR does,
  and the command exits 2. A token can't make fork code trusted.
- **The event and trigger.** The run is recorded as submitted by the token (or person), with
  event `submit` (`manual` until the coordinator's plans know the `submit` event).
- **The plan.** `--plan` must name the plan the coordinator's config names; anything else is
  refused.

## Waiting and the exit code

The command prints the run's id and URL, then streams its progress (jobs starting, passing,
failing, the gates) until it finishes.

| Exit code | Meaning |
| --- | --- |
| 0 | The run passed |
| 1 | The run failed: a test or a gate failed |
| 2 | The run broke (the commit couldn't be fetched, the plan is invalid), is incomplete or waits for approval; or a usage error: no credentials, a token without the scope, a repo the coordinator doesn't have |
| 3 | `--timeout` passed, or the coordinator couldn't be reached |

`--timeout 60m` stops waiting; the run itself goes on. A coordinator that is unreachable for a
minute while waiting also exits 3. `--no-wait` prints the run and exits 0 at once.

`--json` prints one envelope (schema `jigworks.cli.submit/1`) at the end, with the run's id,
URL, outcome, exit code and its record.

## GitHub Actions

Copy [`examples/ci/github-actions.yml`](https://github.com/jigworks-dev/jigworks/blob/main/examples/ci/github-actions.yml)
to `.github/workflows/hil.yml`, then set the variable `JIGWORKS_URL` and the secret
`JIGWORKS_TOKEN` in the repo's settings:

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
      - run: pip install jigworks
      - run: jigworks submit --timeout 60m
        env:
          JIGWORKS_URL: ${{ vars.JIGWORKS_URL }}
          JIGWORKS_TOKEN: ${{ secrets.JIGWORKS_TOKEN }}
```

Run it on pushes to your branches. For pull requests, let the coordinator watch the repo itself
(`pull_requests: true`): it decides each PR's trust from the forge, and a fork's PR waits for
approval. A `pull_request` workflow's `GITHUB_SHA` is a merge commit the coordinator can't
fetch, and fork PRs don't get the token anyway.

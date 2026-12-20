# Level 4: Your bench in CI

This is the fourth of five [levels](levels.md). You start with the bench from
[Level 3](level-3-desk-bench.md), which runs hardware tests when you ask it to. You finish with
a CI job that calls `hillab submit` on every push, and the job goes green or red with the
hardware tests. If the lab is at fault, the run is reported as `broken` (exit 3), not `failed`
(exit 1), so you can tell the two apart. The CI job still stops, because any nonzero exit fails
it.

```text
  your CI runner                coordinator                    bench host
  GitHub Actions   --HTTPS-->   hillab daemon    <--agent--    boards
  GitLab CI        hillab       (plan, queue,     dials out    (hillab agent)
                   submit        results)
```

This page takes you from that bench to a working CI job and covers where the coordinator can
live. It doesn't repeat the reference pages:
[Running from your CI](ci-submit.md) covers `hillab submit` in full, and
[Deploying a coordinator](deploying.md) covers the image, the system unit, HTTPS and backups.

No setup times have been measured for this level.

## What you need

| You need | For | Cheaper or simpler |
| --- | --- | --- |
| The Level 3 bench host, with `hillab lab check` green | The boards | None: a CI job with no boards can't run hardware tests |
| A coordinator you can reach from CI: `hillab daemon`, with `api.listen` set | Taking `hillab submit` calls, fetching the commit, scheduling | Run it on the bench host you already have |
| TLS in front of the coordinator, if CI reaches it over the internet | Tokens and agent keys travel in plain HTTP otherwise | A private network that CI can join (a self-hosted runner on the LAN, or a VPN) |
| A token with the `submit` and `read` scopes, limited to your project | CI to start and follow the run | A session from `hillab login` works from a laptop, not from CI |
| Your repo listed under `repos:` in the coordinator's `config.yaml` | The coordinator runs the plan its config names for the repo | None |
| A worker, or an agent started with `--builds`, if the coordinator has `execution.local: false` | Builds and test code, because that coordinator has no toolchains | Keep `execution.local: true` and run the coordinator on a machine that has them |

There is no sizing guidance yet for a coordinator: no CPU, memory or disk figures by number of
stations or runs a day. A coordinator that runs no jobs itself needs only git and ssh
([deploying](deploying.md)); beyond that, watch your own machine.

## Steps

### Pick where the coordinator runs

The coordinator is one process, `hillab daemon`. The bench host's agent connects to it, and CI
calls its API. The three layouts differ in who must reach whom.

=== "On the bench host"

    The coordinator you already run at Level 3 serves CI too. Nothing new to install, and the
    default `execution.local: true` means it builds and runs tests itself.

    ```text
      CI runner  --->  [bench host: coordinator + boards]
    ```

    CI must reach the bench host's port, so the host needs an address CI can reach. If CI is
    GitHub-hosted, that means exposing the host to the internet, which puts the whole API and a
    machine with USB access on it. Prefer one of the other tabs, or a runner on your own network.

    Keep the listener on loopback and put TLS in front of it:

    ```yaml
    # <home>/config.yaml
    api:
      listen: 127.0.0.1:8470
    ```

=== "On a LAN or on-prem machine"

    The coordinator runs on a VM or server on your network. Bench hosts run `hillab agent` and
    dial out to it. CI reaches the coordinator through a self-hosted runner on the same network,
    or through a name you publish.

    ```text
      CI runner  --->  [VM: coordinator]  <---  agent on bench host
    ```

    The coordinator can run no jobs itself (`execution.local: false`), so it needs no toolchains
    and no USB access; [below](#no-toolchains-on-the-coordinator) is what that requires. If your
    VM has the toolchains, leave `execution.local: true` instead.

    ```yaml
    # <home>/config.yaml on the coordinator
    api:
      listen: 0.0.0.0:8470
    ```

    On a private network, agents and workers can keep using the plain listener. Anything that
    leaves it needs TLS.

=== "On a public VPS"

    The coordinator is on a VPS with a public name. The bench stays behind NAT: its agent dials
    out to the VPS, so you open no inbound port at the bench.

    ```text
      CI runner  --->  [VPS: coordinator, local: false]  <---  agent behind NAT
                              ^
                              | build and test workers also dial out
    ```

    This is the layout where `execution.local: false` matters. See
    [no toolchains on the coordinator](#no-toolchains-on-the-coordinator) below.

#### No toolchains on the coordinator

With `execution.local: false` the coordinator runs no test code and resolves no toolchain. A job
waits for a worker or an agent that offers what it needs. If none connects within
`execution.wait` (default `10m`), the job ends `broken` with the diagnosis `no_worker`:

```text
no connected worker that runs tests|sims|builds <system> within 10m (execution.local is false)
```

(The wording after "that runs" depends on the job.) `broken` means the lab, not your code.
Your CI job doesn't go red from the plan's code, but it doesn't go green either.

So start something that takes the work. On the bench host, an agent can do both jobs:

```sh
export HILLAB_AGENT_TOKEN=...      # an agent-scope token from the coordinator
hillab agent -i lab/ --coordinator https://hl.example.com \
  --runs tests --builds zephyr
```

`--builds` takes `command` and every build system's name (`zephyr`, `esp-idf`, `yocto`, or a
plug-in's); `--runs` takes `tests` and `sims`. The agent installs its own toolchains in its home.
Or run a separate [worker](remote-agent.md#workers) on a build machine. One agent with only
`--builds` needs no inventory ([remote stations and workers](remote-agent.md#workers)).

The coordinator config for this layout:

```yaml
# <home>/config.yaml on the coordinator
execution:
  local: false
  wait: 10m          # how long a job waits for a worker before it is broken (no_worker)
api:
  listen: 127.0.0.1:8470     # behind the proxy below
repos:
  - url: https://github.com/acme/fw.git
    plan: hillab.yaml
```

The coordinator also needs git, and ssh keys for `git@` URLs ([deploying](deploying.md#the-image)).
There are no figures here for what such a VPS needs.

### Put TLS in front

The daemon and the agent's traffic are plain HTTP. If anything crosses a network you don't
control, put a reverse proxy that terminates TLS in front of the daemon and point everything at
its address: `hillab submit --url`, and the agent's and worker's `--coordinator https://...`.
The proxy must pass `Host` and `X-Forwarded-For`, not buffer responses, and upgrade WebSockets,
which agents' and workers' tunnels use.
[HTTPS and webhooks](deploying.md#https-and-webhooks) has the Caddy and nginx configurations.
Set `FORWARDED_ALLOW_IPS` to the proxy's address if it is on another host, so the audit log
sees the real clients.

No test runs an agent through an `https://` proxy. The documented route is
`--coordinator https://...` with WebSocket upgrade passed; check that your agent registers
(`hillab status` on the coordinator) before you rely on it.

!!! note "Tailscale is optional"
    A tailnet gives you private addresses and, with `tailscale serve`, HTTPS inside it.
    Nothing in HIL Lab needs it, and every layout above works on an ordinary network. If you use
    it, `tailscale serve --bg 8470` is in [deploying](deploying.md#https-and-webhooks).
    GitHub-hosted runners aren't on your tailnet.

### Let CI reach it

How CI gets to the coordinator is the main decision.

=== "Webhook only"

    Expose only `/hooks` and keep the API private. The daemon polls your repo, and a verified
    forge webhook only makes it poll sooner, so the webhook can't start anything polling
    wouldn't. Pushes then run with no CI step at all. Your CI job doesn't wait for the hardware
    in this setup. If you want the job to pass or fail with it, use the next tab. The setup is in
    [deploying](deploying.md#webhooks-from-the-internet) and
    [running a lab](operating.md#make-a-repo-run-continuously).

=== "Expose the API for CI"

    A GitHub-hosted runner is on the internet, so `hillab submit` needs the API on a public
    name. That is allowed, but every route then answers anyone, and tokens are the only thing
    between the internet and your lab. Read
    [exposing the whole API](deploying.md#exposing-the-whole-api) first, and limit each token to
    one project and the scopes it needs:

    ```sh
    hillab token create gh-actions --scope submit --scope read --project fw-app
    ```

=== "Self-hosted runner"

    Run the CI job on a machine inside your network. Then the coordinator needs no public name,
    and the job calls it over the LAN. This is how you keep the API private and still have the
    job wait for the result.

### Add the CI step

=== "GitHub Actions"

    Copy
    [`examples/ci/github-actions.yml`](https://github.com/hillab-dev/hillab/blob/main/examples/ci/github-actions.yml)
    to `.github/workflows/hil.yml`, then add a variable `HILLAB_URL` and a secret `HILLAB_TOKEN`
    in the repo's settings. The job needs no checkout: the coordinator fetches the commit.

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

=== "GitLab CI"

    There is no GitLab example file in the repository, only snippets in
    [running from your CI](ci-submit.md#other-ci-systems) and
    [test results in your CI](ci-submit.md#test-results-in-your-ci). This job is built from
    them and nobody has run it. Not yet verified.

    ```yaml
    hil:
      script:
        - uvx hillab submit --url "$HILLAB_URL" --timeout 60m --junit results/hil.xml
      artifacts:
        when: always
        reports:
          junit: results/hil.xml
    ```

    The job needs a git checkout (GitLab gives it one), uv or Python, and `HILLAB_TOKEN` as a
    masked CI variable. Outside GitHub Actions, `hillab submit` takes the repo from `origin`,
    the ref from the current branch and the commit from `HEAD`.

!!! warning "Don't run this on fork pull requests"
    Use the workflow on pushes to your own branches. Fork PRs don't get your token, and a
    `pull_request` workflow's merge commit isn't one the coordinator can fetch. Testing pull
    requests is a different setup, with approval and a sandbox: see
    [Level 5](level-5-team-lab.md#11-untrusted-code) and
    [security](security.md#approving-fork-code) before you turn it on.

#### Version

Run the same HIL Lab version on the coordinator, the agents and the workers, and upgrade them
together. Today the coordinator enforces only the agent protocol number: an agent that speaks a
different protocol is refused with "run the same hillab version on both". Two releases that share
a protocol number connect even if they differ, and nothing warns you. Pin CI to the version your
coordinator runs, for example `uvx hillab@<version> submit`, where `<version>` is what
`hillab --version` reports on the coordinator.

## Config you'll end up with

On a coordinator with `execution.local: false` behind a TLS proxy:

```yaml
# <home>/config.yaml on the coordinator
execution:
  local: false
  wait: 10m
api:
  listen: 127.0.0.1:8470     # behind the proxy
repos:
  - url: https://github.com/acme/fw.git
    plan: hillab.yaml
```

CI has `HILLAB_URL` and `HILLAB_TOKEN`, and the bench host runs `hillab agent` with
`--coordinator https://hl.example.com`.

## Verify

First, a green run. Push to `main`, or run the workflow by hand if it has `workflow_dispatch`.
The job prints the run's id and URL, then follows the jobs, and exits 0 when the gate passes.
Confirm on the coordinator:

```sh
hillab status                  # on the coordinator: the run and its jobs
```

Or open `/ui` on the [dashboard](dashboard.md).

Then break something on purpose and check that it reads `broken`, not `failed`. On a coordinator
with `execution.local: false`, set a short wait and stop the worker or the agent that takes the
work:

```yaml
# <home>/config.yaml
execution:
  local: false
  wait: 1s          # for this test only; the default is 10m
```

Restart the daemon, stop the worker (or the agent with `--builds`), and submit:

```sh
hillab submit --url https://hl.example.com --timeout 5m
echo $?
```

Expect a job `broken` with `no_worker`, and not `failed`. The run is `incomplete`, which the
command reports as exit 3. With the default `wait: 10m`, a test job on a 0.18.1 coordinator with
no worker ended `broken` (`no_worker`) 602 s after `hillab submit`, and the command exited 3.
Restore `wait: 10m` and restart the worker. Exit 1 would mean the code failed, which this isn't. See
[exit codes](ci-submit.md#exit-codes).

The other exit codes your CI will see: 2 for an error or a usage mistake (no token, wrong
scope, a repo the coordinator doesn't have), and 4 when `--timeout` ran out, the coordinator
couldn't be reached for a minute, or the run waits for approval.

No measurement exists for the console over a WAN. The numbers in
[remote stations and workers](remote-agent.md#console-timing-across-the-network) come from a LAN
and from Tailscale. A test that times console lines gets a 250 ms jitter buffer; `hillab status`
shows each agent's round trip, jitter and loss, and notes `link_jitter` past 250 ms. Not yet verified: the wording of that note.

## Pitfalls

* **`no_worker` after 10 minutes.** `execution.local: false` and nothing connected that offers
  what the job needs. Start a worker, or an agent with `--builds` and `--runs`. Check the agents
  with `hillab status`.
* **A worker died during a job, and the run took about 20 minutes to end.** The coordinator
  waits 10 minutes for a worker that stops answering, and then the attempt is `broken`
  (`agent_error`). That's the lab's fault, so the job is retried. If no other worker is
  connected, the retry waits for one for `execution.wait` (10 minutes by default) and ends
  `broken` (`no_worker`). `hillab status` shows the worker `lost` within about 15 seconds;
  restart it, or start another, and the retry takes it.
* **Exit 2, "repo the coordinator doesn't have".** The repo URL in CI must match one under
  `repos:`. On GitHub it is `GITHUB_SERVER_URL` plus `GITHUB_REPOSITORY`.
* **Exit 2, a scope error.** The token needs `submit` and `read`.
* **Exit 4 on a fork PR.** The coordinator decided the commit is untrusted. It waits for
  `hillab approve <sha>` or `/hillab approve <sha>` on the PR.
* **The agent works on the LAN and not through the proxy.** The proxy must upgrade WebSockets
  and not buffer; see [deploying](deploying.md#https-and-webhooks).
* **Logins fail behind the proxy.** Mount the API at the root of its name and set the login
  origin to match ([deploying](deploying.md#https-and-webhooks)).
* **Jobs end `broken` after the bench host sleeps.** After 15 s without a heartbeat an attempt is
  `broken` with `agent_unreachable` and retried elsewhere
  ([when the network fails](remote-agent.md#when-the-network-fails)).

## Next level

When more than one person or project uses the bench, go to
[Level 5: a team or multi-site lab](level-5-team-lab.md). For the map of all levels, see
[your path](levels.md).

# A team or multi-site lab

This guide starts from CI that calls one coordinator, which schedules one bench, as set up in
[Your bench in CI](bench-in-ci.md). You end with
several projects and people sharing stations across more than one bench host or site, each with
the rights it should have, with secrets handled, a log of who did what, backups you've restored
once, and untrusted code kept away from your boards.

This page is a map. Each step below points to an existing page, with the order that works, what
the step is for and how to check it.

```text
  CI, laptops, browsers          coordinator (TLS, PostgreSQL, local: false)
  --------------------   --->    labs, roles, secrets, audit log, backups
                                      ^                    ^
                    agents dial out   |                    |  workers dial out
                     bench host A     |  bench host B      |  build and sandbox hosts
                     (lab a)          |  (lab b)           |
```

## What you need

* A coordinator that CI already calls, reachable over TLS (see [Your bench in CI](bench-in-ci.md)).
* A second bench host, or a second project, or both. A team lab is the point at which the
  coordinator has more than one lab or more than one project.
* PostgreSQL for the coordinator's index. SQLite is the default and the docs say to use
  PostgreSQL in production ([deploying](deploying.md#the-image)).
* Linux for anything that sandboxes untrusted code. Sandboxes and workers are Linux-only today;
  see [platform support](platform-support.md).
* Nothing has been measured for the number of stations, runs or sites a coordinator handles.
  There is no sizing guidance. The largest recorded test is a 100-run soak across two labs
  ([README](https://github.com/hillab-dev/hillab/blob/main/README.md)).

## Steps

Do these in order. The checks use `hil`, an alias for `hillab`.

| # | Step | What it's for | Read | Check |
| --- | --- | --- | --- | --- |
| 1 | Coordinator behind TLS, with PostgreSQL and `execution.local: false` | A coordinator that runs no jobs itself and keeps its index in a database | [Deploying](deploying.md) | From any machine, `hil health --ready --url https://hl.example.com` exits 0 |
| 2 | One agent per bench host | Stations on every bench, each dialing out | [Remote stations and workers](remote-agent.md) | On the coordinator host, `hil status` lists each agent `ok` and its stations |
| 3 | Workers for builds and test code | Builds off the coordinator, which has no toolchains | [Workers](remote-agent.md#workers) | A job with no worker ends `broken` (`no_worker`); with one it runs |
| 4 | Labs, and `--lab` and `--project` tokens | Who may use which stations | [Labs and fair share](labs.md) | The boundary check, below |
| 5 | The boundary check | Proof that one lab's admin can't touch another's stations | [Check the boundary between labs](bench-guide.md#check-the-boundary-between-labs) | Every change is refused and listings show nothing of the other lab |
| 6 | Logins and roles | People get rights by role instead of sharing tokens | [Logging in and roles](identity.md) | `hil whoami --url ...` names you and your roles |
| 7 | Secrets | Signing keys and tokens for trusted runs only | [Secrets](secrets.md) | A job that names a secret gets it; a fork's job doesn't |
| 8 | The audit log | A record of approvals, overrides, tokens and logins | [The audit log](audit-log.md) | `hil audit verify` passes (see the page) |
| 9 | Backups and a restore drill | A coordinator you can rebuild | [Storage and backups](storage.md) | A restore into an empty home passes its own checks |
| 10 | The dashboard | A live view for operators | [The dashboard](dashboard.md) | `/ui` shows the labs, agents and workers you set up |
| 11 | A sandboxed worker and `pull_requests` | Running fork PRs without trusting them | [The sandbox](remote-agent.md#the-sandbox) and [security](security.md) | A fork PR's job runs only on the sandboxed worker, and waits for approval for hardware |
| 12 | Fair share, when projects compete | Whose job goes first | [Fair share](labs.md#fair-share) | On the coordinator host, `hil status` shows each project's share |

### 1 and 2: the coordinator and its benches

At this level the coordinator has several agents, one per bench
host, each with its own `agent` token. An agent's name belongs to the token that first registers
it, so give each bench host its own token ([agent names and
tokens](remote-agent.md#agent-names-and-their-tokens)). A bench host in another city is the same
as one on the LAN: it dials out, so it needs no inbound port.

Agents don't need to start in a particular order. Run the same HIL Lab version on the coordinator
and every agent, and upgrade them together ([upgrading](operating.md#upgrading)). An agent with
another protocol number is refused. One on another release with the same number connects, and
`hil status` marks it.

Stations that share a hub or a power plug share its faults. HIL Lab charges those to the hub
or plug, not to each board, and holds the stations behind a quarantined one; with several
benches, `hil lab equipment` shows each piece with the agent that serves it
([shared equipment](concepts.md#shared-equipment)).

### 3: workers

Without a worker or an agent started with `--builds`, a coordinator with `execution.local: false`
ends jobs `broken` with `no_worker` after `execution.wait`. Workers and `--builds` are
Linux-only in practice: Linux is the tested path, macOS has no recorded evidence, and Windows
is refused.

### 4 and 5: labs and the boundary

A lab is an ownership boundary. List which projects each lab allows in `labs:`, and give each
lab's admins and agents tokens restricted with `--lab`:

```sh
hil token create guest-admin --scope lab --scope read --lab guest-bench
hil token create guest-agent --scope agent --lab guest-bench
hil token create demo-ci --scope submit --scope read --project demo
```

Check the boundary against the other lab's stations before you trust it. The page walks
through it with `hil lab lease`, a `drain` call and a station listing. A script that does the
same checks is [`tests/bench/lab_boundary.py`](https://github.com/hillab-dev/hillab/blob/main/tests/bench/lab_boundary.py).
It is a tool for the reference bench, not a command, so read it before you run it.

### 6 to 8: people, secrets, log

People log in through GitHub, Google, Microsoft Entra ID or another OpenID Connect provider. An
admin gives them `viewer`, `developer` or `maintainer` per project and `lab-admin` per lab. Without roles, a person who logs in can do
nothing, not even read. Secrets go only to trusted runs: never to a fork, an approved commit or a
sandbox. The audit log's required events fail closed, so the coordinator won't take an
approval or an override it can't record. Its hash chain detects an edited log, but not a rewrite
by the daemon's own user, so copy `audit/` off the machine if that matters.

### 9: backups and a restore drill

A backup is `hil backup`, taken while the daemon runs. It holds tokens' hashes, agents' keys
and secrets, so encrypt it. A restore goes into an empty home and rebuilds the index. Practise
it before you need it: [practise a restore](storage.md#practise-a-restore).

### 11: untrusted code

A sandboxed worker (`--sandbox podman`, or rootless Docker) is the only place a fork's builds
and tests run. It needs Linux and a rootless engine; a rootful one is refused. A test that
needs hardware waits for approval, and then still runs in the sandbox. Set `pull_requests: true`
on the repo only after the sandbox works. If no sandboxed worker is connected, those tests wait
and become `broken` (`no_worker`); they never run on the coordinator.

## Break it on purpose

A fork PR's test must wait for approval. With `pull_requests: true` set and a sandboxed worker
connected, open a pull request from a fork that touches a test. The run should list its hardware
jobs as waiting for approval and start none of them. Approve it with `hil approve <sha>` and
check that the job then runs on the sandboxed worker, never on the coordinator. If a hardware
job starts before you approve it, `pull_requests` is not behaving as
[security](security.md#approving-fork-code) describes, so turn it off. Not yet verified: no
recorded run of this exact check.

## What this level doesn't cover

* **Sizing.** No guidance for CPU, memory, disk or database by stations and runs.
* **Scale.** No measurement beyond the two-lab soak. Many sites over a WAN are untested; the
  console timing figures come from a LAN and one Tailscale link.
* **TLS on the agent path.** No test runs agents and workers through an HTTPS proxy.
* **Priority classes.** [Labs and fair share](labs.md#fair-share) names five classes
  (`release`, `interactive`, `pr`, `nightly`, `background`); the scheduler wasn't checked
  against that list for this guide. Not yet verified.
* **Sandboxes off Linux.** macOS is unknown. Windows has none.
* **High availability.** There is one coordinator per home. Nothing here fails over; the
  recovery path is the restore.

## Related guides

For the platforms each role runs on, see
[platform support](platform-support.md). For measuring power and signals on the bench, see
[instruments](instruments.md). To write your own driver, plug-in or runner, start at
[extending](extending.md).

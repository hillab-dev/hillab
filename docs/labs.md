---
description: Control which projects may use each lab's boards, and how the coordinator shares stations when several projects want them at once.
---

# Labs and fair share

A lab is a set of stations with one owner: the boards on a bench host, or a team's bench that
other teams may borrow. One coordinator can serve several labs and several projects. This page
covers who may use each lab, and how the daemon shares stations between projects when they all
want them at once.

## Who may use a lab

In `config.yaml`, list the projects each lab allows on its stations, and give the lab labels if
you want tests to select by them:

```yaml
labs:
  - id: my-bench                 # the inventory's (and agent's) lab name
    projects: [firmware, demo]   # repos: an entry's name, else its URL's last part
    labels: { region: us-west }
  - id: guest-bench
    projects: public             # the default, as for a lab with no entry
```

A job then goes only to stations in labs that allow its project. A test can ask for a lab
(`requires: { lab: guest-bench }`) or a lab label (`region: us-west`). All the stations of a
multi-node job come from one lab.

People get rights in a lab when an admin makes them its `lab-admin` ([roles](identity.md#roles)).
Tokens can be restricted to labs and projects with `hil token create` (`hil` is an alias for
`hillab`):

```sh
hil token create guest-admin --scope lab --scope read --lab guest-bench      # a lab's admin
hil token create guest-agent --scope agent --lab guest-bench                 # its agent
hil token create demo-ci --scope submit --scope read --project demo          # one project's CI
```

A token with `--lab` drains, requalifies, leases and repros only that lab's stations. As an
agent token, it registers stations only in that lab. It sees only that lab's stations, leases
and agents. Of other projects' runs, it sees just the jobs that ran on its stations, consoles
included.

A token with `--project` starts, overrides, approves and sees only that project's runs.

A token restricted to labs acts for no project unless you also give `--project`. An `admin`
token can't be restricted. The HTML report belongs to the operator and isn't filtered.

A worker with a restricted token takes only the work that token may act for
([workers](remote-agent.md#workers)).

## Fair share

When several projects share the stations, each gets its turn. Jobs fall into priority classes:
`release`, `interactive`, `pr`, `nightly` and `background`. A higher class always goes first.
Within a class, the project that has used a lab least lately goes first.

When a station is free, the daemon picks among the jobs waiting for it in this order:

1. The higher class.
2. A project the lab lists in `own_projects`.
3. The project with the least station time on that lab, for its `share`.
4. The oldest job.

A job that needs several stations (a multi-node topology) takes them all at once, and only if
it would get each of them. A job waits only on the stations it would take. It doesn't wait on a
station it failed on while another matching station can still free up.

When a run slot is free ([`max_runs`](config-format.md#max_runs)), the order is:

1. The higher class.
2. The project with the fewest running runs, for its `share`.
3. The least station time across all labs, for its `share`.
4. The oldest run.

"For its `share`" means divided by the project's `share:` weight (1 unless its repo sets one), so
a project with `share: 2` can use twice the station time before it goes behind another.

```yaml
scheduling:
  fair_share: true      # false: priority, then oldest first, whatever the project
  half_life: 1h         # how fast past station time stops counting
repos:
  - url: https://github.com/acme/firmware.git
    share: 2            # twice the station time of a project with the default 1
labs:
  - id: acme-bench
    projects: [firmware, demo]
    own_projects: [firmware]   # first on this lab's stations, within a class
```

### What counts as station time

Nothing is preempted: a job keeps its station until it ends. Station time counts from when a
job takes a station until the station is free again, including time the station is kept for the
run's next job (lease reuse). Canaries (including the one an idle station gets before a job),
requalification and people's leases count for no one. Runs of a local directory count as the
project `(local)`. Past time counts less and less: after one half-life, it counts half as much.

Lease reuse gives way to other projects. If a station is kept for a run's next job and another
project's waiting job would get it, that job gets it instead.

Worker slots (`workers:`) are per run and aren't shared out. Fair admission of runs already gives
each project builds and simulations in proportion.

### Seeing the shares

`hil status` shows each queued run's project and a table of shares: weight, station seconds
used (across all labs and per lab, after decay), and running and queued runs. `GET /status` has
the same under `share`. A token restricted to projects sees only its projects there, and a token
restricted to labs sees only those labs' usage. When fair share holds a job back, the run's
`waiting` event says why: `"why": "my-bench/nrf-a goes to project esp first (fair share)"`.

The daemon keeps usage in memory. When it starts, it rebuilds usage from the index's attempts
over the last 8 half-lives, so a restart doesn't reset it. Stations kept for lease reuse and a
multi-station job's other stations aren't in the index, so the restored figure is close but not
exact.

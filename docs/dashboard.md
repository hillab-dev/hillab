# The live dashboard

The coordinator serves a dashboard at `/ui` on its API listener: the lab, the queue, recent runs
and each station, kept up to date as things change. From it you can drain, undrain and
requalify a station and cancel a run. It is the lab's live view; the
[static report](operating.md#the-report) stays the record of what ran.

## Opening it

Open `http://<coordinator>:8780/ui` (with [logins](identity.md), your `auth.public_url` followed by `/ui`). The dashboard
is served only on the TCP listener (`api.listen`), never on the local socket.

Sign in with one of these:

* **Your login**, when the coordinator has [logins](identity.md) set up: the page offers "Log in"
  and uses the session cookie.
* **An API token** pasted into the page. The page keeps it in the tab's `sessionStorage`, so
  closing the tab forgets it. Make one for yourself with `jigworks token create`, for example
  `jigworks token create me -s read -s submit -s lab` on the coordinator.

The dashboard shows only what your credential may read, and offers only the actions it may take
(`GET /me` tells it). A `read` token sees the lab and runs; `lab` adds the station actions,
`submit` adds cancelling runs. A token restricted to labs or projects sees and acts on those only.

## The pages

* **Lab**: each lab's stations with their state, board, health, who holds them and their latest
  event, as a graph (the coordinator, its agents and the stations each serves) or as a table.
  Below them, the agents with the health of their link and their last contact; **Link details**
  adds the round trip, jitter, loss and version. The counts at the top are stations by state.
  **Workers**, the machines that build and run tests and simulations but serve no station, show
  in the graph and in their own table: what each takes, its link, and the builds and tests
  running on it now (a QEMU or BabbleSim test, which takes no station, shows here). Work the
  coordinator runs itself shows on *On the coordinator*.
* **Queue**: queued and running runs, each running run's jobs as they start, wait, retry and
  finish, and the leases held.
* **Runs**: the recent runs with their outcomes. Open a row to see its jobs. With `report.url`
  set, each run links to its page in the static report.
* **Station** (`/ui/stations/<lab>~<station>`): the station's labels and state, its actions and
  its history of events.

States and outcomes use the same colours, glyphs and words everywhere: `failed` is your code,
`broken` is the lab, `suspect` and `quarantined` are a station the health checks doubt, and
`drained` is a station an operator took out of scheduling. Hover a state, or a column heading
with a dotted underline, for a line on what it means.

**Health.** A station's health is the share of its recent jobs with no fault of its own, the
latest weighing most; below 50% it is quarantined (by default: the cut is 1 minus
`health.quarantine_threshold`, a rate of station faults). An agent's
health is its link's: **good** (round trip under 100 ms, jitter under 50 ms, no loss), **fair**,
**poor** (300 ms, 150 ms or 5% loss and worse) or **lost**. Jobs its link broke count against
the agent, not its stations.

**Beside a job's status**, plain tags say more: **flaky** (it passed and failed on the same
commit; hover for where), **passed on retry**, and **muted** (a known issue in the plan: still
`failed`, not counted by gates). See [flaky tests](flaky-tests.md).

**Live** at the top right means the page shows changes as they happen; there is no need to
reload. If the connection drops it says **Reconnecting…**, dims the page until it is back, and
then catches up with everything that changed. **Theme** follows your system, or stays light or
dark; the choice is kept in this browser.

## Actions

Each action asks for confirmation in its row and then calls the API, as the CLI does:

| Action | API | CLI |
| --- | --- | --- |
| Drain a station (with a reason) | `POST /stations/{id}/drain` | `jigworks lab drain` |
| Undrain | `POST /stations/{id}/undrain` | `jigworks lab undrain` |
| Requalify | `POST /stations/{id}/requalify` | `jigworks lab requalify` |
| Cancel a run | `POST /runs/{id}/cancel` | none |

Cancelling a queued run takes it out of the queue. Cancelling a running run stops its jobs at
once: they end `skipped` with the reason `cancelled`, the run ends `incomplete`, and each station
it held runs its canary before it takes another job. The run's record names who cancelled it,
and the audit log records it.

## Turning it off

The dashboard is a plug-in and is on by default. To turn it off:

```yaml
dashboard: { enabled: false }
```

or leave it out of `JIGWORKS_PLUGINS`. With it off, `/ui` is not found.

## For other tools: `GET /events`

The dashboard follows `GET /events`, a stream of [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
that anything can read with a `read` token: first a `snapshot` of everything the caller may see,
then `station`, `agent`, `queue`, `run` and `job` events as they change. On reconnecting you get
a new snapshot. `jigworks events [--url URL]` prints one JSON line per event. The
[API reference](api.md) has the details.

## Security

The pages contain no data: they are the same for everyone, and the data comes from the API with
your credential, under the same rules as the CLI. The pages load nothing from other sites
(their `Content-Security-Policy` allows only the coordinator itself), and a page's writes carry
the CSRF header that logins require. Serve the coordinator over TLS
([deploying](deploying.md)) when the dashboard is used from other machines, as for any token.

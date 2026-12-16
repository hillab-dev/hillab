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
  event, and the remote agents with their link quality (round-trip time, jitter, loss) and last
  contact. The counts at the top are stations by state.
* **Queue**: queued and running runs, each running run's jobs as they start, wait, retry and
  finish, and the leases held.
* **Runs**: the recent runs with their outcomes. Open a row to see its jobs. With `report.url`
  set, each run links to its page in the static report.
* **Station** (`/ui/stations/<lab>~<station>`): the station's labels and state, its actions and
  its history of events.

States and outcomes use the same colours, glyphs and words everywhere: `failed` is your code,
`broken` is the lab, `suspect` and `quarantined` are a station the health checks doubt, and
`drained` is a station an operator took out of scheduling.

The indicator at the top right says **live** while the page is connected. If the connection
drops, it says so and reconnects; the page then catches up with everything that changed.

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

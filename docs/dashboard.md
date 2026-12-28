---
description: Use the coordinator's live dashboard to watch the lab, the queue and runs, manage stations, approve pull requests and run jobs again.
---

# The live dashboard

The coordinator serves a live dashboard at `/ui`. It shows the lab, the queue, recent runs and
each station, and updates as things change. From it you can drain, undrain and requalify a
station, cancel a run, approve a fork's pull request so its hardware jobs run, publish a run the
lab blocked as passed, and run a failed job again. Admins also manage
[who has access](#admin) there. The dashboard is the lab's live view, and the
[static report](operating.md#the-report) is the record of what ran.

## Open it

Open `/ui` on the coordinator's TCP listener (`api.listen`), for example
`http://<coordinator>:8470/ui`. If the coordinator has [logins](identity.md) set up, open
your `auth.public_url` followed by `/ui`. The dashboard is never served on the local socket.

Log in in one of two ways:

- With your login, when the coordinator has logins set up. The page offers "Log in" and uses
  the session cookie. You come back to the page you opened.
- With an API token pasted into the page. The page keeps it in the tab's `sessionStorage`, so
  closing the tab forgets it. Make one on [Your tokens](#your-tokens) or the Admin page. Where
  the coordinator has no logins, run `hil token create` (`hil` is an alias for `hillab`) on it, for
  example `hil token create me --scope read --scope submit --scope lab`.

**Log out**, in the user menu at the far right, ends your login session on the coordinator. It
doesn't log you out of GitHub or your identity provider. With a token it's **Forget token**.

What you can see and do depends on your role, or on the token's scopes. The dashboard asks
`GET /me` to find out, and offers only what you may do. A `read` token sees the lab and runs, `lab`
adds the station actions, approving, publishing a lab-blocked run and running a job again, and
`submit` adds cancelling runs. A token restricted to some labs or projects sees and acts on those
only.

If you can log in but nobody has given you a role, every page says "You don't have access yet",
with your login and a link to send to an admin. The link opens your entry on their Admin page.
Once they've given you a role, choose **Check again**.

## Take the tour

The first time you open the dashboard in a browser, it offers a short tour of the Lab, Queue and Runs
pages. It lights one part of the page at a time and says what it's for. The lit part works as usual,
so you can try it: open a run, or type in the filter.

Move with **Next** and **Back**, or the arrow keys. **End tour** or Escape leaves it at any step.
To go on, or to take it again, choose **Continue the tour** or **Take the tour** in the user menu at
the far right. In the same tab, the tour continues where you left it. In a new tab, it starts over.

## The pages

### Lab

Each lab's stations, with their state, board, health, who holds them and their latest event.
You can view them as a graph or as a table.

The graph starts at the coordinator. A line runs down from it with a branch to each machine it
reaches; a branch is dashed blue while that machine's link is lost. Each lab is a zone, and in
it each agent sits beside the stations it serves, with the health of its link. A station that
is ready is plain; any other state carries its tape and its word. Hover a station for its
board, health, holder and latest event, or open it for the station's page. "Hide stations"
folds a lab to one line with its counts, and the page remembers it.

Stations behind the same [shared equipment](concepts.md#shared-equipment) (a hub, hub port or
power plug) sit inside a frame titled with it, and frames nest the way the hubs are wired. A title
such as `hub:1-1 port #2 › hub:1-1.2` is a chain: that hub, its port 2, and the hub plugged into it.
A port or plug with one station is under that station. Equipment with no station, or whose stations
sit in two frames, is listed under its agent. Each links to its page, and one that isn't ready
carries its tape.

A station behind equipment that's quarantined or drained is **on hold**: it keeps its own state,
and its tile says "on hold" and which piece it waits on. When a hub is out, fix the hub: its ports
come back with it.

Above the stations, filter them by name, board, agent, holder or (for stations on hold) the
equipment they wait on, and by state: the
state buttons show how many stations are in each and can be combined, and "on hold" shows the
stations waiting on equipment. The filter stays in the page's
address, so you can share or bookmark it.

Workers are the machines that build and run tests and simulations but serve no station. They
have their own section below the stations, one row each: what it takes, its link, and the
builds and tests running on it now. A QEMU or BabbleSim test takes no station, so it shows
here. Work the coordinator runs itself shows on the "Coordinator" row.

The table lists each lab's stations with their actions, then all the equipment
(most urgent first, with its actions), then the agents and the workers.
"Link details" adds each agent's round trip, jitter, loss and version.

### Queue

Queued and running runs. For each running run you see its jobs as they start, wait, retry and
finish. The page also lists the leases held.

### Runs

The recent runs and their outcomes. Open a row to see its jobs. When the report has an address
(`report.url`, or the coordinator's own `/report` when `auth.public_url` is set), each finished
run links to its page in the static report. A run has no page there before it finishes: opened
early, the coordinator's own `/report` says so and shows the page once it's written. A run that came from a CI job, submitted or imported, has a
"CI job" link next to its event, back to that job.

Open a finished job by its name to see its evidence: each attempt with its status and station
(a job a station failed runs again on another), its diagnoses, its measurements and its files.
The console log opens first, scrolled to its end. A long log shows its last 2,000 lines, with
"Show all". A file that isn't text, such as a capture, is offered as a download. The page fetches
each file with your credential and shows it as text, so nothing a test wrote runs in the page.
The Queue page opens a running run's jobs the same way once each has finished.

A job that failed, broke or is flaky offers **Run again**: the coordinator rebuilds its commit,
runs it on the same station, and compares the outcome, toolchain and environment with the first
run, as `hil repro` does. A run that ended `failed` or `incomplete` offers **Publish as passed**,
with a reason: the coordinator does it only when every failure was the lab's, and puts your name
and reason on the run, which then carries an "overridden" tag.

A run from a fork's pull request waits for a maintainer before its hardware jobs run (see
[approving fork code](security.md#approving-fork-code)). Its row says "awaiting approval" and
offers **Approve**: read the change first, then approve it from its row. If the pull request is
closed or merged first, the run is cancelled.

### Report

The dashboard shows the lab as it is now; run history, test pages and charts are in the static
report. The top bar has a **Report** link, opening in the same tab, once there is a report to
open: `report.url` if it's set, otherwise the coordinator's own `/report` after it has built
one. In the coordinator's own `/report`, **Dashboard** at the top of every page leads back here. A
station's or a piece of equipment's page shows its state when the report was built, and **Live
state on the dashboard** opens its page here. A copy of the report opened from disk or hosted
elsewhere has neither link.

The whole report covers every project and lab, so the link shows only for someone who may read
all of them: an admin, or a token with the `read` scope and no list of labs or projects. With
your login, the link sends your session cookie. A link can't send a pasted token, so when you
signed in with a token, clicking **Report** first trades it for a cookie that opens the
coordinator's own `/report` (`POST /report/session`, with the token in the `Authorization`
header). That cookie:

- opens only the report's pages under `/report`, not the API and not `/report.tar.gz`;
- is `HttpOnly`, `SameSite=Strict` and `Path=/report`, and `Secure` when the request came over
  https or `auth.public_url` is set;
- lasts 15 minutes; after that, click **Report** again;
- stops working at once when its token is revoked or can no longer read every project, and when
  the daemon restarts.

Each cookie is recorded in the [audit log](audit-log.md) as `report.cookie_issued`. A token
limited to some projects gets no cookie, but it can download one project's report with
`hil report --url <coordinator> --project <name>`.

### Station

At `/ui/stations/<lab>~<station>`: the station's labels and state, its actions, and its history
of events. A station on hold names the equipment it waits on and links to its page.

### Equipment

At `/ui/equipment/<agent>~<piece>`, such as `/ui/equipment/bench-pi~hub:1-1.2`: a hub, hub port
or power plug, with its state and why, its actions, the stations behind it, and its history:
the faults stations saw on it, its changes of state and its requalifications. Every piece of
equipment the Lab page lists links here.

### Admin

At `/ui/admin`, linked in the user menu for those who may use it. Admins, and tokens with the
`admin` scope, see every tab. A project's maintainers see **Projects and labs**, **Invitations** and
**Audit log**, [for their own projects](#what-a-maintainer-can-do). A `lab-admin` sees only the audit
log, with the events of their own labs.

- **People**: everyone who has logged in, with their state, roles and last login. Search by name or
  login, and filter by project or lab, role and state. People who can log in but have no role are
  at the top, under "Waiting for access", where you can give them one. At the bottom are the
  roles given to a login or team that nobody has logged in with yet, which is where a misspelled
  name shows up. See [who has logged in](identity.md#who-has-logged-in).
- **Projects and labs**: the admins, then each project and lab, with how many people have access to
  it and how many teams have a role in it. Each repo in `config.yaml` is a project, and its URL is
  under its name. Search by name or URL. Open one to see who has a role there, give a person or a
  team one, or let everyone who can log in view the project. Open **Admins** to see and add admins.
- **Invitations**: links that give one role to whoever accepts them. See
  [invite someone](#invite-someone).
- **Tokens**: every API token, with what it may do and where, who made it, when it was last used and
  when it expires. See [API tokens](#api-tokens).
- **Sessions**: who is logged in, from a browser or the command line, when they were last seen, and
  when the session ends. **End session** stops one on its next request.
- **Audit log**: who did what, newest first, for the last 7 days unless you choose otherwise. Filter
  by time, by what it's about, by who (an exact name or id) and by outcome. The filters stay in
  the page's address. "Show event" opens the event as it was recorded. See
  [the audit log](audit-log.md).

Unlike the other pages, the Admin page doesn't update by itself. Reload it to see what's new.

This page and [Your tokens](#your-tokens) need a login from the last hour (`auth.fresh`). When yours
is older, the page offers **Log in again** and brings you back. Approving a commit and publishing a
run as passed do the same.

#### A person's page

Open someone from the list to see their role in each project and lab, and where it comes from: who
gave it and when, a team they're in, or `config.yaml`. A GitHub team links to its page on GitHub,
where its members are managed. The page also shows their sessions and the last 30 days of their
events. Its address stays the same, so you can share it with another admin.

- To change a role, choose another beside the project or lab, then **Change**. **No role** takes
  theirs away. The row then shows what the person could do and what they no longer could, and
  nothing is saved until you confirm. If a team gives them a higher role, the row says that they
  keep it. It links to the team's role in the project, where you can lower it, and to the team on
  GitHub, where you can take them out of it. Before you take a team's role away, the page names the people who have logged in
  here and would lose access, as of their last login.
- **Make admin** lets them do everything. It asks you to type `admin` first.
- **Suspend** logs them out everywhere and stops them logging in until an admin chooses
  **Restore**. Their roles are kept. Their [personal tokens](#your-tokens) stop until then. Other
  tokens they made keep working, so the page lists those before you confirm, and offers to revoke
  them all, along with any that have expired. If nobody else is an admin, it refuses at once.
- **Tokens** lists the tokens they made, and any made with one of those. Revoke them there.

The page never changes `config.yaml`. An admin named there, in `auth.admins`, can't be suspended or
lose that role on the page: change the file and restart the coordinator. If the file names no admin,
the last admin can't be suspended or lose the role either.

If the audit log can't be written, giving a role, restoring someone, and making a token or an
invitation are refused. Taking a role away, suspending someone, revoking a token and cancelling an
invitation still happen, and the page says that they weren't recorded.

#### Invite someone

Make an [invitation](identity.md#invitations) for someone who can't log in yet, or whose login you
don't know. On **Invitations**, choose the project or lab and the role, and add a note if you want to
remember who it's for. You can also start from the People tab or from a project's or lab's page.

The page shows the link once. Copy it and send it yourself: HIL Lab sends no email. Whoever accepts
it first gets the role, so send it to one person, privately. It works once, for 7 days
unless `auth.invite_days` says otherwise, and lets them log in even if the allow-list wouldn't. No
invitation gives the admin role.

The list shows the open invitations, and says when a link no longer works and why. **Cancel** stops
a link at once. [Restoring a backup](storage.md#check-who-has-access) drops the open ones too.

#### API tokens

The Tokens tab puts tokens that expire in the next 14 days first, then the rest, newest first, and
expired ones last. It says in words when a token is about to expire, has expired, or never will.
Search by name or id, and filter by expiry, by maker, and by the project or lab a token may be used
in. One without restrictions matches every project and lab. The tab shows 50 tokens until you ask for
more, but search and filters look at all of them.

**New token** asks for a name, what the token may do, which projects and labs it may do it in, and
when it stops working: 90 days unless you choose otherwise. One that never expires works until
someone revokes it, so whoever finds a copy can use it until then. For a token with the `admin`
scope, the page asks you to type `admin`.

The token itself is shown once, right after you make it. Copy it before you leave the page.

**Revoke** stops a token at once. Any tokens made with it are revoked too, and the row lists them
before you confirm.

**Replace** opens **New token**, filled in from the old one. The old one keeps working, so you can put
the new one in place first. Its row then says when each was last used: revoke it once the new one is
in use. Only its owner can replace a personal token, on [Your tokens](#your-tokens).

**Revoke all expired** clears expired tokens from the list, or those your filters leave. If one of
them made a token that still works, that token is revoked too, and the page names it before you
confirm.

#### What a maintainer can do

In the projects they maintain, maintainers can give and take away the viewer and developer roles,
and invite people to them. They see who has a role in those projects, but not the list of people, or
anyone's roles elsewhere. Only an admin can make someone a maintainer or take that role away.

### Your tokens

At `/ui/tokens`, linked in the user menu for anyone who logged in and has a role. Make a personal
token for a script or a notebook that can't log in as you, and see, replace and revoke those you
have.

A personal token does what you may do at the time, within what you choose for it: seeing runs and
stations, starting and cancelling runs, or operating stations, in all your projects and labs or only
some. It never does what needs a recent login, such as approving a commit or changing who has a
role. It lasts 90 days unless you choose otherwise, and a year at most, unless the coordinator's
[`auth` settings](config-format.md#auth) differ.
[Personal tokens](identity.md#personal-tokens) has the details, including when one stops working.

For CI, ask an admin for a token of its own, which doesn't depend on you.

### The build, for bug reports

Under every page, once you're logged in, is the coordinator's build, such as
`HIL Lab 0.18.2.dev102 · ca2e903`: the release, then the commit. Click it to copy the build, the
page and your browser, ready to paste into a bug report. The copy leaves out your name and your
token. `hil status` prints the same build on its first line, and each report page names the
build that generated it.

## Reading states and health

States and outcomes use the same colours, glyphs and words everywhere. `failed` is your code,
`broken` is the lab, `suspect` and `quarantined` mean the health checks doubt a station, and
`drained` is a station an operator took out of scheduling. Hover over a state, or over a column
heading with a dotted underline, for a line on what it means.

A station's health is the share of its recent jobs that had no fault of the station's own, with
the latest jobs weighing most. By default a station is quarantined below 50%. The cut-off is
1 minus `health.quarantine_threshold`, which is a rate of station faults.

An agent's health is its link's health:

| Health | Link |
| --- | --- |
| good | round trip under 100 ms, jitter under 50 ms, loss under 1% |
| fair | between good and poor |
| poor | round trip 300 ms, jitter 150 ms or loss 5%, or worse |
| measuring | connected, no round trip measured yet |
| lost | no contact |

Jobs that an agent's link broke count against the agent, not its stations.

Beside a job's status, plain tags tell you more:

- flaky: it passed and failed on the same commit. Hover to see where.
- passed on retry.
- muted: a known issue in the plan. The job is still `failed`, but gates don't count it.

See [flaky tests](flaky-tests.md) for how these are worked out.

"Live" at the top right means the page shows changes as they happen, so you don't need to
reload. If the connection drops, it says "Reconnecting…" and dims the page until the connection
is back, then catches up with everything that changed. Hover over it, or move to it with the
keyboard, for a line on what it means.

Your initial and login at the far right open the user menu. It shows who you're logged in as, and
links to the [Admin page](#admin) if you may use it, to [Your tokens](#your-tokens) and to this
documentation. It also has [the tour](#take-the-tour), **Log out** and the theme, which follows
your system or stays light or dark; your choice is kept in this browser. With an API token the menu shows the token's name, and
**Forget token** in place of **Log out**.

## Actions

Each action asks for confirmation in its row and then calls the same API the CLI uses:

| Action | API | CLI |
| --- | --- | --- |
| Drain a station (with a reason) | `POST /stations/{id}/drain` | `hil lab drain` |
| Undrain | `POST /stations/{id}/undrain` | `hil lab undrain` |
| Requalify | `POST /stations/{id}/requalify` | `hil lab requalify` |
| Drain, undrain or requalify equipment | `POST /equipment/{id}/drain`, `/undrain`, `/requalify` | `hil lab drain`, `undrain`, `requalify` with the equipment's id |
| Cancel a run | `POST /runs/{id}/cancel` | none |
| Approve a fork's commit | `POST /approvals` | `hil approve <sha>` |
| Publish a lab-blocked run as passed (with a reason) | `POST /runs/{id}/override` | `hil override` |
| Run a job again on the same station | `POST /jobs/{id}/repro` | `hil repro` |
| End a session | `DELETE /auth/sessions/{id}` | `hil session revoke` |
| Give someone a role | `POST /access/grants` | `hil access grant` |
| Take a role away | `DELETE /access/grants/{id}` | `hil access revoke` |
| Suspend or restore someone | `POST /access/people/{id}/suspend`, `/restore` | `hil access suspend`, `hil access restore` |
| Make or revoke a token | `POST /tokens`, `DELETE /tokens/{id}` | `hil token create`, `hil token revoke` |
| Make or revoke a personal token | `POST /auth/tokens`, `DELETE /auth/tokens/{id}` | `hil token create --url`, `hil token revoke --url` |
| Make or cancel an invitation | `POST /access/invites`, `DELETE /access/invites/{id}` | none |

A station on hold can't be requalified on its own: requalify the equipment it waits on. That
runs the equipment's check, then a canary on one station per hub port behind it.

Cancelling a queued run takes it out of the queue. Cancelling a running run stops its jobs at
once. They end `skipped` with the reason `cancelled`, and the run ends `incomplete`. Each
station the run held runs its canary before it takes another job. The run's record names who
cancelled it, and the audit log records it.

## Turn it off

The dashboard is a plug-in, on by default. To turn it off, set:

```yaml
dashboard: { enabled: false }
```

or leave it out of `HILLAB_PLUGINS`. With the dashboard off, `/ui` returns not found.

## Follow events from other tools

The dashboard follows `GET /events`, a stream of
[server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html) that
anything with a `read` token can read. The stream starts with a `snapshot` of everything the
caller may see, then sends `station`, `agent`, `queue`, `run` and `job` events as they change.
When you reconnect, you get a new snapshot.

`hil events [--url URL]` prints one JSON line per event. The [API reference](api.md) has the
details.

## Security

The pages contain no data. They are the same for everyone, and the data comes from the API with
your credential, under the same rules as the CLI. The pages load nothing from other sites: their
`Content-Security-Policy` allows only the coordinator itself. A page's writes carry the CSRF
header that logins require. The coordinator's build is told only to a caller with a
credential: the pages and the public health checks never say it.

If people use the dashboard from other machines, serve the coordinator over TLS
([HTTPS and webhooks](deploying.md#https-and-webhooks)), as you would for any token.

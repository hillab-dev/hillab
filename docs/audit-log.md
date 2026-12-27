---
description: What the coordinator's audit log records, how the monthly files are stored, and how to read them and check them against the results.
---

# The audit log

The daemon records who did what in `<home>/audit/`: approvals, overrides, drains, tokens,
leases, secrets, logins, runs started by a person or by CI, stations added, quarantined and
forgotten, and its own starts. It's on by default.

```yaml
audit:
  enabled: true      # false: nothing is written
  keep_days: 400
  rate_limit: 20     # best-effort events per kind and actor, per minute
  backend: files     # the default; or a plug-in's name
  options: {}        # a plug-in backend's own settings
```

The rest of this page is about the `files` backend. A plug-in can send events elsewhere
instead ([writing plug-ins](writing-plugins.md#audit-sinks)), but `hil audit` and `hil audit verify`
(`hil` is an alias for `hillab`) read only the files.

## How it's stored

The files are the record. There is one file per month, `audit-YYYY-MM.jsonl`, with one JSON
event per line. The directory is mode 0700 and the files 0600. Lines are only ever appended,
never changed. The daemon, and any CLI command that changes state while no daemon is running,
take turns through a lock.

Each line's `prev` field is the SHA-256 of the line before it, and a month's first line chains to
the previous month's last. When the daemon starts it checks the end of the log, and records
`audit.chain_broken` if the log was cut or changed. `hil audit verify` walks the whole chain
and exits 1 where it breaks. This catches an edited or truncated log. It can't stop the daemon's
own Unix user from rewriting all of it; only a copy on another machine protects against that.

Some events are required: approvals, overrides, drains, returns, tokens and secrets. If their
event can't be written (say the disk is full), the action isn't taken and the API answers 503
`audit_unavailable`. Other events are best effort. If one can't be written, the daemon logs a
warning and counts the drop in `/status`.

To keep the log from flooding, best-effort events are limited to `audit.rate_limit` a minute per
kind and actor (default 20). The rest become one `audit.suppressed` event with the counts.

Months whose last event is older than `audit.keep_days` (default 400; 0 keeps everything) are
deleted when the daemon starts and when a new month begins. The deletion is itself recorded as
`audit.pruned`.

When someone uses a [personal token](identity.md#personal-tokens), the event's `actor` is the person,
and `with_token` has the token's `id` and `name`.

The log never records secret values, token or session secrets, cookies or request bodies.

The index has an `audit` table over the files and refills it from them before each query, so
rebuilding the index loses nothing. To keep a copy off the machine, copy the directory from a
timer, for example `rsync -a <home>/audit/ backup:hillab-audit/`. Since the files are only
appended to, each copy just adds lines. [Backups](storage.md#backups) include the log, and the
[mirror](storage.md#mirroring-records-to-object-storage) uploads it.

## Reading it

```sh
hil audit --since 7d                       # the newest 100, as a table
hil audit --kind 'station.*' --lab bench
hil audit --actor github:alice --json      # or --jsonl: the lines as written
hil audit --run r_01JF...
hil audit verify
hil audit reconcile --since 30d
```

The filters are `--since` and `--until` (`7d`, `12h` or an ISO time), `--kind` (a kind or a
glob), `--actor` (a name or an id), `--run`, `--station`, `--lab`, `--project`, `--outcome` and
`--limit`. Over the API, `GET /audit` takes the same filters and needs the `admin` scope. It also
takes `after=<id>` to continue from a page's `next`, and `limit` up to 1000. A person who logs
in can read their project's or lab's events if their role allows it
([roles](identity.md#roles)).

## Checking it against the results

`hil audit reconcile` checks the log against the results tree. It lists each mismatch and
exits 1 if it finds any. It checks:

* Leases. Every attempt that held a station has a `lease.granted` and a `lease.released`, and
  every job's `lease.granted` has its attempt. They match on the run, the job and the attempt.
  An older lease event may name no attempt; any attempt of its job matches it.
* Approvals and overrides. Every approved run has a `run.approved` for its commit, before its
  first lease. Every override in a run's record has its `run.overridden`, and the reverse.
* Stations. Every drain, return, quarantine and requalify in a station's history has its
  `station.drained`, `station.returned`, `station.quarantined` or `station.requalified`.
* Secrets. Every secret an attempt's record says it received has its `secret.delivered` with the
  same names, and every `secret.delivered` has its attempt.

It reads only files, so it needs no daemon and no index, and it works on a restored backup. It
checks from the log's first event, or from `--since` if that's later. Months pruned by
`audit.keep_days` are gone, so records older than the log can't be checked; the command tells you
where the log starts.

Some gaps have an explanation and are listed as notes, not mismatches: a run still running, a
run lost by a restore or an index rebuild, a daemon that restarted while a run held a lease, and
an in-process run (`hil run` with no daemon) from before those were audited. `--json` gives
the same as one document: `checked` (counts by rule), `mismatches` and `notes` (each with its
rule, message and ids), and the window.

## What else is recorded

Other pages describe the events of their own area:

- Refused approvals, overrides and other refused actions: [who may approve and
  override](identity.md#who-may-approve-and-override).
- Logins, logouts and sessions: [sessions](identity.md#sessions).
- Cookies that open the report for a token: [the dashboard's report link](dashboard.md#report).
- Secrets set, removed, delivered and redacted: [secrets](secrets.md#the-audit-log).
- Agent names adopted and disowned:
  [agent names and their tokens](remote-agent.md#agent-names-and-their-tokens).
- What the holder of a lease did to the board, through an agent: `lease.used`, with the `action`
  (`flash`, `erase`, `reset`, `power on`, `power off`, `power cycle`, `console` or `forward`), the
  device's `role`, and for a flash its files' names and digests. What was typed on the console
  isn't recorded.
- What the log protects against, and the config digest: [security](security.md#the-audit-log).

---
description: Back up and restore a coordinator, choose SQLite or PostgreSQL for its index, and copy records to object storage.
---

# Storage and backups

A coordinator keeps its results as files in its home directory, and an index over them in SQLite
or PostgreSQL. This page covers what to back up, how to restore it, the index and its database,
and copying records to object storage.

## What to keep {#backups-disk-and-the-index}

The records under `results/` are the source of truth. Back up these paths; everything else is a
cache or can be derived.

| Path | What | Holds credentials |
| --- | --- | --- |
| `results/runs/`, `results/stations/`, `results/.store-id` | Records | |
| `audit/` | The audit log | |
| `config.yaml` | Configuration | |
| `tokens.json` | API tokens (hashed) | yes |
| `agents/` | Agents' stations and keys | yes |
| `auth/` | People's roles, suspensions and invitations (`access.json`), and names pinned to their provider ids (`pins.json`) | yes |
| `secrets/` | Secrets for trusted runs | yes |
| `approvals.json`, `triage.json` | Approved commits; known-issue links | |
| the inventory, if `inventory:` points outside the home | Stations | |

`artifacts/`, `work/`, `envs/`, `toolchains/` and `report/` are caches. The daemon keeps the
last `build_cache_size` build directories, and removes [old build artifacts](#old-build-artifacts).
Results are kept until you remove them: delete a run's directory, then
[rebuild the index](#rebuilding-the-index).

## Old build artifacts {#old-build-artifacts}

The files your builds produce (images, ELF files) are what grows fastest. Once a day, HIL Lab removes
a build's artifacts when they:

- haven't been used for 30 days, or
- are the least recently used, and all artifacts together take more than 20 GB.

Change either limit in `config.yaml`; `0` turns it off:

```yaml
artifacts: { keep_days: 30, max_gb: 20 }
```

Some artifacts stay whatever the limits, so the total can be over `max_gb` for a while:

- those used in the last day
- those of a run that hasn't finished
- those of a release, which is a run of a tag
- those of a run you chose to keep

Records, logs and reports are never removed. HIL Lab doesn't need a finished run's artifacts:
`hil repro` (`hil` is an alias for `hillab`) builds the job's commit again.

```sh
hil artifacts status              # the size, the limits and the runs you kept
hil artifacts prune --dry-run     # what would be removed now
hil artifacts prune --max-gb 5    # remove now, with another limit
hil artifacts keep r_01JF...      # keep this run's; --undo lets them go again
```

Run these on the machine whose artifacts they are. Coordinators, workers and agents each clean up
their own by their own `config.yaml`, at start and then daily. That includes the images and sources
the coordinator sent them. On a bench host with a small disk, such as a Raspberry Pi, set a lower
`max_gb`. Without a daemon, `hil run` does it, at most once a day.

## Backups {#backups}

Take one with `hil backup`:

```sh
hil backup                            # hillab-backup-<host>-<time>.tgz here
hil backup -o /backups/hl.tgz
hil backup -o - | age -r age1... > hl-$(date +%F).tgz.age
```

A backup is a tar.gz of everything in the table above. You take it online, while the daemon keeps
running. HIL Lab writes its files by atomic replace, so each file in the archive is a complete
version, and append-only logs (the audit log, station histories) are cut at their last complete
line.

The archive's first member, `MANIFEST.json`, records the HIL Lab version, the time, the host,
the index's backend (never its URL), the run count, the index's counts, each audit file's length
and last line's hash, and a sha256 for every file.

| Option | |
| --- | --- |
| `-o FILE` | Written as `FILE.partial` (mode 0600) and renamed when complete. It can't be inside the home. |
| `-o -` | Write to stdout, for a pipe (refused on a terminal) |
| `--no-secrets` | Leave out the secrets' values (`secrets/*/*.value`); the manifest says so. Set them again after a restore. Everything else stays in: tokens' hashes, agents' keys, login pins and `config.yaml`. If `config.yaml` holds a credential itself instead of `env:NAME`, the backup warns on stderr and in the manifest. |
| `--with-artifacts` | Also include `artifacts/` (build outputs; large, and rebuilt by rerunning) |
| `--json` | Print the file's `path`, its file and run counts, what was left out, and any warnings |

A backup never contains the index, sockets, locks, caches or `work/`. The index is derived, and
a dump of it would bring back another machine's queue and leases, so a restore rebuilds it
instead.

A backup does hold tokens' hashes, agents' keys and, unless you pass `--no-secrets`, secrets'
values. Encrypt it before it leaves the machine. HIL Lab doesn't encrypt it for you; put `age`
or `gpg` in the pipe.

[`deploy/systemd/hillab-backup.timer`](https://github.com/hillab-dev/hillab/blob/main/deploy/systemd/hillab-backup.timer)
and its service take a backup once a day into `/var/lib/hillab-backups`. They keep the newest
`KEEP` finished archives (14 by default, at least 1), delete `.partial` files a failed run left
behind after a day, and encrypt each archive with `age` when `AGE_RECIPIENT` is set in
`/etc/hillab/backup.env`. Copy the archives off the machine with whatever tool you already use;
a backup on the same disk doesn't protect you from losing that disk. In a container, run
`docker exec hillab hil backup -o - > hl.tgz`.

## Restore {#restore}

Run the restore the way the service runs. Use the service's user, or the files come back owned
by root and the service can't read them. Use its environment too, or without
`HILLAB_INDEX_URL` it restores into a SQLite index the service never reads. With the
[system unit](deploying.md#a-system-service), `systemd-run` gives you both:

```sh
sudo systemctl stop hillab             # nothing may write the home meanwhile
sudo systemd-run --pipe --wait --quiet -p User=hillab -p Group=hillab -p UMask=0077 \
  -p EnvironmentFile=/etc/hillab/env -E HILLAB_HOME=/var/lib/hillab \
  /opt/hillab/bin/hillab restore - < hl.tgz
#   encrypted: age -d -i key.txt hl.tgz.age | sudo systemd-run --pipe ... restore -
sudo systemctl start hillab
```

With the [container image](deploying.md#the-image), stop the daemon's container and run the same
image with the same volume and environment:

```sh
docker stop hillab
docker run --rm -i -v hillab:/var/lib/hillab --env-file hillab.env \
  ghcr.io/hillab-dev/hillab:0.24 restore - < hl.tgz
docker start hillab
```

`hillab.env` holds what the daemon's container gets (`HILLAB_INDEX_URL=...`, mode 0600). If you
use `HILLAB_INDEX_URL_FILE`, mount the same secret file instead.

A restore goes into an empty home and an empty index. It refuses (exit 2) a home that has any of
the files a backup keeps, an index database with any HIL Lab table, or a home whose daemon is
running. `--force` empties both first: the home's kept files and every HIL Lab table are deleted.

A restore takes these steps, in order:

1. It extracts the archive into a staging directory inside the home and checks every file's
   sha256 against the manifest. It refuses absolute names, `..`, links and devices (tarfile's
   `data` filter plus a check of its own). It also refuses any file outside the paths a backup
   keeps: the table above, an inventory inside the home that the manifest names, `external/N/`,
   and `artifacts/` with `--with-artifacts`. Never the index, `work/` or a cache. A bad archive
   puts nothing in place (exit 1).
2. It checks that nothing in the home is in the way, such as a directory where a file should go
   or the reverse (exit 2, nothing changed). Then it moves the files in, copying them if the
   staging directory and their destination are on different file systems, and sets owner-only
   modes on `audit/`, `secrets/`, `auth/`, `agents/`, `tokens.json` and `config.yaml`. If a move
   fails midway (a full disk, say), it reports "home partially restored" and what failed
   (exit 1). Fix the problem and restore again with `--force`.
3. It finishes as `error` the runs that were queued or running when the backup was taken
   ("interrupted: restored from a backup taken at ..."), since their processes are gone.
4. It rebuilds the index from `results/`, refills the audit log's index and verifies its chain.
5. It compares the index's counts with the manifest's, allowing for runs that were writing while
   the backup was taken.
6. It records `home.restored` in the audit log.

Any failed check exits 1 and says which check failed. If `home.restored` can't be recorded, the
home stays restored, and the command says so and exits 1. An inventory that lived outside the
home is restored under `<home>/external/`, and the command tells you where to put it back.

Because the index is new, the poller has forgotten which commits it saw. Its first poll of each
repo records where the refs are and starts nothing.

### Check who has access {#check-who-has-access}

A backup holds the roles, suspensions and tokens of the day it was taken. Restoring it can give
access back to someone who lost it since, and it loses any later suspension. `hil restore` lists
who has a role, who is suspended, who an invitation let in, and the tokens. Open invitations in the
backup are dropped, since one may have been used or cancelled in the meantime. Check that list
before you start the coordinator. To take a role away or suspend someone again, run these as the
service's user (with the system unit, use [`hillab-admin`](deploying.md#running-commands) in place of
`hil`):

```sh
hil access revoke g_01JF...                       # an id from the list
hil access suspend github:id/583231 --reason "left in March"
hil token list                                    # then: hil token revoke NAME
```

After a restore, suspend people by id until they log in again. The list of who has logged in is in
the index, so it starts empty.

### Practise a restore

A backup you have never restored might not work. After each upgrade, and at least once a quarter,
restore the latest backup on another host into an empty home (and an empty PostgreSQL database,
if you use one), start the daemon there with `--no-poll` so it doesn't act on your repos, and
check:

- `/readyz` answers 200.
- `hil audit verify` finds the hash chain intact.
- `hil status` shows the same runs and stations as the original, and drained and quarantined
  stations are still drained and quarantined.
- One of your tokens still works.

Then delete the test home.

## Rebuilding the index

The index is derived from the files. After a restore, or if the index is ever lost or corrupt,
stop the daemon and rebuild it:

```sh
hil index rebuild               # refuses while the daemon runs
hil index rebuild --check       # compare the index with the records; changes nothing
```

A rebuild reads `results/` and `audit/`. Stations keep the state their history ends in, so
quarantined and drained stations stay that way, while health starts over. The queue isn't in the
records, so runs left queued or running are finished as `error` ("lost: the coordinator was
restored or its index rebuilt while this run was ..."). Logins are kept. `hil report
--rebuild-index` does the same rebuild before generating the report.

A `run.json` or record that can't be read is skipped and listed, and the rest is rebuilt. A
rebuild that stops halfway (a crash, Ctrl-C) leaves a mark in the index, and the daemon and
`hil run` refuse the index until `hil index rebuild` finishes. A rebuild pointed at
another results tree's index also drops that index's logins.

The index remembers which results tree it belongs to (`results/.store-id`). If the daemon is
pointed at another home's index (a copied `HILLAB_INDEX_URL`, say), it refuses to start. Rebuild
the index, or point it at the right database.

## PostgreSQL {#postgresql}

SQLite is the default and needs nothing. For a busier coordinator, or to keep the index on a
database server, use PostgreSQL 16 or newer, and install HIL Lab with the `postgres` extra
(`hillab[postgres]`). The URL holds a password, so keep it out of `config.yaml`. Set
`HILLAB_INDEX_URL`, or put the URL in a file and set `HILLAB_INDEX_URL_FILE` (useful with
systemd credentials or container secrets). Don't set both.

```sh
HILLAB_INDEX_URL=postgresql+psycopg://hillab:PASSWORD@db.lan/hillab
```

```yaml
store:
  pool_size: 10        # connections kept open (PostgreSQL only)
  max_overflow: 20     # more, while busy
  connect_wait: 60s    # how long the daemon waits for the database at start
```

To move from SQLite:

1. Let the queue empty (check with `hil status`), then stop the daemon.
2. Set `HILLAB_INDEX_URL` (or `HILLAB_INDEX_URL_FILE`) in the daemon's environment.
3. Run `hil index rebuild`.
4. Start the daemon.

Only one coordinator writes to a database at a time. A second daemon with the same URL refuses
to start, which catches, for example, a restored copy started while the old one still runs. The
daemon holds a session lock on a connection of its own, with TCP keepalives, and checks it every
30 seconds. If the connection or the lock is gone (the database restarted, a link was cut), the
daemon logs that and exits non-zero. systemd restarts it and it takes the lock again, or refuses
to start if another coordinator took it in the meantime.

Connect to PostgreSQL directly or through a session-mode pooler. PgBouncer in transaction mode
isn't supported, because the session lock needs a session that stays open.

## Mirroring records to object storage

The daemon can copy records to a bucket on AWS S3 or on another server that speaks the S3 API. The
records stay on the coordinator's disk; the bucket is an off-site copy.

```yaml
store:
  mirror:
    url: s3://hillab-records/lab1      # bucket and prefix
    endpoint: https://s3.lan:9000      # leave out for AWS
    region: us-east-1
    path_style: true                   # false: bucket.endpoint addressing
    access_key: env:HILLAB_S3_KEY      # env:NAME or file:/path, never the value
    secret_key: file:/etc/hillab/s3-secret
    ca_file: /etc/hillab/s3-ca.pem     # a private CA, if any
    interval: 1m                       # finished runs
    history_interval: 5m               # station histories and the audit log
    backend: s3                        # the default; or a plug-in's name
```

`backend` picks what the mirror writes to. Only `s3` is built in. A plug-in can add another,
and reads its own settings from `options:` ([writing plug-ins](writing-plugins.md#mirrors)). The
rest of this section describes `s3`.

Every `interval`, the daemon uploads each finished run: every file of it, then its
`MANIFEST.json` last, which lists each file's size and SHA-256. It then marks the run done
locally in `.mirrored.json` in the run's directory. If a run changes later (an override, say),
only what changed goes up again. The new manifest is sent first as `MANIFEST.next.json`, so a
restore still checks out if the upload is cut short. Station histories and the audit log's month
files are uploaded whole when they change.

Secrets, tokens, logins, agents' keys and the configuration are never uploaded. A run waits
while any of its attempts that had secrets hasn't been redacted yet; before the mirror starts,
the daemon redacts whatever a stopped daemon left behind. Deleting a run locally doesn't delete
it from the bucket. Files over 5 GiB are skipped with a warning and listed in the manifest's
`skipped`.

The mirror writes the results tree's id to the bucket prefix (`store-id`) and refuses a prefix
that holds another tree's, so give each coordinator its own prefix. If the bucket is down (a
server or connection error), the sweep stops until the next interval. If the bucket refuses a
particular run (say, a key it won't accept), that run is listed with the reason and the others
carry on.

`hil store status` (or `GET /store`, admin scope) shows the backend, schema version, store id,
the index's counts and the mirror's state: runs pending, the last success and the last error,
and the runs that failed and why.

### Restore from the bucket

To restore from the bucket into a new home, copy `config.yaml` there (it says where the bucket
is), then:

```sh
hil store pull --home /new/home        # refuses a used home; --merge to add to one
hil index rebuild --home /new/home
```

Without `--merge`, `store pull` wants a home with no runs, no station histories and no audit log.
A home whose daemon has started even once already has an audit log, so pull into a new home and
start its daemon afterwards, or use `--merge`. A pull never overwrites a file the home already
has. A run is restored only if its manifest is in the bucket, is well formed, and every file
matches it. Other runs are listed as skipped: an upload that never finished, or a damaged object
or manifest. Files the mirror never uploaded (over 5 GiB) are listed per run. The bucket holds
only records and the audit log. Tokens, agents, secrets and logins have to come from a
[backup](#backups).

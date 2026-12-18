# 0017 · Fair share, the production store, operations, history

Status: accepted by the maintainer (Dec 14 2026), with section 6's defaults. Built in
0.16.0 (Dec 14 2026); the restore drill passed the same day. Settles D45 and D46 of the [Phase 3 plan](../plans/phase3_plan.md) for
milestone M5, and its history-and-timeline item (the Allure row of [0013](0013-phase2b-review.md)).
Builds on [0014](0014-labs.md) (labs and projects), [0015](0015-workers-and-sandbox.md) (the
coordinator runs no project code) and [0016](0016-identity-secrets-audit.md) (principals, roles,
the audit log). How the work is split is in the [M5 plan](../plans/m5_plan.md).

Drafted in four parts from the code (fair share, the store, operations, history), each checked
against the source; section 6 lists the choices the maintainer confirms.

## 1. Fair share (D45)

**Today.** Run admission (`Index.claim_next`) is `priority desc, enqueued_at asc`, and the
`queue` table has no project, so a project that queues ten nightlies first takes every run slot
(`daemon --max-runs`, default 4). Stations are arbitrated by `StationBook.want/_outranked` on
`(priority, -since)`: within a class, the oldest job wins, whatever its project. Lease reuse
(`_take_hold`) skips arbitration. Worker slots (`workers.*`) are per run, not per coordinator.

1. **Two places are fair-shared, both within a priority class:** run admission and station
   arbitration. A higher class always goes first, as today. No preemption.
2. **Station time** is the seconds a station is owned by a job of project P, from `acquire` to
   `release` (a multi-node hold and a lease-reuse hold count for P). Canaries, requalification
   and people's interactive leases are charged to nobody. Local-directory runs are the
   pseudo-project `(local)`.
3. **Usage per (lab, project), decaying** with half-life `scheduling.half_life` (default `1h`),
   plus the running time of stations P owns now. A project's share on lab L is
   `usage(L, P) / repos[].share` (weight, default 1).
4. **Station arbitration**: of the waiters for a free station in lab L, the largest key wins:
   `(priority, own(L, P), -share(L, P), -since)`, computed at `acquire`. `own` is 1 when P is
   in the lab's `own_projects`: a lab's own projects come first on its stations, within a
   class only. With one project, or `fair_share: false`, this is today's key.
5. **Admission**: within the top class present, the queued run with the smallest
   `(running_runs(P)/w, total_usage(P)/w, enqueued_at)` is claimed. Counting running runs stops
   a project whose runs all wait for stations (usage 0) from taking every slot. `queue` gains a
   `project` column.
6. **Lease reuse yields**: `_take_hold` hands a held station to its run's next job only if no
   other project's waiter outranks it; otherwise the hold ends and the station is arbitrated.
7. **Usage survives restarts** without a new table: the daemon seeds it at start from the
   index's attempts of the last 8 half-lives (station, start, duration, project), which
   `Index.rebuild` restores. The live ledger is in memory and exact; the seed approximates.
8. **Worker slots are not fair-shared in M5**: they are per run, so fair admission already gives
   each project builds and sims at its rate. A coordinator-wide slot pool is later.
9. **Visible**: `GET /status` (and `jigworks status`) gains `share`: per project its weight,
   usage per lab, running and queued runs, filtered for restricted callers like the queue. Queue
   rows carry `project`; a job held back says why in its `waiting` event ("nrf-a goes to
   project esp first (fair share)").

Config: `scheduling: {fair_share: true, half_life: 1h}`, `repos[].share: 1`,
`labs[].own_projects: []` (each a configured project the lab allows; config error otherwise).

## 2. The store (D46, first half)

**Today.** `records/index.py` is SQLAlchemy Core over SQLite (default) or PostgreSQL
(`JIGWORKS_INDEX_URL`); CI runs the suite on both. Schema changes are ad hoc (`ADDED_COLUMNS`),
every opener rewrites the version, and a newer index is silently downgraded. `Index.rebuild`
restores runs, jobs, attempts and station events from the record files, but puts every station
back to `ready` (a quarantined or drained station returns to service), leaves queued and running
runs stuck, and `jigworks report --rebuild-index` runs it without the writer lock, under a
running daemon. The results tree is used by path everywhere (attempts, sandboxes, remote jobs,
the API's file responses).

1. **PostgreSQL is the reference store; SQLite stays the default and a full backend.** Nothing
   depends on the backend but pool settings. Moving to PostgreSQL: empty queue, stop, set the
   URL, `jigworks index rebuild`, start.
2. **The URL stays in the environment** (it may hold a password): `JIGWORKS_INDEX_URL`, or new
   `JIGWORKS_INDEX_URL_FILE` (systemd credentials, container secrets); both set is an error.
3. **Versioned, forward-only migrations** in `records/migrations.py` cover every table on the
   index engine (index, audit, sessions), under a lock (`pg_advisory_xact_lock` or SQLite's
   `BEGIN IMMEDIATE`). A newer stored version is refused ("written by a newer Jigworks: upgrade,
   or rebuild"). Readers don't write the version when it's current. New indexes on existing
   tables are created by the migration step too. M5's changes are one version (3): `queue.project`,
   history's indexes, `meta.store_id`.
4. **The index knows its results tree**: `results/.store-id` (a ULID, made by `Home.ensure`) is
   kept in `meta.store_id`; the daemon refuses an index of another tree.
5. **One writer per database**: on PostgreSQL the writer lock also holds a session advisory lock,
   so a restored and an old coordinator can't both write one database. Several coordinators are
   later.
6. **Pool** (PostgreSQL): `store.pool_size` 10, `store.max_overflow` 20; the daemon waits up to
   `store.connect_wait` (60 s) for the database at start.
7. **`jigworks index rebuild [--check]`** is a command of its own: it takes the writer lock (and
   so does `report --rebuild-index`), batches per run, keeps sessions, clears and refills the
   audit tables from `audit/`. `--check` builds into a scratch SQLite and compares counts.
8. **Rebuild restores what the files say**: a station's state from the last entry of its
   `history.jsonl` (quarantined and drained stay so; health resets). Runs whose
   `run.json` is `queued` or `running` with no queue row are finished as `error`, file first,
   with "lost: the coordinator was restored or its index rebuilt while this run was <state>"
   (`settle_unfinished`, used at daemon start and by restore). Leases and sessions don't
   survive (people log in again); a repo's first poll after a restore triggers nothing.
9. **Records stay a local directory; object storage is a mirror**, not a backend under
   `ResultsTree` (that would reach every path-based writer: a rewrite of attempts). With
   `store.mirror` set, a daemon thread uploads each finished run (every file, `MANIFEST.json`
   last, a `.mirrored.json` marker after), re-uploads a run whose `run.json` changed (an
   override: the new manifest goes up first as `MANIFEST.next.json`, then the changed files,
   then `MANIFEST.json`, and `store pull` accepts a file matching either, so an upload cut
   short still restores; amended after review), and uploads station histories and audit files
   when they change. A run whose attempts aren't redacted yet (`.secrets-*` or `.record-*`
   markers) waits, and the mirror starts only after the daemon recovers such leftovers. Never
   mirrored: secrets, tokens, pins, agents, config. Deletions aren't mirrored. Serving old
   runs from the bucket (local eviction) is later.
10. **A small S3 client in the standard library** (`store/s3.py`: SigV4, PUT, GET, HEAD, list;
    path-style or virtual-host; `ca_file`), tested against AWS's SigV4 vectors and an S3
    server in CI (RustFS: MinIO stopped publishing free images; amended at integration). No
    boto3.
11. **`jigworks store pull [--merge]`** restores a bucket's runs (each only if its manifest's
    hashes match) and audit into a home; `jigworks store status` and `GET /store`
    (`need("store.read")`, admin) show backend, schema version, store id, counts and the
    mirror's lag.
12. **What must be kept is one function**, `store.durable(home, config)`: records
    (`results/runs`, `results/stations`, `.store-id`), the log (`audit/`) and state
    (`config.yaml`, `tokens.json`, `agents/`, `approvals.json`, `triage.json`, `auth/`,
    `secrets/`, an inventory outside the home), with `secrets/`, `tokens.json`, `agents/` and
    `auth/` marked sensitive. Everything else is cache or derived. The backup command and the
    docs use it (`docs/operating.md` omitted `secrets/` and `auth/pins.json` until now).

Config: `store: {pool_size, max_overflow, connect_wait, mirror: {url: s3://bucket/prefix,
endpoint, region, path_style, access_key: env:…, secret_key: env:…, ca_file, interval: 1m,
history_interval: 5m}}`; with no `store:`, nothing changes.

## 3. Operations (D46, second half)

**Today.** With `execution.local: false` the coordinator needs no toolchains (only git, and ssh
for `git@` URLs). It runs as a user unit from the bench guide; there's no image, no health route,
no readiness signal, and backups are a list of paths in `docs/operating.md`.

1. **Coordinator only.** The image and unit run `jigworks daemon` with `execution.local: false`.
   Agents and workers keep their own installs (USB, toolchains, Podman).
2. **The image** `ghcr.io/jigworks-dev/jigworks` (amd64, arm64): `python:3.12-slim-bookworm` by
   digest, the release's own wheel as `jigworks[postgres]`, git, openssh-client, ca-certificates,
   tini; user `jigworks` (uid 10001); `JIGWORKS_HOME=/var/lib/jigworks` a volume; port 8470;
   `HEALTHCHECK jigworks health --ready`. Built by an `image` job in the release workflow; tags
   `X.Y.Z`, `X.Y`, `latest`. Signing and attestation are M7 (D48). An example `compose.yaml`
   (coordinator, PostgreSQL, Caddy).
3. **`jigworks daemon --listen HOST:PORT`** overrides `api.listen`.
4. **A system unit** `deploy/systemd/jigworks.service`: user `jigworks`, `StateDirectory`,
   `EnvironmentFile=-/etc/jigworks/env` (0600), `Type=notify`, `Restart=on-failure`, and
   systemd's hardening (`ProtectSystem=strict`, `NoNewPrivileges`, `PrivateDevices`, no
   capabilities, a syscall filter...). The bench guide's user unit stays for one-machine labs.
5. **sd_notify**: `READY=1` once `start()` returns, `STOPPING=1` on stop (stdlib; nothing without
   `NOTIFY_SOCKET`).
6. **Health**: `GET /healthz` and `GET /readyz`, public (no `need()`), codes only: `starting`,
   `stopping`, `index` (SELECT 1 failed or slow), `audit` (the sink can't write).
   `jigworks health [--ready] [--url]` exits 0 or 1.
7. **`jigworks backup [-o FILE|-] [--no-secrets] [--with-artifacts]`**: a tar.gz of
   `store.durable()`'s paths with a `MANIFEST.json` first (version, time, host, backend kind but
   never the URL, counts, each audit file's length and last hash, a sha256 per member), taken
   **online** (files are written by atomic replace; audit files are cut at the last complete
   line). The index is never backed up: it is derived, and a database dump would bring back
   queues and leases of another machine's processes.
8. **`jigworks restore FILE [--force]`**: takes the writer lock; refuses a home or index that
   isn't empty unless `--force` (which drops all Jigworks tables); extracts with tarfile's `data`
   filter and checks hashes; sets modes; `settle_unfinished`; `index rebuild`; refills and
   verifies the audit log; compares counts with the manifest; records `home.restored`, a new
   required audit event.
9. **Encryption is outside Jigworks**: pipe through `age` or `gpg`
   (`jigworks backup -o - | age -r … > …`). A `jigworks-backup.timer` example keeps a count of
   daily archives.
10. **Webhooks through a proxy**: `/hooks` stays public and signature-checked; the docs add a
    proxy that serves only `/hooks` on a public name, with a body limit, while the API stays
    private.
11. **The restore drill** (criterion 8) is a script, `tests/bench/restore_drill.sh`, and an
    integration test that runs in CI on SQLite and PostgreSQL: backup while a daemon runs (a
    drained and a quarantined station, a token, an approval, a secret, a queued run), restore
    into a fresh home and database, and check counts, station states, the token, `audit
    verify`, `home.restored`, the queued run `error`, `/readyz` 200, and no trigger on the first
    poll.

## 4. History and the timeline

**Today.** The static report (`jigworks report`) has a per-test history and a timeline, built
from the index with no filters and no principal; history is keyed by the plan's name (which a PR
can change), so two repos with one plan name mix. Lease-reuse holds log no station event, so the
timeline can't show a station held between jobs. Soaks were tallied by scripts over `run.json`.

1. **One query layer**, `records/history.py` (`test_history`, `test_summary`, `timeline_data`),
   returning plain data; the API, the CLI, the MCP server and the static report all use it.
2. **History is keyed by policy project** (`config.project_of(run.repo)`, never the plan name):
   one series per (project, variant, target).
3. **Filters**: project, lab, station, ref, event, since/until (ISO or `24h`, `7d`), run ids, and
   a limit per series (50, at most 500), newest first, with `truncated`.
4. **The summary replaces the soak tally**: per series, runs, passed, failed, broken, pass rate,
   first-try passes, retried, flaky, duration, per-station counts; a run tally; with
   `failures=true`, every non-passing job with its reason, station, attempts and diagnoses.
5. **Measurement trends**: each row carries the final attempt's numeric measurements (up to 20
   names per series; `measurement=` selects others).
6. **The timeline shows station use**: attempt bars per lane, state bands per station from its
   events (`leased`, `resetting`, `held`, `restoring`, `suspect`, `quarantined`, `drained`), and
   busy and held seconds per lane. Default window 24 h, at most 7 days and 5000 attempts.
7. **Holds become events**: `hold`, `hold_end` and `known_good` station events, in
   `history.jsonl` and the index like the others (so a rebuild keeps them). Older holds stay
   visible only as "lease reused".
8. **Visibility follows 0014/0016, in SQL**: a caller sees a job if it may read the run's project
   or the job ran on a station of a lab whose jobs it may see; on a station it can see, another
   project's job shows as a redacted `busy` bar (lane and times only); a test with nothing
   visible is 404. Admins and the Unix socket see everything.
9. **Routes** (all `need("read")`): `GET /tests` (the summary), `GET /tests/{test_id}/history`
   (`~` for `/` in the id, as for stations), `GET /timeline`. **CLI**: `jigworks history [TEST]
   [--failures] [--runs FILE] [--since 7d] ... [--url] [--json]` and `jigworks timeline`, from
   the index locally or through the API with `--url`. **MCP**: `test_history`,
   `station_timeline`. No `jigworks soak`; the submit-and-wait loop stays a script.
10. **The static report** stays whole and unfiltered (the operator's view), splits test pages by
    project, and shows held and restoring bands.
11. **`GET /runs?project=`** filters by policy project too, like the new routes (today it
    filters by plan name).

## 5. Rejected

| Alternative | Why not |
| --- | --- |
| Fair share by job count | A 2-minute job and a 2-hour ptest would cost the same |
| A persisted usage table | More schema; `Index.rebuild` would lose it anyway (it isn't in records) |
| Stations-only fair share | Admission would still let one project fill every run slot |
| Object storage as a backend under `ResultsTree` | Reaches every path-based writer: a rewrite of attempts |
| boto3, fsspec, minio-py | 80 MB or more, or another vendor dependency, for four calls |
| Alembic | A dependency and `env.py` for an index that rebuild can recreate |
| Backing up the database (`pg_dump`) | The index is derived; a dump brings back another machine's queues and leases |
| Re-enqueueing unfinished runs at restore | `run.json` doesn't hold the whole request; the commit may have moved |
| Toolchains in the image | The worker's job since 0015, and ~10 GB |
| A user unit with linger for production | No hardening, tied to a person's account |
| Authenticated health routes | Orchestrators and proxies hold no token |
| Built-in backup encryption | A key in the same home protects nothing; `age` exists |
| History keyed by plan name | A PR can change it, and two repos mix |

## 6. The maintainer's choices (defaults proposed)

1. **Fair share**: usage per (lab, project) for stations and summed for admission; half-life
   1 h; a lab's `own_projects` first within a class only; worker slots not fair-shared in M5.
2. **Records**: a built-in mirror to S3-compatible storage (rather than documenting `rclone
   sync`); serving old runs from the bucket is later.
3. **Unfinished runs** at a restore or rebuild end as `error`, not re-enqueued.
4. **The reference coordinator** stays on the Lenovo, moving from the user unit to the system
   unit with PostgreSQL 16 from Ubuntu's archive on the same machine. The drill restores the
   Lenovo's backup onto homelab, in the container image with its own PostgreSQL container, and
   tears it down. The S3 mirror's bucket on the bench: a RustFS container on homelab (MinIO
   stopped publishing free images; the maintainer chose RustFS at integration), limited in CPU
   and memory.
5. **Webhooks on the bench** keep polling unless a public name exists; webhooks stay proven by
   CI's signed replays.
6. **History**: split by policy project; another project's job on a visible station as a
   redacted `busy` bar; no `jigworks soak`; `GET /runs?project=` aligned to policy projects.
7. **Backups** are encrypted by piping through `age`, not built in.

## 7. Later

Preemption; a coordinator-wide worker slot pool; several coordinators on one database (`FOR
UPDATE SKIP LOCKED`); serving evicted runs from the bucket; multipart uploads over 5 GiB;
client-side encryption of the bucket; storing whole requests so queued runs survive a restore;
launchd for macOS coordinators; a lane per worker on the timeline; a live dashboard (Phase 4).

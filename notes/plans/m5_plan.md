# Phase 3 M5 · How the work runs in parallel

> **Retired (Dec 25 2026).** A record of its time: done, and no longer updated. Open work is in
> [GitHub issues](https://github.com/hillab-dev/hillab/issues).

M5 is "Fair share and the production coordinator" in the [Phase 3 plan](phase3_plan.md): D45
(fair share), D46 (PostgreSQL as the reference store, records mirrored to object storage, an
image, a system unit, backup and restore) and the per-test history and station timeline. The
design is [decision 0017](../decisions/0017-fair-share-and-production-store.md). It runs the way
[M4](m4_plan.md) did: a serial skeleton, four streams in parallel worktrees, serial merges,
then independent review and the bench.

## 1. The shape

```
 Stage 0  decision 0017 ──► maintainer approves             (drafted by 4 agents in parallel: done)
 Stage 1  skeleton on main: every shared file changed once   (serial, one commit)
 Stage 2  ┌ F fair share ┐ ┌ S store ┐ ┌ O operations ┐ ┌ H history ┐   (parallel, worktrees)
 Stage 3  merge S, F, H, O one at a time, full checks after each    (serial)
 Stage 4  ┌ review F..H ┐ (independent reviewers) + the bench, the restore drill
```

## 2. Stage 1 · The skeleton (one commit on main)

Everything two streams would touch, changed once, with interfaces that work or do the minimum:

- **`home.py`**: `SchedulingConfig` (`fair_share`, `half_life`), `RepoConfig.share`,
  `LabConfig.own_projects` (with its checks), `StoreConfig` (pool, `connect_wait`, `mirror`);
  `Home.index_location` reads `JIGWORKS_INDEX_URL_FILE`; `Home.ensure` makes
  `results/.store-id`.
- **`records/migrations.py`**: the migration list and `migrate(engine)` with the version check,
  the lock, and index creation on existing tables; migration 3 adds `queue.project`, history's
  indexes and `meta.store_id`. `Index.__init__` calls it. Fair share and history add nothing to
  the schema after this.
- **`records/index.py`**: stub methods with their final signatures, each stream filling its own:
  `claim_next(rank=None)`, `enqueue(..., project=None)`, `station_usage(since)` (F);
  `rebuild` batching and station states, `settle_unfinished` (S); `history_jobs`,
  `attempts_between`, `station_events_between`, `distinct_repos` (H).
- **`store/__init__.py`**: `durable()` in full (it's small; S and O both use it), `store_id()`.
- **`sched/stations.py`**: `StationBook.note()` and the `hold`, `hold_end`, `known_good` events
  at the engine's hold points; `want(..., project=None)` (the argument, unused until F).
- **`sched/daemon.py`**: one call into each stream's module at the right points, so the streams
  edit their own files: `fairshare.attach(daemon)` at start and a rank for `claim_next`;
  `store.on_start(daemon)` (writer advisory lock, lost runs, the mirror thread) and
  `store.on_stop`; `ops.ready(daemon)` / `ops.stopping(daemon)` (sd_notify, readiness).
- **`api/visibility.py`**: `project_of`, `lab_of`, `sees_station`, `sees_job_on_station` moved
  out of `create_app` unchanged, so routers can share them.
- **`api/app.py`**: includes `api/history_routes.py`, `api/store_routes.py`,
  `api/ops_routes.py` (empty routers); `policy.py` gains `store.read`; the route-policy test
  lists `/healthz` and `/readyz` as public.
- **`cli/__init__.py`**: registers `index`, `store`, `backup`, `restore`, `health`, `history`,
  `timeline` (stubs in each stream's file); `daemon --listen`.
- **`audit/events.py`**: the required kind `home.restored`.
- **`changes/`**: each stream's changelog entry, folded in at the end. Generated files
  (`schemas/`, `docs/api.md`) are regenerated only at integration.

The full suite must pass on the skeleton before any stream starts.

## 3. Stage 2 · Four streams

Each is a background agent with its own worktree and `uv sync`, a brief listing the files it
owns, the skeleton interfaces it must not change, its tests and what "done" means. A stream
that needs a file it doesn't own stops and reports.

| Stream | Owns | Done when |
| --- | --- | --- |
| **F · Fair share** | `sched/fairshare.py`; `StationBook` arbitration in `sched/stations.py`; `_pick_station(s)` and `_take_hold` in `sched/engine.py`; F's index methods; status output in `cli/daemon.py` | 0017 §1: the deterministic criterion-7 simulation and the fake-lab load test pass on SQLite and PostgreSQL; `fair_share: false` reproduces today's order |
| **S · Store** | `records/migrations.py` beyond migration 3; `store/` (`s3.py`, `mirror.py`, `pull.py`); S's index methods (`rebuild`, `settle_unfinished`, pool, store id); `cli/store.py` (`index`, `store`); `api/store_routes.py`; `audit/store.py` clear; the MinIO job in CI | 0017 §2: migrations, the writer lock, rebuild keeping station states, the mirror and `store pull` against a fake S3 and MinIO, SigV4 vectors |
| **O · Operations** | `ops/` (backup, restore, manifest, health), `util/sdnotify.py`, `cli/ops.py`, `api/ops_routes.py`, `deploy/` (Containerfile, systemd units, compose), the `image` jobs in CI and release, `docs/deploying.md`, `tests/bench/restore_drill.sh` | 0017 §3: the restore drill test passes on SQLite and PostgreSQL; the image builds and runs healthy in CI; `systemd-analyze verify` passes |
| **H · History** | `records/history.py`, H's index methods, `api/history_routes.py`, `cli/history.py`, `report/history.py`, `report/generate.py` and templates, `mcpserver.py` tools, `/runs?project=` | 0017 §4: queries on both backends, visibility tests per role and token, the lease-reuse timeline on the fake lab, CLI local and `--url` identical |

O uses S's `settle_unfinished` and `rebuild` through the skeleton's signatures; until S merges,
O's tests run against the skeleton's minimal versions (which already rebuild as today).

**Checks inside a stream:** ruff, pyright, the stream's tests and the unit suite; the full suite
once at the end, at most two at a time on the Mac.

## 4. Stage 3 · Integration

Merge order: **S** (the store everything else reads), **F**, **H**, **O** (its drill exercises
the others). After each: the full suite, pyright, ruff, `mkdocs --strict`. Then regenerate the
schemas and the API reference, fold `changes/`, and write the docs: fair share in
`operating.md`, `deploying.md`, history and timeline.

## 5. Stage 4 · Review and the bench

- **Four independent reviewers**, one per stream, given the diff and 0017, not my conclusions:
  correctness of the arbitration keys and the admission rank, migrations and locks on both
  backends, the tar filter and restore's refusals, the visibility predicates (a history or
  timeline that leaks another project's jobs).
- **The bench** (each machine step with the maintainer's OK where it changes services):
  - the Lenovo coordinator onto PostgreSQL 16 and the system unit (a backup, then restore into
    `/var/lib/jigworks`); agents reconnect; nightlies and a trusted run with its secret pass;
  - the mirror to a RustFS bucket on homelab;
  - fair share: two demo repos' nightlies at once (admission), and a contended board for an
    hour (stations, about 1:1, then 2:1 with `share: 2`);
  - history replacing a soak's script tally; the timeline showing lease-reuse holds;
  - **the restore drill** onto homelab in the image (criterion 8), recorded as JSON.

## 6. Needs from the maintainer

| What | Needed by |
| --- | --- |
| Approve decision 0017 (its section 6 defaults, or changes) | Stage 1 |
| OK to install PostgreSQL 16 on the Lenovo and move the coordinator to a system unit | Stage 4 |
| OK for a RustFS container on homelab (the mirror) and the drill's containers there | Stage 4 |

## 7. Cost and risk

- **Agents**: 4 drafted 0017; 4 streams; 4 reviewers. Stage 2's agents run for hours.
- **Disk**: four worktrees with venvs, about 1.2 GB (the Mac has 15 GB free), removed after
  each merge.
- **The skeleton is the risk**: `index.py`, `daemon.py` and `stations.py` are touched by three
  streams. The skeleton puts every signature and call site in place first; a stream that finds
  one wrong stops, and I fix it on main.

### Deploying, health, backup and restore (decision 0017, section 3)

* A container image for the coordinator, `ghcr.io/jigworks-dev/jigworks` (amd64 and arm64,
  tags `X.Y.Z`, `X.Y` and `latest`), built by each release from its own wheel: the daemon as
  uid 10001, its home a volume at `/var/lib/jigworks`, port 8470, a health check built in. For
  coordinators with `execution.local: false`; agents and workers keep their own installs.
  `deploy/compose.yaml` is an example with PostgreSQL and Caddy.
* A hardened system unit, `deploy/systemd/jigworks.service` (`Type=notify`, its own user, no
  capabilities, a read-only system), and a daily backup timer that keeps the newest archives
  and can encrypt them with `age`.
* The daemon tells systemd when it's ready and when it's stopping (`sd_notify`, no new
  dependency).
* `GET /healthz` and `GET /readyz`, public, with codes only: `starting`, `stopping`, `index`
  (the index didn't answer within 2 s), `audit` (the audit log can't be written).
  `jigworks health [--ready] [--url URL]` exits 0 or 1.
* `jigworks backup [-o FILE|-] [--no-secrets] [--with-artifacts]`: a tar.gz of everything the
  home must keep, taken while the daemon runs, with a manifest of hashes and counts first. The
  index is never in it.
* `jigworks restore FILE [--force]`: into an empty home and index; it checks every file before
  anything moves in, finishes the runs that were queued or running as `error`, rebuilds the
  index, verifies the audit log, compares the counts and records `home.restored` (a new
  required audit event).
* `docs/deploying.md`: the image, the unit, health checks, a `/hooks`-only public proxy,
  backups, restore and the restore drill (`tests/bench/restore_drill.sh`).

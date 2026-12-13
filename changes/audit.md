* The audit log (decision 0016, section 6): who did what, in `<home>/audit/audit-YYYY-MM.jsonl`
  (directory 0700, files 0600), one JSON event per line. On by default (`audit:` in
  `config.yaml`: `enabled`, `keep_days`, `rate_limit`).
* Recorded: approvals and overrides, drains and returns, tokens created and revoked (these are
  required), and, best effort, leases granted and released, runs started by a person or CI,
  untrusted runs' held jobs, stations added, quarantined and requalified, config changes and
  the daemon's starts.
* Required events fail closed: if one can't be written, the action isn't taken and the API
  answers 503 `audit_unavailable`. A token whose creation can't be recorded is removed again.
  A revocation goes ahead (it only takes access away) but the command exits 1 and says so.
* A hash chain: each line carries the SHA-256 of the one before. The daemon checks the log's
  end at start and records `audit.chain_broken` if it was cut or changed;
  `jigworks audit verify` walks all of it and exits 1 where it breaks.
* `jigworks audit` lists events (`--since 7d`, `--kind 'station.*'`, `--actor`, `--run`,
  `--station`, `--lab`, `--project`, `--outcome`, `--limit`), as a table, `--json` or
  `--jsonl`; it reads the home directly when no daemon runs. `GET /audit` takes the same
  filters plus `after=<id>` paging, and needs the `admin` scope.
* Best-effort events are rate-limited per kind and actor (20 a minute by default); the excess
  becomes one `audit.suppressed` event. Months older than `audit.keep_days` (400) are deleted,
  and that's recorded. `/status` has an `audit` entry: the directory's size, drops and
  suppressions.
* The index has an `audit` table, refilled from the files, so rebuilding the index loses
  nothing.

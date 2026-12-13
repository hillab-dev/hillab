* Secrets for trusted runs (decision 0016, section 5): a build or test names the secrets it needs
  (`secrets: [NAME]`); `config.yaml`'s `secrets:` defines them (value from `env:NAME` or a 0600
  file; a literal value, a file others can read, empty `projects` or `refs` and a name defined
  twice for a project are config errors) and binds each to projects, refs, events, job kinds and
  workers. Only trusted runs of a configured repo get one: never untrusted, approved or
  local-directory runs, never a sandbox. For `manual` and `submit` runs the ref counts only if
  the coordinator's mirror has the commit on it; for `pr` runs the base branch counts, and only
  same-repo PRs. A refused secret makes the job `broken` (`secret_unknown`, `secret_not_bound`
  naming the failed condition, `secret_missing`, `secrets_refused`, `audit_unavailable`),
  decided when the run is prepared and again for each attempt.
* Values are read for each attempt, so a new one applies to the next retry. `as: env` puts it in
  the attempt's environment; `as: file` in a 0400 file in a fresh 0700 directory
  (`JIGWORKS_SECRETS_DIR`), wiped when the attempt ends. Containers get `-e NAME` and the files
  read-only at `/run/jigworks/secrets`. Attempt processes with secrets get a core-dump limit of
  0. Records list the names they got (`environment.secrets`).
* Workers: a job with secrets goes only to a worker that registered with `secrets: true` and
  that the secret's `workers` allow. A worker doesn't take secrets with `--untrusted-only`, a
  sandbox for trusted runs, or the new `--no-secrets`. Values travel in the job body's own
  `secrets` field; the worker refuses them (`409 secrets_refused`) for an untrusted or
  sandboxed job, and takes them out of the body before storing the job, so they never reach
  `attempt-spec.json`, its job list or a traceback.
* Redaction: each value, its base64 (standard and URL-safe, every alignment), percent-encoded and
  JSON-escaped forms and each 8+-byte line of a multi-line value become `***NAME***` in
  attachments and records, on the worker and again on the coordinator, and in the run's live
  events; Jigworks' `jwt_` and `jwsess_` secrets too. Artifacts are scanned, never changed: a
  match adds a `secret_in_artifact` note.
* `jigworks secret list|set|rm` (`set` reads stdin or `--from-file`, never an argument) and
  `GET /secrets`, `PUT` and `DELETE /secrets/{project}/{name}`, over the store in
  `<home>/secrets/<project>/` (0700/0600). No route returns a value; config secrets are
  read-only there (409).
* Audit: `secret.delivered` for each attempt (required: no record, no value), `secret.set` and
  `secret.removed` (required), `secret.refused` and `secret.redacted` (best effort). No event
  holds a value or a hash of one.
* The variables `secrets:` and login providers read with `env:NAME` never reach a run's
  environment, as the daemon's other secrets don't.
* New page: [Secrets for trusted runs](docs/secrets.md).

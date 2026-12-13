### Security (M4 review fixes: secrets)

- A secret's `refs` now count, for every event but `pr`, only if the coordinator's own mirror has the run's commit on the ref. A client of `POST /runs` naming `event: push` on main with a feature commit gets `secret_not_bound` (it used to get main's secrets).
- A run whose plan a local client names with `plan_root` is a local directory's run for secrets, whatever `repo` it gives: it gets none.
- An attempt's files are never served unredacted: its `record.json`, which `GET /jobs/{id}/attachments` waits for, is written only after the redaction pass, and the test process writes its own record outside the attempt's directory until then. Station teardown's console captures of a worker's attempt are redacted too.
- After a daemon dies mid-attempt, its next start redacts the attempts it left with secrets (or removes their files if a value can't be read) before serving or rerunning anything, and removes dead processes' `jw-secrets-*` directories (now named `jw-secrets-<pid>-*`).
- `ptest`/`oeqa` tests that run where their build ran get secrets only if that worker takes them (they wait for it, or are `secret_not_bound`), and their job body says the run is trusted (a worker refused them before).
- A Yocto build's `last-build.log`, kept in its work dir for the next build, is redacted for builds with secrets.
- A worker names what its redaction pass found in the job's result (`environment.secrets_redacted`, taken off before the record is kept); the coordinator records `secret.redacted` with `where: worker`.
- `PUT`/`DELETE /secrets/{project}/{name}` refused for the project (403) is audited as `secret.set`/`secret.removed` with `outcome: refused` (best effort).

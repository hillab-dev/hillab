# Phase 3 M4 · How the work runs in parallel

> **Retired (Dec 25 2026).** A record of its time: done, and no longer updated. Open work is in
> [GitHub issues](https://github.com/hillab-dev/hillab/issues).

M4 is "Identity, secrets and audit" in the [Phase 3 plan](phase3_plan.md): D43 (OIDC login,
roles, approval and override policy), D44 (secrets per attempt), the audit log, and
`jigworks submit`. It was planned as 4 weeks of serial work. This plan splits it into five
streams that run at the same time, each one a subagent in its own git worktree, around a
short serial core that keeps them from colliding.

## 1. The shape

```
 Stage 0  decision 0016 ──► maintainer approves            (serial; drafted in parallel)
 Stage 1  skeleton on main: every shared file changed once  (serial, one commit)
 Stage 2  ┌ A audit ┐ ┌ B login ┐ ┌ C roles ┐ ┌ D secrets ┐ ┌ E submit ┐   (parallel, worktrees)
 Stage 3  merge one at a time, full checks after each        (serial)
 Stage 4  ┌ review A..E ┐ (parallel, independent reviewers) + bench checks
 Alongside: the maintainer's GitHub OAuth app and public HTTPS address (needed only in stage 4)
```

What decides the speed-up is stage 1: if two streams edit the same file, they wait for each
other or conflict at merge. So every file that more than one stream needs is changed once,
on main, before the streams start, and each stream then owns its own files.

## 2. Stage 0 · Decision 0016 (drafted in parallel)

Four Plan agents, launched together, each draft one section from the code and the spec. Each
gets the files it needs and the constraints already settled (0014 labs, 0015's "no secret in
a sandbox", tokens stay for machines):

| Agent | Drafts | Reads |
| --- | --- | --- |
| P1 | Sessions and login: OIDC flow for the web, device flow for `jigworks login`, session lifetime and storage, how a session and a token become one `Principal` | `api/app.py`, `api/tokens.py`, `cli/token.py` |
| P2 | Roles and policy: viewer, developer, maintainer per project; lab-admin per lab; group mapping; defaults for a one-person lab; who may approve and override | `api/tokens.py` (`may_lab`, `may_project`), `sched/daemon.py` (`approve`, `override`), 0014 |
| P3 | Secrets: format (config or a file per secret), bindings (event, ref, trust), delivery to a worker per attempt, redaction in logs, revocation when the attempt ends | `util/env.py`, `sched/executor.py`, `remote/jobs.py`, `remote/protocol.py`, 0015 |
| P4 | Audit: events and their fields, where they're stored (the store and an append-only file), retention, `jigworks audit` | `sched/daemon.py`, the store, `records/` |

I merge the four into one decision document, check that they agree (one `Principal` type,
one audit `emit()`), and you approve it. That's the only stage where your review blocks
the work; it should take a day instead of the several a serial draft would.

## 3. Stage 1 · The skeleton (one commit on main)

Everything the streams share, changed once, with interfaces that compile and raise
`NotImplementedError` or do the minimum:

- `home.py`: every new config model (`AuthConfig`, `RolesConfig`, `SecretsConfig`,
  `AuditConfig`), with defaults that keep today's behaviour.
- `auth/principal.py`: the `Principal` type (a person or a token, with roles), and the
  dependency the API uses to get one. Today's `scope()` check moves behind it unchanged.
- `audit/__init__.py`: `emit(event, **fields)`, writing nothing yet. Every stream calls it.
- `api/app.py`: includes one router per stream (`api/auth_routes.py`, `api/audit_routes.py`,
  `api/secrets_routes.py`, `api/submit_routes.py`), each an empty `APIRouter`. After this,
  no stream edits `app.py`.
- `cli/__init__.py`: registers the new commands (`login`, `logout`, `whoami`, `audit`,
  `secret`, `submit`), each a stub in its own file.
- `remote/protocol.py`: the job body's `secrets` field (empty), so D's worker side and its
  coordinator side agree.
- A `changes/` directory: each stream writes its changelog entry to `changes/<stream>.md`
  instead of `CHANGELOG.md`; I fold them in at the end.
- Generated files (`schemas/`, `docs/api.md`) are regenerated only at integration, never in a
  stream.

The full suite must pass on the skeleton before any stream starts.

## 4. Stage 2 · Five streams

Each stream is a background subagent with `isolation: worktree` (its own checkout and branch
`m4/<stream>`, from the skeleton commit), its own `uv sync`, and a brief that lists the files
it owns, the interfaces it must not change, its tests, and what "done" means. A stream that
needs to change a file it doesn't own stops and reports, rather than editing it.

| Stream | Owns | Done when |
| --- | --- | --- |
| **A · Audit** | `audit/`, `api/audit_routes.py`, `cli/audit.py` | Events go to the store and an append-only JSONL file; `jigworks audit` filters by time, kind, principal, run; tests for every event kind the other streams emit |
| **B · Login** | `auth/oidc.py`, `auth/sessions.py`, `api/auth_routes.py`, `cli/login.py`, the CLI's credential file | Web login and device-flow login against a fake OIDC provider in the tests (no network); sessions expire and can be revoked; tokens keep working unchanged |
| **C · Roles and policy** | `auth/roles.py`, `auth/policy.py`, the approve and override checks in `sched/daemon.py` | Roles from config and from IdP groups; `approve` and `override` need `maintainer` (or `lab-admin` by policy); a one-person lab with no roles configured works as today |
| **D · Secrets** | `secrets/`, `api/secrets_routes.py`, `cli/secret.py`, the attempt-env code in `sched/executor.py` and `remote/jobs.py` | A secret reaches only attempts whose run matches its binding, for the attempt's lifetime; never an untrusted run or a sandbox (a test proves it on the escape-test sandbox); values redacted from logs and records; each use audited |
| **E · Submit** | `cli/submit.py`, `api/submit_routes.py` | A CI job runs `jigworks submit`, the coordinator runs the HIL tests, the command waits and exits with the gate's result; works with a token today, a role once C lands |

Dependencies between streams go through the skeleton's interfaces, so none waits for
another. C and D both touch `sched/daemon.py` or `executor.py` in different functions; the
skeleton moves the approval checks into a `policy` call first, so C's edits are in its own
file.

**Checks inside a stream:** ruff, pyright, and the stream's own tests plus the unit suite.
The full suite (7 minutes, CPU-heavy) runs once per stream at the end, staggered so no more
than two run at once on the Mac.

## 5. Stage 3 · Integration (serial, by me)

Merge order: A, C, B, D, E (audit first, since the others emit into it; roles before login,
since login produces roles; secrets after roles, since a secret's binding can name a role).
After each merge: the full suite, pyright, ruff, `mkdocs --strict`. Then regenerate the
schemas and the API reference, fold `changes/*.md` into the changelog, and write the docs
pages (identity and roles, secrets, the audit log) — a docs agent can draft these from the
merged code while I check the bench.

## 6. Stage 4 · Review and the bench (parallel)

- **Five independent reviewers**, one per stream, launched together. Each gets the stream's
  diff and decision 0016, not my conclusions, and looks for security holes: a secret
  reaching an untrusted attempt, a session that outlives its revocation, a role check a
  route skips, an audit event that can be suppressed. Findings come back to me; I fix them
  on main.
- **The bench**, on the Lenovo coordinator: a trusted run gets its secret and an untrusted
  one doesn't (on `lenovo-sandbox` and `homelab-sandbox`); approve and override refused
  without the role; `jigworks audit` shows all of it; `jigworks submit` from a GitHub Action.
- **The live login**, once your OAuth app and public address exist: `jigworks login` and the
  web login with GitHub.

## 7. What runs alongside, on your side

| What | Needed by |
| --- | --- |
| Approve decision 0016 | Stage 1 |
| A GitHub OAuth app for the reference coordinator | Stage 4 (the live login only) |
| The public HTTPS address: a domain with a reverse proxy, or a tunnel (Cloudflare Tunnel, Tailscale Funnel) | Stage 4 |

## 8. Cost and risk

- **Agents:** 4 in stage 0, 5 in stage 2, 5 in stage 4: about 14, in three bursts. Stage 2's
  agents run for hours each; that's the bulk of the cost.
- **Disk:** five worktrees with their own venvs, about 1.5 GB in all (the Mac has 15 GB
  free). They're removed after each merge.
- **The risk is the skeleton being wrong.** If a stream finds an interface doesn't work, it
  stops and reports; I change the skeleton on main and the other streams rebase. That's
  cheaper than letting each stream work around it its own way.
- **Merge conflicts** are limited to what the skeleton missed; the merge order puts the
  smallest-surface streams first.

## 9. Timeline

| Stage | Serial plan | This plan |
| --- | --- | --- |
| Decision 0016 | 3–4 days | 1 day, plus your review |
| Skeleton | — | Half a day |
| Build | ~3 weeks | 3–5 days (the longest stream, D) |
| Integration, review, bench | ~3 days | 2–3 days |
| **M4** | **4 weeks** | **about 1.5 weeks** |

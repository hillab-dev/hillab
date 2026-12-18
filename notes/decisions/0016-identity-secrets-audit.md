# 0016 · Identity, roles, secrets and the audit log

Status: accepted by the maintainer (Dec 13 2026), with section 10's defaults. Built in
0.15.0 (Dec 14 2026) and bench-checked, a live GitHub login included (two fixes, 0.15.1). Settles D43 and D44 of the [Phase 3 plan](../plans/phase3_plan.md)
for milestone M4, and the audit log. Builds on [0014](0014-labs.md) (labs and projects as
boundaries) and [0015](0015-workers-and-sandbox.md) (no secret ever reaches a sandbox). How
the work is split is in the [M4 plan](../plans/m4_plan.md).

## 1. What changes, and what doesn't

Today the coordinator has two kinds of caller: the Unix socket (the daemon's own user, who may
do anything) and tokens over TCP, each with scopes and, since 0014, lists of labs and
projects. M4 adds **people**: they log in through GitHub or any OIDC provider and get **roles**
per project and lab. Trusted runs can get **secrets**, and every action that matters goes to
an **audit log**.

What doesn't change:

- **With no `auth:` and no `secrets:` in the config, everything behaves exactly as today.**
  Tokens keep their scopes, labs and projects; the existing token tests pass unchanged.
- Tokens stay the way machines and CI authenticate. People don't get long-lived tokens.
- Untrusted and approved runs never get a secret, and nothing secret reaches a sandbox.

The only change with an unchanged config: the audit log is on by default, so the home gains
an `audit/` directory.

## 2. One caller type: `Principal`

Every request becomes one `Principal`, whatever authenticated it. Every check and every audit
event uses it.

```python
@dataclass(frozen=True)
class Principal:
    kind: Literal["local", "token", "person"]
    id: str  # stable: "local:<user>", "token:<id>", "<provider>:id/<subject>"
    name: str  # the "by" in records: unix user, token name, "<provider>:<login>"
    provider: str | None = None
    login: str | None = None
    subject: str | None = None  # the provider's immutable user id
    groups: frozenset[tuple[str, str]] = frozenset()  # (name, immutable id)
    authenticated_at: datetime | None = None  # when the person last logged in
    session_id: str | None = None  # the session's row id, never its secret
    token: TokenEntry | None = None  # a token's entry: scopes, labs, projects
```

- **The Unix socket** is `local`, an admin, as today. A claimed `by` stays a claim, and the
  audit log says so.
- **`Bearer jwt_...`** is a `token`, checked as today, with the same 401 and 403 texts.
- **`Bearer jwsess_...`** or the session cookie is a `person` (section 3).
- The audit log also has two actors that aren't callers: `system` (the daemon itself: the lease
  sweeper, health checks) and `forge` (the author of a `/jigworks approve` PR comment).

The agent tunnel and the station proxy stay token-only: a session can't open a tunnel.

## 3. Login and sessions

### 3.1 Providers

A provider is an entry under `auth.providers`, of one of two kinds:

| Kind | Flow | Subject | Groups |
| --- | --- | --- | --- |
| `github` | OAuth 2.0 code flow with `state` and PKCE; scopes `read:user read:org`; then `/user`, `/user/orgs`, `/user/teams` | The numeric user id | `org` and `org/team` |
| `oidc` | OpenID Connect code flow with PKCE, `state` and `nonce`; endpoints by discovery | `iss` + `sub` | A configurable claim (default `groups`) |

GitHub OAuth isn't OIDC, so `github` is a small adapter producing the same `Identity`.
The ID token comes straight from the token endpoint over TLS, which OIDC allows in place of a
signature check. That means no JWKS and no new crypto dependency.

**Every provider needs an allow-list** (`orgs`, `teams`, `users`, `groups`, or `domains` with
verified email). One without is a config error: "log in with GitHub" must not mean "anyone
with a GitHub account". The list is checked at login and again on every request.

**The callback address** is `auth.public_url` + `/auth/callback/<provider>`, from config, never
from the request's `Host`. It must be `https://` (loopback excepted, for the tests). It has to
be reachable by the person's browser, not by the internet: the provider redirects the browser,
it never calls the coordinator. The reference coordinator polls its forges rather than taking
webhooks, so a tailnet HTTPS name works for it (section 8).

### 3.2 Web and CLI login

- **Web:** `GET /auth/login` → the provider → `GET /auth/callback/<provider>`, which checks
  `state` (random, used once, 10 minutes, bound to a `__Host-` login cookie), exchanges the code
  with the PKCE verifier, checks the allow-list, creates a session and redirects to `next`.
  `next` must be a local path; anything else becomes `/`.
- **CLI:** `jigworks login --url URL` uses a device flow in the shape of RFC 8628, with the
  **coordinator** as the authorization server. The CLI gets a user code and a URL; the person
  opens it in any browser, logs in as above, sees the requesting address and client, and
  approves. The CLI polls and receives a session. One code path and one allow-list for web and
  CLI; works over SSH; works with every provider; the provider's tokens never leave the
  coordinator.
- **`jigworks logout [--all]`**, **`jigworks whoami`**, **`jigworks session list|revoke`**.
- The CLI keeps sessions in `~/.config/jigworks/credentials.json` (0600, keyed by coordinator
  URL). `JIGWORKS_TOKEN`, when set, wins, as today.

### 3.3 Sessions

| Choice | Decision |
| --- | --- |
| Format | Opaque: `jwsess_` + 32 random bytes. The store keeps only its SHA-256, as for tokens. The prefix lets redaction and scanners spot it. |
| Store | A `session` table in the daemon's database. Rebuilding the index logs everyone out, nothing worse. Pending logins and device codes are in memory. |
| Kept | Provider, subject, login, groups, created, expires, last seen, client address and agent, CSRF value, revoked. No provider access or refresh token: logging in again is the only refresh. |
| Lifetime | Web: 12 h, 2 h idle. CLI: 12 h. |
| Cookie | `__Host-jw_session`: `Secure; HttpOnly; SameSite=Lax; Path=/`. |
| CSRF | Cookie-authenticated writes and WebSocket upgrades need `X-Jigworks-CSRF` and an `Origin` equal to `public_url`. Bearer requests are exempt. |
| Revocation | Logout, `--all`, or an admin's `session revoke`. Takes effect on the next request. |
| Freshness | Approve, override, secrets, tokens and the audit log need a login younger than `auth.fresh` (default 1 h); otherwise 401 "log in again". This bounds how stale a person's groups can be for the actions that matter. |

## 4. Roles and policy

### 4.1 Roles

A **project** is a `repos:` entry, named as in 0014. It has three roles, each including the one
before: `viewer`, `developer`, `maintainer`. A **lab** has `lab-admin`. Above them, an
**admin** (a person in `auth.admins`, or the Unix socket) may do everything.

| Action | viewer | developer | maintainer | lab-admin (own lab) | Token scope (unchanged) |
| --- | --- | --- | --- | --- | --- |
| Read the project's runs, records, consoles | yes | yes | yes | jobs on its stations (0014) | `read` |
| See stations and leases | labs that allow the project | same | same | its lab | `read` |
| Submit or enqueue a run | – | yes | yes | – | `submit` |
| Rerun (`repro`) | – | yes | yes | jobs on its stations | `lab` |
| Lease a station | – | in labs that allow the project | same | yes | `lab` |
| Approve an untrusted commit | – | – | by policy (default) | by policy (option) | `lab` |
| Override a run | – | – | by policy (default) | by policy (option) | `lab` |
| Drain, undrain, requalify | – | – | – | yes | `lab` |
| See secrets' names and bindings | – | yes | yes | – | `admin` |
| Set or remove a secret | – | – | yes (project-bound) | – | `admin` |
| Read the audit log | – | – | its project's events | its lab's events | `admin` |
| Manage tokens, sessions of others, shut down | admin only | | | | `admin` |

Tokens don't get roles: for a token the policy does exactly what the code does today.

### 4.2 Where roles come from

Roles are set in config, on the entry they protect, keyed by the repo's URL, never by a
project name that a plan could change:

```yaml
auth:
  public_url: https://lenovo-ubuntu.tail4fde9.ts.net
  admins: [github:beriberikix]
  providers:
    - { name: github, kind: github, client_id: Ov23li..., client_secret: env:JW_GITHUB_SECRET,
        allow: { users: [beriberikix] } }
repos:
  - url: https://github.com/acme/firmware
    roles:
      maintainer: [github:alice, github:@acme/fw-leads]
      developer:  [github:@acme/firmware]
      viewer:     ["*"]                     # anyone who may log in; viewer only
    policy: { approve: [maintainer], override: [maintainer, lab-admin], self_approve: false }
labs:
  - id: guest-bench
    admins: [github:bob]
```

- **Subjects:** `<provider>:<login>`, `<provider>:@<org>/<team>`, `<provider>:id/<n>` (an
  immutable id), and `"*"` (viewer only). Never matched on email.
- **A principal's roles** are the union of every matching entry; there are no deny rules.
- **Deny by default.** With login configured, a person with no matching role gets 403
  everywhere, reads included. A one-person lab needs one line: `auth.admins: [github:me]`.
- **Renames.** The first match pins a login or team name to the provider's immutable id
  (`<home>/auth/pins.json`). The same name with a different id later gets no role and an
  audit event. A rename loses access; it never grants it.
- **Changes in config** take effect on the next request. **Changes at the provider** (a team's
  members) take effect at the next login, bounded by the session's lifetime and by
  `auth.fresh` for sensitive actions.

### 4.3 Approval and override

- `policy.approve` and `policy.override` list the roles that may act. Default: `[maintainer]`.
- `lab-admin` for an **override** means admin of every lab where one of the run's broken jobs
  ran: those people vouch that the lab, not the code, failed. For an **approval** it means
  admin of every lab that allows the project, where the code would run.
- **No self-approval** by default: a person whose forge login is the PR's author can't approve
  its commit (admins and the socket excepted, so a one-person lab works). A PR comment by its
  own author doesn't count either.
- The recorded `by` is the principal's `name`, plus a new `by_id` with its stable `id`, so a
  rename can't hide who acted.

### 4.4 One function, and tests that every route uses it

`auth/policy.py` holds the action table, `allows(principal, action, project=None, lab=None)`,
`check(...)` (raises), and `visible(principal, action)` (the lists of projects and labs that
feed today's filters). A route declares its action with a dependency, `need("approve")`, and
calls `policy.check` once it has loaded the run, job, station or lease.

- A test walks every route and requires exactly one `need()`, apart from a named allowlist
  (`/hooks`: webhook signature; the tunnel; the station proxy; `/auth/*`).
- A test calls each route with a path parameter as a principal holding the action only in
  another project or lab, and expects 403 or 404.
- No module but `policy.py` imports `allows`, `may_lab` or `may_project`.

## 5. Secrets

### 5.1 Where they live and who gets them

```yaml
secrets:
  - name: SIGNING_KEY
    value: env:JW_SIGNING_KEY            # or file: /etc/jigworks/signing.pem (mode 0600)
    projects: [jigworks-demo-zephyr]     # required
    refs: [refs/heads/main, refs/tags/v*]  # required
    events: [push, tag, schedule]        # default; pr, manual, submit only if listed
    jobs: tests                          # tests | builds | both
    workers: []                          # pin to workers; empty: any that accepts secrets
    as: env                              # env | file
```

- **Two sources:** `config.yaml` (values only by `env:` or `file:`, literal values refused) and
  the store, `<home>/secrets/<project>/` (0700/0600), written by `jigworks secret set`.
- **The plan asks, by name:** `secrets: [SIGNING_KEY]` on a build or test. A job that doesn't
  name a secret never gets it, and the request shows in review diffs.
- **Only `trusted` runs.** Never `untrusted`, never `approved` (approval lets fork code run; it
  doesn't make it ours), never a sandbox, never a run from a local directory.
- For `manual` and `submit` runs the ref counts only if the coordinator's own fetch shows the
  commit on it. For `pr` the binding matches the base branch, and only same-repo PRs qualify.
- **A refused secret fails the job** (`broken`, `secret_not_bound` naming the condition that
  failed, or `secret_unknown`, `secret_missing`). It never runs without it.

### 5.2 Delivery: checked three times, by two parties

1. The coordinator, when the run is prepared.
2. The coordinator, for each attempt: it checks the binding again, reads the value now (so a
   rotated secret applies to the next retry), and places the job only on a worker that
   registered with `secrets: true`. A worker can't, if it sandboxes trusted runs, runs
   `--untrusted-only` or was started with `--no-secrets`. Values travel in the job body's own
   `secrets` field over the authenticated tunnel, never in `env` or the spec.
3. The worker, when the job starts: it refuses (`409 secrets_refused`) if the job is untrusted
   or would be sandboxed. Otherwise it takes the values out of the body before storing the job,
   so they never reach `attempt-spec.json`, the job list or a traceback.

On the worker the values live in memory for the attempt; `as: env` merges them into the
attempt's environment, `as: file` writes 0400 files in a private directory outside anything
that's shipped back or kept. Containers get `-e NAME` (never the value on a command line) and a
read-only mount for files. Everything is wiped when the attempt ends; attempt children get a
hard core-dump limit of 0. The attempt record lists the **names** it received.

### 5.3 Redaction

A per-attempt redactor replaces each value, and its base64, URL-safe base64 and
percent-encoded forms (and each line of a multi-line value), with `***NAME***`. It runs on the
worker over attachments and the record before they're sent, again on the coordinator before
they're written, and on live log and console streams. Artifacts are scanned but never changed
(rewriting a binary breaks it); a match adds a warning.

Said plainly: redaction catches accidents. Test code that has a secret can transform it or
send it over the network. What limits that is which jobs get which secrets, and review.

### 5.4 Managing them

`jigworks secret list|set|rm`; `set` reads the value from stdin or a file, never an argument.
`GET /secrets`, `PUT` and `DELETE /secrets/{project}/{name}`. **No route returns a value.**
Static secrets only in M4, behind a `SecretSource` interface that GitHub App installation
tokens (short-lived, per repo) can implement later.

## 6. The audit log

### 6.1 What it records

| Kind | Class |
| --- | --- |
| `run.approved`, `run.overridden` | required |
| `station.drained`, `station.returned` | required |
| `token.created`, `token.revoked`, `auth.session_revoked` | required |
| `secret.set`, `secret.removed`, `secret.delivered` | required |
| `lease.granted`, `lease.released`, `run.submitted`, `run.untrusted_refused` | best effort |
| `station.added`, `station.quarantined`, `station.requalified` | best effort |
| `auth.login`, `auth.logout`, `auth.login_failed`, `auth.device_approved`, `auth.pin_mismatch` | best effort |
| `secret.refused`, `secret.redacted`, `config.changed` | best effort |
| `audit.started`, `audit.pruned`, `audit.suppressed`, `audit.chain_broken` | best effort |

A refused attempt at a required action is the same kind with `outcome: refused`. Never
recorded: secret values or their hashes, token or session secrets, cookies, request bodies.
`emit()` rejects detail keys like `secret`, `value`, `token` or `session`.

```json
{"v": 1, "id": "e_01JF...", "at": "2026-12-13T10:01:02.123Z", "kind": "run.approved",
 "actor": {"kind": "person", "id": "github:id/583231", "name": "github:beriberikix", "via": "api"},
 "subject": {"kind": "run", "id": "r_01JF..."}, "lab": null, "project": "fw-app",
 "outcome": "ok", "details": {"commit": "3f2a..."}, "prev": "sha256:9c1e..."}
```

### 6.2 Storage

- **The truth is append-only JSONL:** `<home>/audit/audit-YYYY-MM.jsonl`, 0600, one file per
  month, never renamed or rewritten. Appends are locked, so the daemon and a CLI command can't
  interleave; required events are fsynced.
- **A table in the daemon's database is an index** over the files, refilled from them after a
  rebuild (as station history is today), so it moves to PostgreSQL with M5.
- **A hash chain:** each line carries the hash of the one before. The daemon checks the tail at
  start; `jigworks audit verify` walks it all. It catches an edited or cut log; it can't stop
  the daemon's own Unix user from rewriting all of it. Only an off-box copy does that.
- **Required events fail closed.** If one can't be written, the action isn't taken: the API
  answers 503 `audit_unavailable`, the job is `broken`. Best-effort events log a warning, count
  a drop in `/status`, and the action goes on: a full disk shouldn't fail hardware runs over a
  lease line.
- **Retention:** whole months older than `audit.keep_days` (default 400) are deleted, and that's
  audited. Roughly 600 MB a year at 2,000 lab attempts a day.
- **Flooding:** best-effort kinds are rate-limited per actor; the excess becomes one
  `audit.suppressed` event. Required events are never dropped.

### 6.3 Reading it

`jigworks audit [--since 7d] [--kind 'secret.*'] [--actor] [--run] [--station] [--lab]
[--project] [--outcome] [--json|--jsonl]` and `GET /audit` with the same filters. Admins see
everything, lab-admins their labs' events, maintainers their projects'. Events with neither a
lab nor a project (tokens, logins, config) are admin-only.

`emit()` goes through a module-level sink the daemon installs; the default writes nothing, so
library use and the existing tests are unaffected. Whether an event is required comes from the
registry, never from the caller.

## 7. `jigworks submit`

An existing CI job (a GitHub Action, say) hands HIL work to Jigworks and waits:
`jigworks submit --url URL [--ref] [--commit] [--plan] [--wait]`, authenticated by
`JIGWORKS_TOKEN`. It starts a run with event `submit`, streams progress, and exits with the
gate's result. It needs the `submit` scope, or `developer` for a person. Secrets bound to
`submit` follow section 5.1's ref check.

## 8. On the bench

- **Login:** the reference coordinator polls its forges, so it needs no public address. Its
  tailnet HTTPS name (`https://lenovo-ubuntu.tail4fde9.ts.net`, through `tailscale serve`) is
  enough for the browser and the CLI. That needs the maintainer's OK, since it changes how the
  coordinator is reached.
- **A GitHub OAuth App**, owned by the maintainer, with that callback URL.
- **Checks:** a trusted run on `lenovo-trusted` gets its secret, an untrusted one on
  `lenovo-sandbox` and `homelab-sandbox` doesn't; approve and override refused without the
  role; `jigworks audit` shows all of it and `audit verify` passes; `jigworks submit` from a
  GitHub Action.

## 9. Considered and rejected

- **Signed JWT sessions.** Revocation needs a store lookup anyway, and they bring key rotation.
- **An auth library (Authlib) or a policy engine (OPA, Casbin).** A dependency and a language
  for one flow and about 13 actions.
- **The CLI talking to the provider directly.** A second allow-list path, provider tokens on
  laptops, and loopback redirects don't work over SSH.
- **Roles over the API, or roles for tokens.** Config only for now; scopes already cover machines.
- **Running a job without its secret, as GitHub does for forks.** Tests pass or fail for the
  wrong reason and nobody notices.
- **Secrets for approved runs, or in a sandbox.** Approval lets code run; it doesn't make it ours.
- **An encrypted secret store with its key in the same home.** Adds nothing over file modes and
  the daemon's user. Vault, SOPS or a KMS can come later as a `SecretSource`.
- **The database as the audit log's truth.** It's rebuildable and moves to a shared server in
  M5; files are easier to copy off the machine and to verify.
- **Auditing reads.** Large, and not M4's threat.

## 10. Decided with defaults, open to change

| Question | Default |
| --- | --- |
| CLI session lifetime | 12 h, as the web's |
| A job asking for a secret in an untrusted run | `broken`, not `skipped` |
| Secrets in builds (baked into firmware) | Allowed with `jobs: builds`; such artifacts are marked |
| GitHub App installation tokens | After the gate |
| May developers lease stations? | Yes, in labs that allow their project |
| A `forge:write` subject (anyone with write access on the repo) | Offered, opt-in |
| An off-box audit copy | Not in M4; `rsync` of `audit/` documented |
| Audit on by default, 400 days | Yes |
| Serving the HTML report behind login | Not in M4 |
| A provider that trusts an authenticating proxy's header | No |

## 11. As built (Dec 13 2026)

Built in five parallel streams around a shared skeleton (see the [M4 plan](../plans/m4_plan.md)).
Where the build differs from the text above, or settles something it left open:

- **A person's id** is `<provider>:id/<subject>`, with the provider's name standing in for the
  OIDC issuer: each provider is bound to one issuer.
- **GitHub logins can't be allowed by email domain** (`allow.domains`): GitHub doesn't say
  whether the address it returns is verified. Use `orgs`, `teams` or `users`.
- **`auth.public_url` is an origin** (no path), so the `Origin` check and the `__Host-` cookie
  work.
- **`need()` checks freshness itself**, for every action in `policy.FRESH`, so no route can
  forget it.
- **Self-approval** is compared only for GitHub logins on the repo's own forge host; an OIDC
  login is never matched with a PR's author.
- **`token revoke` goes ahead when its audit event can't be written**, and exits 1 saying so:
  refusing to take access away would be worse than an unrecorded revocation. `token create`
  fails closed.
- **Redaction skips values under 4 bytes** (and derived forms under 6), so short values don't
  wreck logs.
- **Simulator containers** started for an attempt don't get its secrets; the test process on
  the host does.
- **After the security review** (five independent reviews before release; fixes in the
  changelog):
    - A secret's ref counts, for every event but `pr`, only if the coordinator's own mirror
      has the commit on it (section 5.1 said `manual` and `submit`), and `POST /runs` over TCP
      takes no event but `manual`.
    - A run's commit is resolved to one full SHA before its trust is decided.
    - An attempt's `record.json` is written only after redaction, so no route serves its files
      unredacted; a daemon that died mid-attempt redacts what it left when it starts.
    - Session revocation goes ahead when its audit event can't be written, as `token revoke`
      does, and says so.
    - Refused attempts at required kinds are rate-limited like best-effort events (section 6.2):
      only a successful required event is never dropped. System events are limited per
      originator, with a total per kind.
    - An agent's name, and its tunnel, belong to the token that first registered it; a
      restricted token's agent takes only its projects' jobs (decision 0015, section 1).
    - Approvals are per repo: a PR comment approves only its own repo's runs.
    - Only a browser session approves a CLI login, and the CLI session never outlives it.
    - OIDC role subjects by login (`preferred_username`) are refused; allow-list names are
      pinned to ids as role subjects are.
- **After the re-review** (fresh reviewers checked the fixes):
    - An agent name the coordinator already knows but no token owns (every agent after an
      upgrade, or one registered over the Unix socket) is refused for every token until an
      operator runs `jigworks agent adopt NAME --token TOKEN` on the coordinator (the user's
      choice over first-claim-wins). Each registration leaves a `<name>.known` mark, so a
      station-less agent is known too. `agent.adopted` and `agent.disowned` are required
      audit kinds.
    - A lab-restricted worker takes tests only on its labs' stations, and no restricted
      worker takes a local directory's run.
    - Secret `refs` must be full refs (`refs/heads/...`, `refs/tags/...`): a short `main`
      also matched a tag named `main`.
    - Workers remove, at start, attempts they were killed in before redacting.
    - `jigworks login` refuses plain http to another host, and OIDC `allow.users` takes only
      `id/<sub>` or a verified email.
    - Audit: literal secrets in the config digest are HMACed with a key private to the daemon
      (`audit/digest.key`), so a swapped secret is a `config.changed`; events about several
      labs carry them all (an `audit_lab` index table), so any of those labs' admins reads
      them; events with no originator are rate-limited per subject.
- **Known limits**, written in [security](../../docs/security.md): a person who may lease in a lab can
  end another's lease there (as tokens could before); starting a CLI login is unauthenticated,
  as RFC 8628 has it, so a flood of starts can block new logins for up to 10 minutes (pending
  logins are capped at 1,000).

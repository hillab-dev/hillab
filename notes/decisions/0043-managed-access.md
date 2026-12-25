# 0043 · People and access managed from the dashboard

Status: accepted (Dec 25 2026). Issue #175. Replaces "roles stay in
config" in 0016 (section 9, "Roles over the API") and 0041 (section 3). Everything else in them
stands: deny by default, no deny rules, pins, `need()`, the freshness check.

## 1. Where things live

| What | Where |
| --- | --- |
| Project roles, lab admins, further admins, suspensions, invitations | `<home>/auth/access.json` |
| The first admin and recovery (`auth.admins`), providers, allow-lists, `policy:` | `config.yaml` |

A file, not the database: the database is a rebuildable index that no backup holds.
`service/auth/access.py` is the only module that reads or writes it. Every write takes a file lock,
because the CLI and the coordinator both write.

Grants name projects and labs as config does (`repo_project`, `labs[].id`). One for a name config no
longer has gives nothing, and the page shows it as such.

## 2. Subjects

As in 0016, 4.2. A person picked from the list is stored by immutable id (`github:id/583231`) with
their login as a label. A login typed before they log in is pinned at its first match, as now. For
an OIDC provider, a typed login stays refused. A subject has at most one role in each project.

## 3. Rules

- **Who:** `access.manage`, which admins and `admin` tokens have. It needs a fresh login. A
  maintainer has `access.project` instead, for their own projects (section 9).
- **Granting fails closed:** the required audit event is written inside the change. **Taking away
  goes ahead** without its event and answers 503 saying it isn't recorded, as `token revoke` does.
- **Suspending** ends the person's sessions and refuses their login and every request, whatever
  roles they have. An admin named in config can't be suspended (409 `config_admin`).
- **The last admin can't go** when config names none (409 `last_admin`). The Unix socket always may
  do everything.
- **A change applies on the next request.** Roles are never cached in a session.
- **An access file that can't be read stops people's requests** (503): never a guess. The socket and
  tokens keep working.

## 4. API

Person ids go in a path with `~` for `/`, as station ids do. Suspending and
restoring need `access.manage`; the grants, the preview and the invitations need `access.project`
(section 9), which admins have everywhere.
Errors: `{"error": text, "code": code}`.

| Route | Does |
| --- | --- |
| `GET /access` | `{all: bool, roles: [role], grants: [Grant + "known" + "changeable"], projects: [{id, url, policy}], labs: [{id, projects}], config_admins: [{subject, path}], groups: [subject]}`. `known`: config still has its project or lab. `groups`: teams and groups seen at logins. `all`, `roles`, `changeable`: section 9 |
| `POST /access/preview` | Body as a grant's. `{gains: [text], loses: [text], replaces: Grant or null, replaces_all: [Grant], still: [text], suspended: bool or null}`. Changes nothing |
| `POST /access/grants` | `{subject, role, project?, lab?}`; replaces the subject's role there. 201, the Grant |
| `DELETE /access/grants/{id}[?dry_run=true]` | 200 `{ok: true, still: [text], tokens: [TokenBrief]}`, and `dry_run: true` for a dry run (section 12) |
| `POST /access/people/{person}/suspend` | `{reason?, revoke_tokens?, dry_run?}`. 200, see section 12 |
| `POST /access/people/{person}/restore` | 200 `{ok: true}` |
| `GET /auth/people` | As 0041, plus for each person `state` (`active`, `waiting`, `suspended`), `suspension` (`{by, at, reason}` or null) and `config_admin`. Each role's `from`: `{grant: id or null, path: text or null, subject, group, by, at}`; `path` only for `auth.admins` |
| `GET /access/invites` | `[{id, role, project, lab, note, by, created_at, expires_at, works, problem}]` (section 10) |
| `POST /access/invites` | `{role, project?, lab?, note?}`. 201, the same plus `url`, shown once |
| `DELETE /access/invites/{id}` | 200 `{ok: true}` |
| `GET /tokens` | `[{id, name, scopes, labs, projects, created_at, created_by, owner, expires_at, last_used_at, expired}]` (`tokens.manage`). `owner`: `{id, name}` for a personal token, else null |
| `POST /tokens` | `{name, scopes, labs?, projects?, expires_in_days?}`. 201, the same plus `secret`, shown once (`tokens.manage`) |
| `DELETE /tokens/{id}[?dry_run=true]` | 200 `{ok: true, dry_run: bool, also: [TokenBrief], also_revoked: [id]}` (`tokens.manage`, section 12) |
| `GET`, `POST /auth/tokens`, `DELETE /auth/tokens/{id}` | One's own personal tokens (`tokens.own`, section 11) |

`TokenBrief` is `{id, name, last_used_at, expires_at}`; both times may be null.

`waiting` is someone who may log in, isn't suspended and has no role.

## 5. Invitations

The link is `<public_url>/auth/invite#<secret>`: the fragment never reaches a server log or a
`Referer`. Its page posts the secret, and the login that follows carries the invitation in the
pending login, not in a URL. Accepting ties it to the account's immutable id, adds the grant and an
`Admission` (past the allow-list) if the list refuses the account, and deletes the invitation, in
one change. Someone the list lets in gets no `Admission`: leaving the org must still end their access. It's checked again
under the lock, so it works once. It lasts 7 days. An invitation can't give `admin`. A suspended
person can't accept one.

## 6. Switching over

`repos[].roles` and `labs[].admins` stay in the config model only so `hil access import` can read
them; they give nothing. While they hold anything, the coordinator refuses to start and says to run
it. `import` is safe to run twice. `hil access export` prints the grants as YAML and `apply`
makes the grants match such a file, after showing the difference; neither touches suspensions,
invitations or config.

A backup can bring back access taken away since. `hil restore` says so and lists who has access.

## 6a. When access ends (from the security review, 2026-12-25)

- **Sessions.** `hil access restore` can't end sessions itself, so the file keeps `restored`
  (person id -> time): a session from before then is refused as revoked.
- **Streams.** `/events` ends when its token is revoked or expires, as it does for a person.
- **Admissions** go with the last grant of the person's own. Otherwise someone let in by an
  invitation keeps getting in, and sees whatever `"*"` may.
- **Restoring a backup** drops its open invitations and lists admissions and tokens too.
- **The last admin** is one who can log in: a grant for a login nobody has used here, or at a
  provider that isn't configured, doesn't count.
- **Two grants for one person** in one place can still come from `import`, `apply` or an accepted
  invitation (a login and an id). The highest counts. Removing one answers `still`, a sentence for
  each that stays, and the CLI prints it. The preview has `suspended`.
- **PR comments.** A suspended person's `/hillab approve` doesn't count (the maintainer's decision,
  Dec 25 2026). It's skipped, so a maintainer's later comment still does, and refused if it gets as
  far as `approve`. Matched by the forge's immutable id, only for a GitHub login provider on the
  repo's own host. An access file that can't be read lets no comment approve.
- **Taking away several at once.** `DELETE /access/grants/{id}?also=<id>` takes more grants in the
  same place, all or none, with a right checked and an event written for each. With `dry_run`, a
  group's grant answers `people`: whose role there changes, `was` and `now`, as of their last login
  (null for a maintainer). Suspending answers `expired_tokens` too, which `revoke_tokens` removes.
- **`apply`** writes one `access.applied` event for all it gives, not one each: they're made
  together or not at all.

## 7. Libraries and providers

Our own login and role code stays: it does the OIDC checks, and Authlib or PyCasbin would still
leave us sessions, `hil login`, the allow-list, the lab rules, the storage and the pages. Look again
if we must verify token signatures (a provider's logout requests) or want custom roles. SAML goes
through Keycloak, Authentik or Dex.

Provider kinds stay a closed table: a provider decides who gets in. `google` and `entra` join it,
because each differs from plain OIDC. Google sends no groups. Entra sends a pointer instead of the
list above 200 groups, and may send no `email_verified`. Groups that couldn't be read are said to be
missing, never treated as none without a word.

SCIM is for later. Ids for people are already the provider's immutable ones.

## 8. Left out

Local passwords, custom roles, email, editing providers or allow-lists in the dashboard.

## 9. Maintainers manage their own project (new, wave 2)

Two actions are new. `access.project` is maintainer level, and `tokens.own` (section 11) is viewer
level or lab-admin. Both need a fresh login, and an `admin` scope for a token.

A maintainer gives, changes and takes away `viewer` and `developer` in the projects they maintain,
for a person, a team or `"*"` (`viewer` only), and makes and cancels invitations for those two
roles. `policy.DELEGATED` holds the roles and `policy.check_give` decides, first when the request
comes in and again under the access file's lock, with the roles and the session the caller has then.
Refused: 403 `forbidden`, with a reason, and an audit event with outcome `refused`.

- **A maintainer's grant is never replaced or taken away** by another maintainer, whether it's named
  by id, login or label.
- **What they see.** `GET /access` answers `all: false`, their projects and those projects' grants.
  `labs` and `config_admins` are empty, and `groups` holds only the groups with a grant there.
  `known` is always true. `roles` is what the caller may give (an admin: all five). `changeable`
  says whether they may change or remove that grant (an admin: always true). `GET /auth/people`
  stays for admins.
- **They can't learn who has logged in.** For their grants, who is who comes only from that
  project's grants, so a login is stored as typed unless a grant there has that person's id with
  that label. There is no `ambiguous_person`. The preview counts only that project's grants: `still`
  is `[]` and `suspended` is null. A project they don't have and one that doesn't exist get the same
  403, as do a grant or an invitation that's gone and one that isn't theirs (an admin gets 404).
- **The cost:** a grant typed by a maintainer can stand beside an admin's grant, elsewhere, for the
  same person's id. The highest role counts, as for any two grants.
- **Guests.** Someone the allow-list refuses, let in by a maintainer's invitation, gets an
  `Admission` with `project` set: `"*"` in other projects doesn't count for them. Otherwise a
  maintainer could show an outsider every project that everyone here may view. Nor does anything
  they had elsewhere before (`auth.admins` included): someone who left the org keeps their grants,
  asleep, and a maintainer who invites them back can't know of those. Grants by name made after the
  admission count. An invitation from someone who has `access.manage` when it's accepted lifts the
  limit, and so does a login the allow-list itself lets in, which removes the admission.
  A maintainer's grant they had in the inviting project does come back: that project's maintainers
  can see it there.

`GET /me` has `access.manage`, `access.project` and `tokens.own` in `may`.

## 10. An invitation needs its maker (new, wave 2)

It works only while whoever made it could still give that role. That's checked when the link is
opened, when the login starts and under the lock when it's accepted. A person counts with their
roles now (groups as of their last login); a token must be there and not expired. Nothing is
deleted: if they get the role back within the 7 days, the link works again. The invited person sees
the same page as for a used link.

`GET /access/invites` and the 201 have `works` (bool) and `problem` (text or null), e.g. "github:max
is suspended" or "the token 'ci' was revoked". A maintainer sees the viewer and developer
invitations of their projects, whoever made them, with a `problem` that gives no reason.

## 11. Personal tokens (new, wave 2)

An entry in `tokens.json` with `owner: {id, name}`. Its principal is the person (`kind: "person"`,
with `token` set), with their roles worked out on every request and cut to the token's projects and
labs, so the checks people go through also decide for it. The scopes come on top. Code that doesn't
know about owners gets a principal with no rights.

| Route | Does |
| --- | --- |
| `GET /auth/tokens` | One's own: `[{id, name, scopes, labs, projects, created_at, expires_at, last_used_at, expired}]` |
| `POST /auth/tokens` | `{name, scopes, labs?, projects?, expires_in_days?}`. 201, the same plus `secret`, shown once. `scopes`: some of `read`, `submit`, `lab`. `expires_in_days`: 90 by default, 1 to 365. 422 `bad_token`, `no_project`, `no_lab` |
| `DELETE /auth/tokens/{id}` | 200 `{ok: true}`. 404 `no_token`, for another person's too |

Only on the TCP listener, and only for a person with a fresh login: any token gets 403.

- **Never:** an `admin` or `agent` scope, anything in `policy.FRESH`, being an admin. An admin's
  token is a maintainer of every project and lab-admin of every lab.
- **Restricted** as other tokens are: with `labs` or `projects` set, a run's project must be listed,
  and a lab's jobs are seen only for a listed lab.
- **401 with the reason** while the owner is suspended, has no role, may not log in, hasn't logged in
  for `auth.personal_token_login_days` (30), or has been forgotten. `/events` ends then too.
- **Groups are as of the last login.** Someone who left a team keeps what it gave them until they
  log in again or those days pass.
- 50 a person. Without `expires_at` (a hand-edited file) it counts as expired.
- `hil token revoke NAME` and binding an agent's name to a token skip personal tokens: anyone could
  give theirs the same name. By id works.
- Audit: `actor` is the person, with `with_token: {id, name}`. `GET /auth/session` has
  `token: {id, name}`.

## 12. Tokens someone leaves behind (new, wave 2)

A machine token outlives its maker's suspension on purpose, but not unnoticed.

- **Suspending** answers `{sessions_ended: n, tokens: [TokenBrief], paused_tokens: [TokenBrief],
  tokens_revoked: [TokenBrief]}`. `tokens`: those they made, and those made with one of these, that
  still work. `paused_tokens`: their personal ones, which work again after a restore.
  `revoke_tokens: true` revokes both kinds. `dry_run: true` changes nothing, adds `dry_run: true`,
  and `sessions_ended` is how many would end. It can be sent again for someone already suspended.
- **Taking away an admin grant** answers `tokens`: those of everyone who is no longer an admin,
  group grants included.
- **A dry run** refuses what the change would (`last_admin`, `config_admin`).
- **If `tokens.json` can't be read** after the change: 503 `tokens_unreadable`, saying the change
  was made. It lacks `tokens`.
- **`DELETE /tokens/{id}`** revokes the tokens it made too. `also` lists them and
  `also_revoked` has just their ids; in a dry run both say what would go.

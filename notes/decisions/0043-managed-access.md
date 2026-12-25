# 0043 · People and access managed from the dashboard

Status: proposed (Dec 25 2026), for the maintainer's review. Issue #175. Replaces "roles stay in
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

- **Who:** `access.manage`, which admins and `admin` tokens have. It needs a fresh login.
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

Person ids go in a path with `~` for `/`, as station ids do. All need `access.manage`.
Errors: `{"error": text, "code": code}`.

| Route | Does |
| --- | --- |
| `GET /access` | `{grants: [Grant + "known"], projects: [{id, url, policy}], labs: [{id, projects}], config_admins: [{subject, path}], groups: [subject]}`. `known`: config still has its project or lab. `groups`: teams and groups seen at logins |
| `POST /access/preview` | Body as a grant's. `{gains: [text], loses: [text], replaces: Grant or null}`. Changes nothing |
| `POST /access/grants` | `{subject, role, project?, lab?}`; replaces the subject's role there. 201, the Grant |
| `DELETE /access/grants/{id}` | 200 `{ok: true}` |
| `POST /access/people/{person}/suspend` | `{reason?}`. 200 `{sessions_ended: n}` |
| `POST /access/people/{person}/restore` | 200 `{ok: true}` |
| `GET /auth/people` | As 0041, plus for each person `state` (`active`, `waiting`, `suspended`), `suspension` (`{by, at, reason}` or null) and `config_admin`. Each role's `from`: `{grant: id or null, path: text or null, subject, group, by, at}`; `path` only for `auth.admins` |
| `GET /access/invites` | `[{id, role, project, lab, note, by, created_at, expires_at}]` |
| `POST /access/invites` | `{role, project?, lab?, note?}`. 201, the same plus `url`, shown once |
| `DELETE /access/invites/{id}` | 200 `{ok: true}` |
| `GET /tokens` | `[{id, name, scopes, labs, projects, created_at, created_by, expires_at, last_used_at, expired}]` (`tokens.manage`) |
| `POST /tokens` | `{name, scopes, labs?, projects?, expires_in_days?}`. 201, the same plus `secret`, shown once (`tokens.manage`) |
| `DELETE /tokens/{id}` | 200 `{ok: true}` (`tokens.manage`) |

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
Delegation to maintainers and personal tokens are a later part of #175.

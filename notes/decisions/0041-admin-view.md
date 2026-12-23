# 0041 · An admin view: people, roles, sessions and the audit log

Status: accepted by the maintainer (Dec 23 2026). Issue #116. Extends decisions 0016 (identity)
and 0040 (the dashboard's actions, whose section 10 left this out).

## 1. What's missing

Roles are spread over `auth.admins`, each repo's `roles:` and each lab's `admins:`, and a team
subject doesn't say who is in it. Nothing answers "what may this person do, and why?". Sessions
and the audit log have routes and commands, but no page.

## 2. What the view shows, and to whom

| | Admins (and `admin` tokens) | Maintainers, lab-admins | Others |
| --- | --- | --- | --- |
| People, their roles and where each comes from | yes | no | no |
| Sessions, and revoking one | yes | no | no |
| Audit log | all | their projects' and labs' events, as `GET /audit` already gives them | no |

People and sessions use the action `sessions.manage`, so they need a fresh login. `GET /me` reports
`sessions.manage` and `audit.read`, so the page can offer only what works.

## 3. Roles stay in config

Decision 0016, section 9, stands: the view explains `config.yaml` and never edits it. Its only
write is revoking a session, which the API already had.

## 4. The `person` table

- One row per person: provider, subject, login, name, email, groups, first and last login. Written
  in the same transaction as each new session.
- **Roles aren't stored.** They're worked out from the config on each request.
- **A command-line session never replaces newer data.** It carries what the provider said at the
  browser login behind it, which may be older than the person's latest one.
- **The email** is there only to check the allow-list again (`allow.users`, `allow.domains`). No
  route returns it.
- **Retention:** deleted `auth.people_keep_days` (default 400, as the audit log) after the last
  login, but not while a session is left. 0 keeps everyone.
- An index rebuild keeps the table, as it keeps sessions. An index that belonged to another
  results tree drops both. Earlier logins aren't imported from the audit log.
- No schema version: `migrate` makes any missing table.

## 5. One matcher, and looking changes nothing

- `roles._granted` decides who has which role, for `grants` (every request) and `explain` (the
  view), so the two can't disagree.
- A first match pins a name to an id, and a mismatch is audited. Looking at someone must do
  neither, so `explain`, the allow-list check and the list of sessions use `PinsSnapshot`, which
  only reads.
- A subject pinned to another id is reported on the person it names, since "why has Alice no
  role?" is otherwise hard to answer.

## 6. Considered and left out

- **Editing roles, invitations, local passwords, SCIM.** See section 3.
- **Past logins from the audit log instead of a table.** Its events don't hold a person's teams.
- **API tokens in the view.** They have no HTTP route today. A follow-up, if wanted.

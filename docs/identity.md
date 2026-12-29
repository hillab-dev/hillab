---
description: Let people log in to a coordinator through GitHub, Google, Microsoft Entra ID or another OpenID Connect provider, and give them roles.
keywords: SSO, single sign-on, OIDC
---

# Logging in and roles

Machines and CI talk to a coordinator with tokens. People log in instead, through GitHub, Google,
Microsoft Entra ID or any other OpenID Connect provider (Okta, Keycloak, Authentik...), either in a
browser or with `hil login` (`hil` is an alias for `hillab`). Logging in gives a person a session,
and the roles an admin gives them decide what they may do with it.

Login is optional. Without `auth:` in the config, the Unix socket and tokens work as usual and
there are no `/auth/` routes.

## Set up login

You need an account at a provider your people already use, and an `https://` address for the
coordinator that their browsers can reach (see
[HTTPS in front of the coordinator](#https-in-front-of-the-coordinator)). The coordinator doesn't
need to be on the internet. The provider sends the browser back to the coordinator and never calls
it itself, so a name on your LAN or VPN with a certificate the browsers trust is enough.

1. Register HIL Lab with the provider: [GitHub](#github), [Google](#google),
   [Microsoft Entra ID](#microsoft-entra-id) or
   [another OpenID Connect provider](#any-other-openid-connect-provider).
2. Add `auth:` to `config.yaml`, with who may log in and yourself as the first admin:

    ```yaml
    # <home>/config.yaml
    api:
      listen: 127.0.0.1:8470          # behind a reverse proxy that serves https
    auth:
      public_url: https://ci.example.com
      admins: [github:alice]          # you
      providers:
        - name: github
          kind: github
          client_id: Ov23li...
          client_secret: env:HL_GITHUB_SECRET
          allow: { orgs: [acme] }     # who may log in
    ```

3. Put the client secret in the daemon's environment, here as `HL_GITHUB_SECRET`, and restart the
   coordinator. It reads `config.yaml` only when it starts.
4. Open `<public_url>/auth/login` and [log in](#log-in).
5. [Give everyone else a role](#giving-people-roles). Until you do, they can log in but can't see
   anything.

`public_url` is where browsers reach the coordinator. It must be `https://` (only a loopback
address may be `http://`) and must not have a path. HIL Lab builds redirects from it, never from
the request.

A provider's `kind` is `github`, `google`, `entra` or `oidc`. GitLab, Okta, Keycloak and most
other identity services speak OpenID Connect, so use `oidc` for them. The kinds differ in which
allow-list entries they accept. Some setups of the `google` and `entra` kinds are
[untested with real accounts](platform-support.md#untested).

### The allow-list

Every provider needs an allow-list. For GitHub it can list `users`, `orgs` and `teams`
(`org/team`). For the other kinds it can list `users`, `groups` and `domains`. A provider without
one is a config error, so that "log in with GitHub" can't mean "anyone with a GitHub account".

The list is checked at login and again on every request, so once you've removed someone from it and
restarted the coordinator, their sessions stop working. To shut someone out without a restart,
[suspend them](#suspend-someone). An [invitation](#invitations) lets in someone the list doesn't.

An email in `allow.users` (anything with an `@`) matches only an email the provider says is
verified, never a login. GitHub doesn't give a verified email, so for GitHub, `users` lists
logins only.

For the other kinds, `allow.users` lists verified emails or `id/<sub>` (the provider's
immutable subject, matched exactly; for Entra, the person's Object ID). A bare name there is a
config error: it would match `preferred_username`, which people can often set themselves, so anyone
could claim a listed name before its owner first logs in. Use `groups` or `domains` to let everyone
else in.

Names in the allow-list are pinned the same way role subjects are (see [Renames](#renames)).
The first time a user, org or team name in `allow` lets someone in, HIL Lab pins it to the
provider's immutable id in `<home>/auth/pins.json`. If the name later arrives with a different
id, for example because an org was renamed and someone else took its old name, it no longer lets
anyone in, and the audit log gets `auth.pin_mismatch`. Google groups are pinned too. Entra's
groups are already ids, and an `oidc` provider's have no separate id, so those aren't pinned.

### GitHub

Create an OAuth App (Settings, Developer settings, OAuth Apps) with the callback URL
`<public_url>/auth/callback/<name>`, for example `https://ci.example.com/auth/callback/github`.
HIL Lab asks for `read:user read:org` and reads the person's id, login, organizations and
teams. For GitHub Enterprise, set `web:` and `api:` to your server's addresses.

### Google

```yaml
    - name: google
      kind: google
      client_id: 1234567890-abc.apps.googleusercontent.com
      client_secret: env:HL_GOOGLE_SECRET
      allow: { domains: [acme.com] }
```

1. In the Google Cloud console, set up the OAuth app and create a client of type "Web application".
   For the audience, choose Internal if the project belongs to your organization. Google then lets in
   nobody from outside it, even with an [invitation](#invitations). An External app in testing lets in
   only the test users you list, and warns them that Google hasn't verified it.
2. Add `<public_url>/auth/callback/<name>` as an authorized redirect URI, for example
   `https://ci.example.com/auth/callback/google`.
3. Put the client id in the config and the client secret in the environment.

What the allow-list matches:

- `domains` is the Google Workspace domain that Google reports for the account (the `hd` claim),
  not the part of the email after the `@`. A Google account made with an `acme.com` address
  outside your Workspace doesn't match. `gmail.com` is a config error.
- An email in `users` matches only a Gmail address or an account in a Workspace. Google checks any
  other address once, when the account is made, so it may belong to someone else by now. List
  that person as `id/<sub>`. The page that refuses them shows the id.

Google doesn't send groups at login. Without more setup, login, `users` and `domains` work, and no
group matches. To use groups:

1. Enable the Cloud Identity API in the client's Google Cloud project. Google also requires that
   your organization has Groups for Business turned on and lets people create groups.
2. Ask for the scope that reads groups:

   ```yaml
         scopes:
           - openid
           - profile
           - email
           - https://www.googleapis.com/auth/cloud-identity.groups.readonly
   ```

3. Write a group as `<domain>/<name>`. `firmware@acme.com` is `acme.com/firmware` in
   `allow.groups` and `google:@acme.com/firmware` as a role's subject.

HIL Lab reads the groups with the person's own access, at login, and doesn't keep the access
token. That includes nested groups, which Google documents only for Workspace Enterprise Standard,
Enterprise Plus and Enterprise for Education, and for Cloud Identity Premium. Other editions may get
them too, but don't count on it. Google also refuses if the person can't see the members of one of
their groups. When it refuses, HIL Lab asks for the groups the person is directly in.
Google leaves out the ones whose members they can't see, so some may be missing.

### Microsoft Entra ID

```yaml
    - name: entra
      kind: entra
      tenant: aaaabbbb-0000-cccc-1111-dddd2222eeee    # Directory (tenant) ID
      client_id: 00001111-aaaa-2222-bbbb-3333cccc4444 # Application (client) ID
      client_secret: env:HL_ENTRA_SECRET
      allow: { groups: [0049d944-a805-4680-9f54-3ab292090309] }
```

1. In the Entra admin center, register an application for accounts in your organization only.
2. Add `<public_url>/auth/callback/<name>` as a redirect URI of the "Web" platform, for example
   `https://ci.example.com/auth/callback/entra`.
3. Create a client secret and put its value in the environment. It has an end date, after which
   nobody can log in through Entra, so replace it before then and restart the coordinator.
4. For groups, open "Token configuration", choose "Add groups claim", and send the Group ID. In a
   large organization, choose "Groups assigned to the application" and assign the ones you use.

The first time someone logs in, Microsoft may ask them to let the application sign them in and read
their profile. An Entra admin can accept for the whole organization instead. If your tenant doesn't
let people accept for themselves, an admin has to.

`tenant` must be your own tenant's id. `common`, `organizations` and `consumers` are config errors,
because they let in accounts from outside your organization. Guests in your tenant can
log in if the allow-list lets them.

People and groups go by their Object ID, which the admin center shows. Write a person as
`id/<object id>` in `allow.users` and `entra:id/<object id>` as a role's subject, and a group as
`entra:@<object id>`. The Object ID stays the same if you register the application again. The
token's `sub` doesn't, so HIL Lab doesn't use it.

An email in `users`, or a `domains` entry, matches only if Entra says the address's domain is
verified. Entra doesn't by default. Under "Token configuration", add the optional claims `email`
and `xms_edov` to the ID token. Until then nobody gets in by email, and the page that refuses them
says so. Microsoft advises against using email to decide who gets access, because it can change,
so prefer groups or Object IDs.

Entra leaves the groups out for someone in more than 200. HIL Lab then asks Microsoft Graph for
them with the person's own access. This needs the delegated permission `User.Read`, which HIL Lab
asks for by default. National clouds, such as Azure Government, aren't supported by this kind.

### Any other OpenID Connect provider

```yaml
    - name: corp
      kind: oidc
      issuer: https://login.example.com/realms/acme
      client_id: hillab
      client_secret: env:HL_OIDC_SECRET
      groups_claim: groups          # the default
      allow: { groups: [firmware], domains: [acme.com] }
```

Register `<public_url>/auth/callback/<name>` as the redirect URI. HIL Lab finds the endpoints
by discovery and checks the ID token's issuer, audience, expiry, issue time and nonce. `domains`
matches only an email the provider says is verified.

A person's login is the provider's `preferred_username`. Without one, it's their email if that
is verified, and otherwise the `sub`. An unverified email is never used as a login.

The `issuer` (and GitHub's `web` and `api`) must be `https://`, as must the token and userinfo
endpoints that discovery finds. Only a loopback address may be `http://`.

### HTTPS in front of the coordinator

The daemon serves plain HTTP, so login needs a reverse proxy that terminates TLS in front of it,
mounted at the root of its name. [HTTPS and webhooks](deploying.md#https-and-webhooks) has
configurations for Caddy and nginx and says where the certificate can come from. Set
`auth.public_url` to the proxy's address. If the proxy runs on another host, set
`FORWARDED_ALLOW_IPS` to its address in the daemon's environment, so the audit log and its rate
limits see the clients' own addresses ([security](security.md#the-audit-log)).

## Log in

In a browser, open `<public_url>/auth/login`. If there are several providers, you choose one.

On the command line, log in from any machine, even over SSH:

```console
$ hil login --url https://ci.example.com
Open https://ci.example.com/auth/device?code=BCDF-GHJK
and check that it shows the code BCDF-GHJK.
Logged in to https://ci.example.com as github:alice until 2026-12-14T02:10:00.000Z.
```

Open the address in any browser and log in there if you aren't already. Check the code, the
requesting address and the client, then approve.

<figure class="diagram">
--8<-- "docs/diagrams/login.html"
</figure>

Only a browser login can approve a command-line login; one command-line session can't approve
another. The new session ends no later than the browser session that approved it. For
`auth.fresh`, it counts as a login at the time of that browser login.

The CLI keeps the session in `~/.config/hillab/credentials.json` (mode 0600), one per
coordinator. If `HILLAB_TOKEN` is set, it takes precedence. `--url` must be `https://` or a
loopback address. `hil login` refuses plain `http://` to another machine before it sends
anything, because the answer carries the session.

```console
$ hil whoami --url https://ci.example.com
github:alice (person, until 2026-12-14T02:10:00.000Z)
$ hil whoami                         # this machine's daemon, over its Unix socket
local (alice)
$ hil logout                          # --all: every session of yours, everywhere
```

`hil logout` ends the session on the coordinator and forgets it locally. If the coordinator
can't be reached, the CLI still forgets the session and tells you so. The session then ends when
it expires.

## Roles

A person who logs in can do only what their roles allow, and with no role that's nothing, not even
read. Tokens don't have roles; they have [scopes](operating.md#the-api-tokens-and-tls), labs and
projects. The Unix socket is the daemon's own user and may do everything.

A project is a `repos:` entry. It has three roles, each including the one before it: `viewer`,
`developer` and `maintainer`. A lab has one role, `lab-admin`. An admin may do everything, just
like the Unix socket.

| Action | viewer | developer | maintainer | lab-admin (own lab) |
| --- | --- | --- | --- | --- |
| Read the project's runs, records and consoles | yes | yes | yes | the jobs on its stations |
| See stations and leases | labs that allow the project | same | same | its lab |
| Submit or enqueue a run | – | yes | yes | – |
| Run a job again (`repro`) | – | yes | yes | jobs on its stations, on its stations |
| Lease a station | – | in labs that allow the project | same | yes |
| Approve an untrusted commit | – | – | by policy (default) | by policy (option) |
| Override a run | – | – | by policy (default) | by policy (option) |
| Drain, undrain, requalify | – | – | – | yes |
| See secrets' names and bindings | – | yes | yes | – |
| Set or remove a secret | – | – | yes | – |
| Read the audit log | – | – | its project's events | its lab's events |
| Make personal tokens for yourself | yes | yes | yes | yes |
| Give, change and take away viewer and developer, and invite to them | – | – | yes | – |
| Manage everyone's access, tokens and sessions, shut down | admins only | | | |

### Giving people roles

`auth.admins` in `config.yaml` names the first admin, who gives everyone else their roles and can
make other people admins. It's also the way back in if every other admin is gone. You can only
change it in the file, and the change takes a restart.

Every other role is given while the coordinator runs, and applies from the person's next request.
There are three ways to do it:

- On the dashboard's [Admin page](dashboard.md#admin).
- With `hil access` on the coordinator, as the daemon's own user (for a systemd service, write
  [`hillab-admin`](deploying.md#running-commands) in place of `hil`):

    ```console
    $ hil access grant github:@acme/firmware developer --project firmware
    $ hil access grant github:bo lab-admin --lab guest-bench
    $ hil access list
    $ hil access revoke github:bo --lab guest-bench
    ```

- With the API's [`/access` routes](api.md#peoples-access).

Each is a grant: one subject, one role, and the project or lab it's for. The coordinator keeps
grants in `<home>/auth/access.json`. A person has at most one role of their own in each project, so
a new one replaces the old, whether that named them by login or by id. Roles from their teams and
groups stay: to lower those, change the team's role.

To keep the roles in a file of your own, `hil access export` prints them as YAML, and
`hil access apply <file>` makes them match it. It shows what would change and asks first.

A subject is one of:

| Subject | Who |
| --- | --- |
| `github:alice` | The login `alice` at the provider named `github` (any case) |
| `github:@acme/fw-leads` | Members of a team (GitHub: `org/team`) |
| `github:@acme`, `corp:@engineering` | Members of an org, or of an OIDC provider's group |
| `google:@acme.com/firmware` | Members of the Google group `firmware@acme.com` |
| `entra:@0049d944-...` | Members of the Entra group with that Object ID |
| `github:id/583231` | The provider's immutable user id: survives a rename. For Entra, the Object ID |
| `"*"` | Everyone who can log in. Viewer only |

Some rules about subjects:

* Email addresses are never subjects.
* For any provider but GitHub, a login subject such as `corp:alice` is refused. An OIDC
  login is the `preferred_username`, which many providers let people change. Use the person's
  `sub` (`corp:id/<sub>`; for Entra, the Object ID) or a group (`corp:@firmware`) instead.
* A person gets the roles of every grant they match, combined. There are no deny rules.
* A one-person lab needs no grants, only `auth.admins: [github:me]`.
* A project nobody has a role in is for admins only.
* A grant for a project or lab that `config.yaml` no longer has gives nothing.

### Roles in an older config.yaml {#moving-roles-out-of-config}

Roles used to be in `config.yaml`, under `repos[].roles` and `labs[].admins`. Those no longer give
anyone anything, and the coordinator refuses to start while they're there. Copy them into the
access file, on the coordinator and as the daemon's own user:

```console
$ hil access import --dry-run     # what it would add
$ hil access import
```

It prints the lines to delete from `config.yaml`, and doesn't edit the file itself. Delete them,
then start the coordinator. Running the import twice adds nothing the second time. `auth.admins`
stays where it is.

### Who may approve and override

A repo's `policy.approve` and `policy.override` in `config.yaml` list the roles that may approve
untrusted commits and override runs. The default for both is `[maintainer]`.

* `lab-admin` in an override policy means the `lab-admin` of every lab where one of the run's failed
  or broken jobs ran. By overriding, they vouch that the lab was at fault.
* `lab-admin` in an approval policy means the `lab-admin` of every lab that allows the project,
  since that's where the approved code would run.
* By default nobody can approve their own pull request: a person whose login on the repo's forge
  is the PR's author can't approve its commit. `self_approve: true` allows it. Admins and the
  Unix socket are exempt, so a one-person lab still works.
* A `/hillab approve <sha>` comment from someone with write access counts as a maintainer's
  approval, so it only works if `maintainer` is in `policy.approve`. A comment from the PR's own
  author never counts, nor does one from someone [suspended](#suspend-someone).
* Approving and overriding need a login younger than `auth.fresh` (1 hour by default).

Refused approvals and overrides go to the audit log too, with the reason. So does any refused
attempt (401 or 403, for lack of a role, scope or recent login) at an action the log must record: a
drain or undrain, revoking a session, changing someone's access, or setting or removing a secret.
Refusals are rate-limited per caller, so they can't fill the disk. Records keep both `by` (the name)
and `by_id` (the stable id), so a rename can't hide who acted.

### Renames

The first time a login or team name matches, HIL Lab pins the name to the provider's immutable
id in `<home>/auth/pins.json`. If the name later arrives with a different id, because someone
took over the login or a team was deleted and created again, that grant gives no role and the
audit log gets `auth.pin_mismatch`. A rename can lose someone access, but never grants it.

To fix a wrong pin, remove its line from the file. An `id/` subject needs no pin.

### What a maintainer can manage

A maintainer gives and takes away `viewer` and `developer` in their own projects, for a person, a
team or everyone. They can't make someone a maintainer or take that role away, change who is
`lab-admin` anywhere, or suspend anyone, and they see only their own projects' grants.

They also can't find out who else has logged in. A login they type is stored as typed, unless the
project already has a grant for that person, and the coordinator doesn't say whether it knows the
name. Their role is checked again at the moment of the change, so one they've just lost no longer
counts.

## Invitations

An invitation is a link that gives one role, in one project or lab, to whoever accepts it first.
That person can log in even if the allow-list wouldn't let them, so you can bring in someone from
outside your org without editing `config.yaml`. They still need an account at one of your
providers.

If the allow-list already lets someone in, the invitation gives them only the role, and they still
lose access when they leave your org. Someone it doesn't let in can log in until you take away the
last role of their own.

Admins can make an invitation for any role but `admin`, and so can a token with the `admin` scope.
A project's maintainers can invite viewers and developers to it. People need a
[fresh login](#sessions) for this. Make one on the dashboard's
[Admin page](dashboard.md#invite-someone), or with the API:

```console
$ curl -X POST https://ci.example.com/access/invites \
    -H "Authorization: Bearer $HILLAB_TOKEN" -H "Content-Type: application/json" \
    -d '{"role": "developer", "project": "firmware", "note": "Sam, for the summer"}'
```

Use `lab` instead of `project` for `lab-admin`. The answer's `url` is the link. It's shown once,
because the coordinator keeps only a hash of its secret. The `note` is for whoever manages access
there: the invited person doesn't see it.

The link opens a page that says who invites them, to what and with which role. They log in there, or
accept with the account they're already logged in with. The page needs JavaScript.

- A link works once, for 7 days unless [`auth.invite_days`](config-format.md#auth) differs. The role
  goes to the account that accepts it, by the provider's immutable id.
- Anyone who has the link can use it, so send it privately.
- An invitation can't give `admin`, and it never lowers a role someone already has.
- A suspended person can't accept one.
- A link works only while whoever made it could still give that role. It stops if they're suspended,
  lose the role that let them, or can no longer log in, or if the token that made it is revoked or
  expires. If they get the role back in time, it works again.
- Someone from outside your org who comes in by a maintainer's invitation sees nothing of other
  projects, even those that [everyone who can log in](#giving-people-roles) may view. If they had roles here
  before, from when they were in the org, those don't come back either. An admin can give them more
  roles, directly or by invitation. Once the allow-list itself lets them in, these limits end.
- If the login fails, or the coordinator can't write the audit log, nothing changes and the link
  still works.

`GET /access/invites` lists the open ones, and says which no longer work and why. `DELETE
/access/invites/<id>` cancels one. A cancelled link stops working at once, even for someone who is
logging in with it. Maintainers see and cancel only the invitations they could make themselves.

## Suspend someone

Suspending a person ends their sessions and refuses their logins and requests, whatever roles they
have. Do it on their page in the dashboard's [Admin page](dashboard.md#a-persons-page), or on the
coordinator:

```console
$ hil access suspend github:bo --dry-run          # what it would do
$ hil access suspend github:bo --reason "Left on Friday"
$ hil access restore github:bo
```

Restoring them lets them log in again with the roles they have then. The sessions they had before
stay ended.

Their [personal tokens](#personal-tokens) stop too, and work again if you restore them. Tokens they
made for machines, and tokens made with those, keep working until you revoke them. Suspending
someone lists the ones that still work, with when each was last used. Add `--revoke-tokens` to
revoke them all at the same time, also for someone who is already suspended. Taking away someone's
last admin role lists the tokens they made in the same way.

Their `/hillab approve` comments on pull requests stop counting, if they log in with GitHub and the
repo is on the same GitHub. With any other provider or forge, HIL Lab can't tell whose comment it
is. Suspending someone here doesn't change what they may do on the forge: if they can still push to
the repo, their commits still run, so take away their access there too.

A station they hold on a lease stays theirs until the lease ends.

An admin named in `auth.admins` can't be suspended: take them out of `config.yaml` and restart the
coordinator first. If `auth.admins` is empty, the last admin can't be suspended, or lose that role.
An admin role given to a login nobody has used here, or at a provider that isn't configured, doesn't
count.

Over the API, `POST /access/people/{person}/suspend` takes `dry_run` and `revoke_tokens`.

## Who has logged in

The coordinator remembers each person who logs in, so an admin can see who has access and why
after their session ends. The dashboard's [Admin page](dashboard.md#admin) lists them, latest login
first, as does `GET /auth/people`:

- whether they're active, suspended, or waiting for a role;
- their roles, each with what it comes from: a grant, with who made it and when, or an entry in
  `auth.admins`;
- when they first and last logged in, and how many live sessions they have;
- whether they can still log in. If the allow-list doesn't let them, their roles give them nothing;
- any subject that names them but is [pinned](#renames) to another id, and so gives no role;
- why some or all of their groups are missing (`groups_missing`), if Google or Entra didn't give
  them all. A role from a missing group doesn't apply. Their other roles do.

It also lists the subjects of grants and `auth.admins` that match nobody who has logged in, which is
how a misspelled login or team shows up. Like the sessions, it's for admins with a fresh login, and
for tokens with the `admin` scope. Looking changes nothing.

HIL Lab learns a person's teams, orgs and groups only when they log in. A role that comes from
one is shown as of their last login.

For each person the coordinator keeps the login, name, email, groups and the two login times. It
uses the email only to check the allow-list, and the list has no email field. An OIDC provider that
sends no `preferred_username` can still make a verified email someone's login, and the login is
shown. A person is deleted 400 days after their last login (`auth.people_keep_days`). Their grants
stay, and someone suspended stays on the list.

## Sessions

| | |
| --- | --- |
| Lifetime | Browser: 12 h, and 2 h without use. Command line: 12 h. Set them in `auth.session`. |
| Storage | The coordinator keeps a hash of each session, never the session itself. |
| Ending one | `hil logout`, `logout --all`, or an admin's `hil session revoke`. It stops working on the next request. If the audit log can't be written, the session is revoked anyway and the answer is an error saying the revocation isn't recorded. |
| Fresh login | Approving, overriding, secrets, tokens, sessions, people's access and the audit log need a login younger than `auth.fresh` (1 h). Otherwise: 401 "log in again". |
| Browser | A `__Host-hl_session` cookie (`Secure`, `HttpOnly`, `SameSite=Lax`). Writes from a page need the `X-Hillab-CSRF` header (from `GET /auth/session`) and an `Origin` equal to `public_url`. |

Admins can see and end everyone's sessions, on the dashboard's [Admin page](dashboard.md#admin) or
with the CLI:

```console
$ hil session list --url https://ci.example.com
s_01JF...  github:alice  web  until 2026-12-14T02:10:00.000Z  100.64.0.7  Mozilla/5.0 ...
$ hil session revoke s_01JF... --url https://ci.example.com
```

Logins, failed logins, logouts, device approvals and revocations go to the audit log. No
session, code or state ever does.

## Personal tokens

A personal token lets your own scripts call the API as you. Unlike the tokens an admin makes with
`hil token create` on the coordinator, it can never do more than you can: every request is checked
against the roles you have at that moment, and against the token's own scopes, labs and projects.

```console
$ hil login --url https://ci.example.com
$ hil token create laptop --scope read --scope submit --url https://ci.example.com
$ hil token list --url https://ci.example.com
$ hil token revoke <id> --url https://ci.example.com
```

Or use [Your tokens](dashboard.md#your-tokens) on the dashboard.

Anyone with a role and a fresh login can make them, up to 50 each. The secret is shown once. Send it
as `Authorization: Bearer <token>`, or put it in `HILLAB_TOKEN` for the CLI.

- Its scopes are `read`, `submit` and `lab`.
- It always expires: after 90 days unless you say otherwise with `--expires`, and 365 at most.
  [`auth.personal_token_days` and `auth.personal_token_max_days`](config-format.md#auth) change both.
- `--project` and `--lab` restrict it further. Restricted to projects, it doesn't act as `lab-admin`
  unless you list that lab too. Restricted to labs, it can't act for a project unless you list one.
- It can't approve commits, override runs, read the audit log, or manage secrets, access, tokens or
  sessions. Those need you to log in.
- An admin's personal token isn't an admin. It acts as a `maintainer` of every project and a
  `lab-admin` of every lab, so it can't open the whole report at `/report`.

It stops working while you're suspended, have no role or can no longer log in, and when you haven't
logged in for 30 days (`auth.personal_token_login_days`). The 401 says which. Unless it has expired
or been revoked, it works again once that's put right.

The coordinator learns your teams and groups only when you log in. If you leave a team that gave you
a role, your personal tokens keep that role until your next login, or until those 30 days are up. To
stop someone at once, [suspend them](#suspend-someone).

Audit events from a personal token name you and the token. Admins see everyone's in `GET /tokens`
and on the [Admin page](dashboard.md#api-tokens), and can revoke them.

## If the audit log or the access file fails

- If the audit log can't be written, nobody can be given a role or restored. Taking a role away or
  suspending someone still works, and the answer is an error saying it isn't recorded.
- If `access.json` can't be read, everyone who logs in is refused with a 503 until it's repaired, and
  if people log in with GitHub, PR comments there approve nothing. Tokens and the Unix socket keep
  working. The coordinator's log says what's wrong with the file.

## Config checks

HIL Lab refuses a config that has any of these:

- a malformed subject;
- a provider prefix that isn't in `auth.providers`;
- a login subject for an OIDC provider;
- `"*"` anywhere but `viewer`;
- `repos[].roles` or `labs[].admins` without `auth:`;
- two repos with the same project name, or two labs with the same id. These two are refused
  with or without `auth:`, since secrets and tokens are bound by project and lab.

Each error names its place, such as `repos[2].roles.maintainer[1]`.

A new grant is checked the same way: its subject, its provider, and that its project or lab is in
`config.yaml`.

With `auth:`, `repos[].roles` and `labs[].admins` stop only the coordinator from starting
([move them](#moving-roles-out-of-config)). Other commands still load such a config.

When it starts, the coordinator warns if nobody is an admin, and about a `lab-admin` policy that no
lab with a lab-admin can satisfy.

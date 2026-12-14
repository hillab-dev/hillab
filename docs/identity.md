# Logging in and roles

Tokens are how machines and CI talk to a coordinator. People log in instead: through GitHub
or any OpenID Connect provider (Okta, Google, Keycloak, Authentik...), in a browser or with
`jigworks login`. A login gives a **session**, not a token. What a person may then do comes
from their **roles** in the coordinator's config. The design is decision
[0016](decisions/0016-identity-secrets-audit.md).

Without `auth:` in the config nothing changes: the Unix socket and tokens work as before, and
there are no `/auth/` routes.

## Set up login

Login needs the TCP listener and an `https://` address the person's browser can reach (see
[HTTPS in front of the coordinator](#https-in-front-of-the-coordinator)). It doesn't need to be
on the internet: the provider sends the browser back to the coordinator, it never calls it. A
name on your LAN or VPN with a certificate the browsers trust is enough.

```yaml
# <home>/config.yaml
api:
  listen: 127.0.0.1:8470          # behind a reverse proxy that serves https
auth:
  public_url: https://ci.example.com
  admins: [github:alice]
  providers:
    - name: github
      kind: github
      client_id: Ov23li...
      client_secret: env:JW_GITHUB_SECRET
      allow: { orgs: [acme] }
```

- **`public_url`** is where browsers reach the coordinator. It must be `https://` (only a
  loopback address may be `http://`) and has no path. Redirects are built from it, never from
  the request.
- **Every provider needs an allow-list**: `users`, `orgs` and `teams` (`org/team`) for GitHub,
  `users`, `groups` and `domains` for OIDC. Without one the config is refused: "log in with
  GitHub" must not mean "anyone with a GitHub account". The list is checked at login and again
  on every request, so removing someone from it takes effect at once.
- **Names in the allow-list are pinned**, as role subjects are (see [Renames](#renames)): the
  first time a user, org or team name in `allow` lets someone in, it is pinned to the provider's
  immutable id in `<home>/auth/pins.json`. If the name later comes with another id (an org was
  renamed and someone else took its old name), it no longer lets anyone in, and the audit log
  gets `auth.pin_mismatch`. An OIDC provider's groups have no separate id and aren't pinned.
- **An email in `allow.users`** (it has an `@`) matches only an email the provider says is
  verified, never a login. GitHub gives no verified email, so there `users` lists logins only.
- **An OIDC provider's `allow.users`** lists verified emails or `id/<sub>` (the provider's
  immutable subject, matched exactly), never a bare name: `preferred_username` is often the
  person's own to set, so anyone could take a listed name before its owner first logs in. A bare
  name there is a config error. Use `groups` or `domains` for everyone else.
- **Secrets** go in the environment: `client_secret: env:NAME`.

### HTTPS in front of the coordinator

The daemon serves plain HTTP; put a reverse proxy that terminates TLS in front of it, on the
same host or another. Any proxy works if it passes the `Host` and `X-Forwarded-For` headers and
upgrades websockets (agents' tunnels and lease consoles use them). With Caddy, which gets and
renews the certificate itself:

```
# Caddyfile
ci.example.com {
    reverse_proxy 127.0.0.1:8470
}
```

With nginx and a certificate you already have:

```nginx
server {
    listen 443 ssl;
    server_name ci.example.com;
    ssl_certificate     /etc/ssl/ci.example.com.crt;
    ssl_certificate_key /etc/ssl/ci.example.com.key;
    location / {
        proxy_pass http://127.0.0.1:8470;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
    }
}
```

The certificate can come from a public CA (for a name in DNS, even one that resolves only
inside your network, with a DNS challenge) or from your organization's own CA, if the browsers
and the machines that run `jigworks login` trust it. An overlay network's built-in HTTPS works
too, as an option: Tailscale's `tailscale serve --bg 8470` gives `https://<host>.<tailnet>.ts.net`
to the tailnet's members. Nothing in Jigworks depends on it.

Set `auth.public_url` to the proxy's address. If the proxy runs on another host, set
`FORWARDED_ALLOW_IPS` to its address in the daemon's environment, so client addresses in the
audit log and the rate limits are the clients', not the proxy's (see [Security](security.md)).
Agents and workers may keep using the plain listener on a private network, or use the
`https://` address.

### GitHub

Create an OAuth App (Settings, Developer settings, OAuth Apps) with the callback URL
`<public_url>/auth/callback/<name>`, for example `https://ci.example.com/auth/callback/github`.
Jigworks asks for `read:user read:org` and reads the person's id, login, organizations and
teams. For GitHub Enterprise, set `web:` and `api:` to your server's addresses.

### OpenID Connect

```yaml
    - name: corp
      kind: oidc
      issuer: https://login.example.com/realms/acme
      client_id: jigworks
      client_secret: env:JW_OIDC_SECRET
      groups_claim: groups          # the default
      allow: { groups: [firmware], domains: [acme.com] }
```

Register `<public_url>/auth/callback/<name>` as the redirect URI. Jigworks finds the
endpoints by discovery and checks the ID token's issuer, audience, expiry, issue time and nonce.
`domains` matches only an email the provider says is verified.

A person's login is the provider's `preferred_username`; without one, their email if it is
verified; otherwise the `sub`. An unverified email is never a login.

The `issuer` (and GitHub's `web` and `api`) must be `https://`, as must the token and userinfo
endpoints that discovery finds; only a loopback address may be `http://`.

## Log in

**In a browser**, open `<public_url>/auth/login`. With several providers you choose one.

**On the command line**, from any machine, even over SSH:

```console
$ jigworks login --url https://ci.example.com
Open https://ci.example.com/auth/device?code=BCDF-GHJK
and check that it shows the code BCDF-GHJK.
Logged in to https://ci.example.com as github:alice until 2026-12-14T02:10:00.000Z.
```

Open the address in any browser, log in there if you aren't, check the code, the requesting
address and the client, and approve. Only a browser login can approve: a command line's
session can't approve another. The new session ends no later than the browser session that
approved it, and counts as a login at the time of that browser login (for `auth.fresh`). The CLI keeps the session in
`~/.config/jigworks/credentials.json` (mode 0600), one per coordinator. `JIGWORKS_TOKEN`, when
set, wins over it. `--url` must be `https://` (or a loopback address): `jigworks login` refuses
plain `http://` to another machine before it sends anything, since the answer carries the
session.

```console
$ jigworks whoami --url https://ci.example.com
github:alice (person, until 2026-12-14T02:10:00.000Z)
$ jigworks whoami                      # this machine's daemon, over its Unix socket
local (alice)
$ jigworks logout                       # --all: every session of yours, everywhere
```

`logout` ends the session on the coordinator and forgets it locally. If the coordinator can't
be reached it still forgets it, and says so; the session then ends when it expires.

## Sessions

| | |
| --- | --- |
| Lifetime | Browser: 12 h, and 2 h without use. Command line: 12 h. Set them in `auth.session`. |
| Storage | The coordinator keeps a hash of each session, never the session itself. |
| Ending one | `jigworks logout`, `logout --all`, or an admin's `jigworks session revoke`. It stops working on the next request. If the audit log can't be written, the session is revoked anyway and the answer is an error saying the revocation isn't recorded. |
| Fresh login | Approving, overriding, secrets, tokens, sessions and the audit log need a login younger than `auth.fresh` (1 h). Otherwise: 401 "log in again". |
| Browser | A `__Host-jw_session` cookie (`Secure`, `HttpOnly`, `SameSite=Lax`). Writes from a page need the `X-Jigworks-CSRF` header (from `GET /auth/session`) and an `Origin` equal to `public_url`. |

Admins see and end everyone's sessions:

```console
$ jigworks session list --url https://ci.example.com
s_01JF...  github:alice  web  until 2026-12-14T02:10:00.000Z  100.64.0.7  Mozilla/5.0 ...
$ jigworks session revoke s_01JF... --url https://ci.example.com
```

Logins, failed logins, logouts, device approvals and revocations go to the audit log. No
session, code or state ever does.

## Roles

People who log in (see decision [0016](decisions/0016-identity-secrets-audit.md)) get **roles**
from `config.yaml`. Tokens don't have roles: they keep their scopes, labs and projects, as
before. The Unix socket is the daemon's own user and may do everything.

A **project** is a `repos:` entry. It has three roles, each including the one before:
`viewer`, `developer` and `maintainer`. A **lab** has `lab-admin`. An **admin** (a person in
`auth.admins`) may do everything, as the Unix socket.

| Action | viewer | developer | maintainer | lab-admin (own lab) |
| --- | --- | --- | --- | --- |
| Read the project's runs, records and consoles | yes | yes | yes | the jobs on its stations |
| See stations and leases | labs that allow the project | same | same | its lab |
| Submit or enqueue a run | – | yes | yes | – |
| Rerun a job (`repro`) | – | yes | yes | jobs on its stations, on its stations |
| Lease a station | – | in labs that allow the project | same | yes |
| Approve an untrusted commit | – | – | by policy (default) | by policy (option) |
| Override a run | – | – | by policy (default) | by policy (option) |
| Drain, undrain, requalify | – | – | – | yes |
| See secrets' names and bindings | – | yes | yes | – |
| Set or remove a secret | – | – | yes | – |
| Read the audit log | – | – | its project's events | its lab's events |
| Manage tokens and others' sessions, shut down | admins only | | | |

### Who gets a role

Roles are set on the entry they protect:

```yaml
auth:
  public_url: https://jw.example.net
  admins: [github:beriberikix]
  providers:
    - { name: github, kind: github, client_id: Ov23li..., client_secret: env:JW_GITHUB_SECRET,
        allow: { orgs: [acme] } }
repos:
  - url: https://github.com/acme/firmware
    roles:
      maintainer: [github:alice, github:@acme/fw-leads]
      developer:  [github:@acme/firmware]
      viewer:     ["*"]
    policy: { approve: [maintainer], override: [maintainer, lab-admin], self_approve: false }
labs:
  - id: guest-bench
    admins: [github:bob]
```

A subject is one of:

| Subject | Who |
| --- | --- |
| `github:alice` | The login `alice` at the provider named `github` (any case) |
| `github:@acme/fw-leads` | Members of a team (GitHub: `org/team`) |
| `github:@acme`, `corp:@engineering` | Members of an org, or of an OIDC provider's group |
| `github:id/583231` | The provider's immutable user id: survives a rename |
| `"*"` | Anyone who may log in. Viewer only |

* Email addresses are never subjects.
* For an **OpenID Connect** provider, a login subject (`corp:alice`) is refused: an OIDC
  login is the `preferred_username`, which many providers let people change. Use the person's
  `sub` (`corp:id/<sub>`) or a group (`corp:@firmware`).
* A person's roles are **every** entry it matches, together. There are no deny rules.
* **With login configured, no match means no rights**, reads included. A one-person lab needs
  one line: `auth.admins: [github:me]`.
* A repo without `roles:` is for admins only.

### Renames

The first time a login or a team name matches, Jigworks pins the name to the provider's
immutable id, in `<home>/auth/pins.json`. If the name later comes with another id (someone
took over the login, or a team was deleted and made again), that entry gives no role, and the
audit log gets `auth.pin_mismatch`. A rename loses access; it never grants it. To fix a wrong
pin, remove its line from the file. An `id/` subject needs no pin.

### Approve and override

`policy.approve` and `policy.override` list the roles that may act; the default is
`[maintainer]`.

* `lab-admin` for an **override** means admin of every lab where one of the run's failed or
  broken jobs ran: they vouch that the lab failed, not the code.
* `lab-admin` for an **approval** means admin of every lab that allows the project, where the
  approved code would run.
* **No self-approval** by default: a person whose login on the repo's forge is the PR's author
  can't approve its commit. `self_approve: true` allows it. Admins and the Unix socket are
  exempt, so a one-person lab works.
* A `/jigworks approve <sha>` comment by someone with write access counts as a maintainer's
  approval, so only if `maintainer` is in `policy.approve`. The PR's own author's comment never
  counts.
* Approving and overriding need a login younger than `auth.fresh` (default 1 hour).
* A refused approval or override is in the audit log too, with the reason, as is any refused
  attempt (401 or 403, for lack of a role, scope or recent login) at an action the log must
  record: a drain or undrain, revoking a session, setting or removing a secret. Refusals are
  rate-limited per caller, so they can't fill the disk. Records keep `by`
  (the name) and `by_id` (the stable id), so a rename can't hide who acted.

### Checks on the config

Jigworks refuses a config with a malformed subject, a provider prefix that isn't in
`auth.providers`, a login subject for an OIDC provider, `"*"` anywhere but `viewer`, roles or
lab admins without `auth:`, two repos with the same project name or two labs with the same id
(these two with or without `auth:`, since secrets and tokens are bound by project and lab). Each
error names its place, such as `repos[2].roles.maintainer[1]`. It warns, without refusing, about
an empty `auth.admins` and a `lab-admin` policy that no lab with admins can satisfy.

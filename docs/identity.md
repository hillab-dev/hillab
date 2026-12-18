# Logging in and roles

Machines and CI talk to a coordinator with tokens. People log in instead, through GitHub or any
OpenID Connect provider (Okta, Google, Keycloak, Authentik...), either in a browser or with
`hillab login`. Logging in gives a person a session, not a token. What they may do with it
comes from the roles the coordinator's config gives them.

Login is optional. Without `auth:` in the config, the Unix socket and tokens work as usual and
there are no `/auth/` routes.

## Set up login

Login needs the TCP listener and an `https://` address the person's browser can reach (see
[HTTPS in front of the coordinator](#https-in-front-of-the-coordinator)). The coordinator
doesn't need to be on the internet. The provider sends the browser back to the coordinator and
never calls the coordinator itself, so a name on your LAN or VPN with a certificate the browsers
trust is enough.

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
      client_secret: env:HL_GITHUB_SECRET
      allow: { orgs: [acme] }
```

`public_url` is where browsers reach the coordinator. It must be `https://` (only a loopback
address may be `http://`) and must not have a path. HIL Lab builds redirects from it, never from
the request.

Put secrets in the environment: `client_secret: env:NAME`.

A provider's `kind` is `github` or `oidc`. GitLab, Google, Keycloak and most other identity
services speak OpenID Connect, so use `oidc` for them. The two kinds differ in which allow-list
entries they accept, as the next section explains.

### The allow-list

Every provider needs an allow-list. For GitHub it can list `users`, `orgs` and `teams`
(`org/team`). For OIDC it can list `users`, `groups` and `domains`. A provider without one is a
config error, because "log in with GitHub" must not mean "anyone with a GitHub account". The
list is checked at login and again on every request, so removing someone from it takes effect
at once.

An email in `allow.users` (anything with an `@`) matches only an email the provider says is
verified, never a login. GitHub doesn't give a verified email, so for GitHub, `users` lists
logins only.

For an OIDC provider, `allow.users` lists verified emails or `id/<sub>` (the provider's
immutable subject, matched exactly). A bare name there is a config error. `preferred_username`
is often something people set themselves, so anyone could claim a listed name before its owner
first logs in. Use `groups` or `domains` to let everyone else in.

Names in the allow-list are pinned the same way role subjects are (see [Renames](#renames)).
The first time a user, org or team name in `allow` lets someone in, HIL Lab pins it to the
provider's immutable id in `<home>/auth/pins.json`. If the name later arrives with a different
id, for example because an org was renamed and someone else took its old name, it no longer lets
anyone in, and the audit log gets `auth.pin_mismatch`. An OIDC provider's groups have no
separate id, so they aren't pinned.

### GitHub

Create an OAuth App (Settings, Developer settings, OAuth Apps) with the callback URL
`<public_url>/auth/callback/<name>`, for example `https://ci.example.com/auth/callback/github`.
HIL Lab asks for `read:user read:org` and reads the person's id, login, organizations and
teams. For GitHub Enterprise, set `web:` and `api:` to your server's addresses.

### OpenID Connect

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

The daemon serves plain HTTP, so put a reverse proxy that terminates TLS in front of it, on the
same host or another one. Any proxy works if it passes the `Host` and `X-Forwarded-For` headers
and upgrades websockets. Agents' tunnels and lease consoles use websockets.

With Caddy, which gets and renews the certificate itself:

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

The certificate can come from a public CA or from your organization's own CA. A public CA works
for any name in DNS, even one that resolves only inside your network, if you use a DNS
challenge. An internal CA works if the browsers and the machines that run `hillab login` trust
it.

An overlay network's built-in HTTPS is another option. For example, Tailscale's
`tailscale serve --bg 8470` gives the tailnet's members `https://<host>.<tailnet>.ts.net`.
Nothing in HIL Lab depends on it.

Set `auth.public_url` to the proxy's address. If the proxy runs on another host, set
`FORWARDED_ALLOW_IPS` to its address in the daemon's environment. Then the client addresses in
the audit log and the rate limits are the clients' own rather than the proxy's (see
[Security](security.md)). Agents and workers can keep using the plain listener on a private
network, or use the `https://` address.

## Log in

In a browser, open `<public_url>/auth/login`. If there are several providers, you choose one.

On the command line, log in from any machine, even over SSH:

```console
$ hillab login --url https://ci.example.com
Open https://ci.example.com/auth/device?code=BCDF-GHJK
and check that it shows the code BCDF-GHJK.
Logged in to https://ci.example.com as github:alice until 2026-12-14T02:10:00.000Z.
```

Open the address in any browser and log in there if you aren't already. Check the code, the
requesting address and the client, then approve.

Only a browser login can approve a command-line login; one command-line session can't approve
another. The new session ends no later than the browser session that approved it. For
`auth.fresh`, it counts as a login at the time of that browser login.

The CLI keeps the session in `~/.config/hillab/credentials.json` (mode 0600), one per
coordinator. If `HILLAB_TOKEN` is set, it takes precedence. `--url` must be `https://` or a
loopback address. `hillab login` refuses plain `http://` to another machine before it sends
anything, because the answer carries the session.

```console
$ hillab whoami --url https://ci.example.com
github:alice (person, until 2026-12-14T02:10:00.000Z)
$ hillab whoami                      # this machine's daemon, over its Unix socket
local (alice)
$ hillab logout                       # --all: every session of yours, everywhere
```

`hillab logout` ends the session on the coordinator and forgets it locally. If the coordinator
can't be reached, the CLI still forgets the session and tells you so. The session then ends when
it expires.

## Roles

People who log in get roles from `config.yaml`. Tokens don't have roles; they have scopes, labs
and projects. The Unix socket is the daemon's own user and may do everything.

A project is a `repos:` entry. It has three roles, each including the one before it: `viewer`,
`developer` and `maintainer`. A lab has one role, `lab-admin`. An admin (a person listed in
`auth.admins`) may do everything, just like the Unix socket.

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

### Giving people roles

You set roles on the entry they protect:

```yaml
auth:
  public_url: https://hl.example.net
  admins: [github:alice]
  providers:
    - { name: github, kind: github, client_id: Ov23li..., client_secret: env:HL_GITHUB_SECRET,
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

Some rules about subjects:

* Email addresses are never subjects.
* For an OpenID Connect provider, a login subject such as `corp:alice` is refused. An OIDC
  login is the `preferred_username`, which many providers let people change. Use the person's
  `sub` (`corp:id/<sub>`) or a group (`corp:@firmware`) instead.
* A person gets the roles of every entry they match, combined. There are no deny rules.
* Once login is configured, a person who matches nothing has no rights, not even to read. A
  one-person lab needs one line: `auth.admins: [github:me]`.
* A repo without `roles:` is for admins only.

### Who may approve and override

`policy.approve` and `policy.override` list the roles that may approve untrusted commits and
override runs. The default for both is `[maintainer]`.

* `lab-admin` in an override policy means an admin of every lab where one of the run's failed or
  broken jobs ran. By overriding, they vouch that the lab failed, not the code.
* `lab-admin` in an approval policy means an admin of every lab that allows the project, since
  that's where the approved code would run.
* By default nobody can approve their own pull request: a person whose login on the repo's forge
  is the PR's author can't approve its commit. `self_approve: true` allows it. Admins and the
  Unix socket are exempt, so a one-person lab still works.
* A `/hillab approve <sha>` comment from someone with write access counts as a maintainer's
  approval, so it only works if `maintainer` is in `policy.approve`. A comment from the PR's own
  author never counts.
* Approving and overriding need a login younger than `auth.fresh` (1 hour by default).

Refused approvals and overrides go to the audit log too, with the reason. So does any refused
attempt (401 or 403, for lack of a role, scope or recent login) at an action the log must
record: a drain or undrain, revoking a session, or setting or removing a secret. Refusals are
rate-limited per caller, so they can't fill the disk. Records keep both `by` (the name) and
`by_id` (the stable id), so a rename can't hide who acted.

### Renames

The first time a login or team name matches, HIL Lab pins the name to the provider's immutable
id in `<home>/auth/pins.json`. If the name later arrives with a different id, because someone
took over the login or a team was deleted and created again, that entry gives no role and the
audit log gets `auth.pin_mismatch`. A rename can lose someone access, but it can never grant it.

To fix a wrong pin, remove its line from the file. An `id/` subject needs no pin.

## Sessions

| | |
| --- | --- |
| Lifetime | Browser: 12 h, and 2 h without use. Command line: 12 h. Set them in `auth.session`. |
| Storage | The coordinator keeps a hash of each session, never the session itself. |
| Ending one | `hillab logout`, `logout --all`, or an admin's `hillab session revoke`. It stops working on the next request. If the audit log can't be written, the session is revoked anyway and the answer is an error saying the revocation isn't recorded. |
| Fresh login | Approving, overriding, secrets, tokens, sessions and the audit log need a login younger than `auth.fresh` (1 h). Otherwise: 401 "log in again". |
| Browser | A `__Host-hl_session` cookie (`Secure`, `HttpOnly`, `SameSite=Lax`). Writes from a page need the `X-Hillab-CSRF` header (from `GET /auth/session`) and an `Origin` equal to `public_url`. |

Admins can see and end everyone's sessions:

```console
$ hillab session list --url https://ci.example.com
s_01JF...  github:alice  web  until 2026-12-14T02:10:00.000Z  100.64.0.7  Mozilla/5.0 ...
$ hillab session revoke s_01JF... --url https://ci.example.com
```

Logins, failed logins, logouts, device approvals and revocations go to the audit log. No
session, code or state ever does.

## Config checks

HIL Lab refuses a config that has any of these:

- a malformed subject;
- a provider prefix that isn't in `auth.providers`;
- a login subject for an OIDC provider;
- `"*"` anywhere but `viewer`;
- roles or lab admins without `auth:`;
- two repos with the same project name, or two labs with the same id. These two are refused
  with or without `auth:`, since secrets and tokens are bound by project and lab.

Each error names its place, such as `repos[2].roles.maintainer[1]`.

HIL Lab warns, without refusing, about an empty `auth.admins` and about a `lab-admin` policy
that no lab with admins can satisfy.

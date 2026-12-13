# Logging in and roles

Tokens are how machines and CI talk to a coordinator. People log in instead: through GitHub
or any OpenID Connect provider (Okta, Google, Keycloak, Authentik...), in a browser or with
`jigworks login`. A login gives a **session**, not a token. What a person may then do comes
from their **roles** in the coordinator's config. The design is decision
[0016](decisions/0016-identity-secrets-audit.md).

Without `auth:` in the config nothing changes: the Unix socket and tokens work as before, and
there are no `/auth/` routes.

## Set up login

Login needs the TCP listener and an address the person's browser can reach. It doesn't need to
be on the internet: the provider sends the browser back to the coordinator, it never calls it.
A tailnet HTTPS name is enough.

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
- **Secrets** go in the environment: `client_secret: env:NAME`.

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
address and the client, and approve. The CLI keeps the session in
`~/.config/jigworks/credentials.json` (mode 0600), one per coordinator. `JIGWORKS_TOKEN`, when
set, wins over it.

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
| Ending one | `jigworks logout`, `logout --all`, or an admin's `jigworks session revoke`. It stops working on the next request. |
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

To come with roles (decision 0016, section 4): until then, a person who logs in may do nothing.

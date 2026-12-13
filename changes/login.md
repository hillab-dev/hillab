* People log in (decision 0016, section 3): through GitHub (OAuth with PKCE, scopes
  `read:user read:org`) or any OpenID Connect provider (discovery, PKCE, `state` and `nonce`;
  the ID token's issuer, audience, expiry, issue time and nonce are checked). Configure them
  under `auth.providers`; each needs an allow-list (`users`, `orgs`, `teams`, `groups` or
  verified email `domains`), checked at login and again on every request. See "Logging in and
  roles" in the docs.
* `jigworks login --url URL` logs in from any machine, over SSH too: it shows a code, you
  approve it in a browser, and the CLI keeps the session in
  `~/.config/jigworks/credentials.json` (0600). `JIGWORKS_TOKEN` still wins when set.
  `jigworks logout [--all]`, `jigworks whoami` and, for admins, `jigworks session list|revoke`.
* Sessions are opaque (`jwsess_...`); the coordinator keeps only their SHA-256, in a `session`
  table of its database. Browser sessions last 12 hours, 2 hours idle; CLI sessions 12 hours
  (`auth.session`). Logout, `--all` and an admin's revoke take effect on the next request.
* Browser sessions use a `__Host-jw_session` cookie (`Secure`, `HttpOnly`, `SameSite=Lax`).
  Writes with it need the `X-Jigworks-CSRF` header and an `Origin` equal to `auth.public_url`;
  bearer requests are exempt. Redirects come only from `public_url`, and the page to return to
  after login must be a local path.
* New routes, on the TCP listener and only with `auth:` configured: `/auth/login`,
  `/auth/callback/<provider>`, `/auth/logout`, `/auth/session`, `/auth/device`,
  `/auth/device/token` and, for admins, `/auth/sessions`. Every answer is `no-store`.
* Config checks: a provider without an allow-list, an `http://` public URL (other than
  loopback), `auth` without `api.listen`, two providers with one name, or an `oidc` provider
  without `issuer` are refused.
* Logins, failed logins (with a reason), logouts and device approvals go to the audit log;
  revoking a session is a required event, so it fails closed. No session, code or state is
  ever logged or audited.

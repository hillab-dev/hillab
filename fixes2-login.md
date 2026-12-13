* `jigworks login` refuses a `--url` that is plain `http://` to another machine before it sends
  anything: the device flow's answer carries the session (https, or a loopback address).
* An OpenID Connect provider's `allow.users` lists verified emails or `id/<sub>` (the
  provider's subject, matched exactly). A bare name is a config error, and never matches an
  OIDC login: `preferred_username` is often the person's own to set, so someone else could take
  a listed name before its owner first logged in. **Upgrade note:** replace bare names in an
  OIDC provider's `allow.users` with the person's email or `id/<sub>`, or the config is refused.
  GitHub logins are unchanged.
* Refused attempts at audited actions are in the audit log (`outcome: refused`, best effort,
  rate-limited): a token or person refused by a route's coarse check (401 or 403: no scope, no
  role anywhere, no recent login) at approve, override, drain, undrain, requalify, session
  revoke and secret set/remove, with the run, station (and its lab), session or secret, and the
  client's address; and the override route's own check of a token's project.

### Security (M4 review, stream LOGIN)

- Only a browser (web) session can approve a `jigworks login` device code, on the page and in
  the form POST. The new command-line session ends no later than the approving session and keeps
  its login time, so it can't extend a login or reset `auth.fresh`.
- OpenID Connect: an unverified email is never used as a person's login. An `allow.users`
  entry with an `@` matches only an email the provider says is verified; for GitHub providers
  such entries are a config error.
- An `Authorization: Bearer` header with nothing after it is a 401 on the `/auth/` routes, and
  never exempts a cookie request from the CSRF check (`SessionStore.check_csrf` takes
  `via_bearer`).
- A provider's `issuer`, and GitHub's `web` and `api`, must be `https://` (loopback excepted);
  login refuses a discovered `token_endpoint` or `userinfo_endpoint` that isn't https.
- Allow-list names (users; GitHub orgs and teams) are pinned to the provider's immutable ids in
  `<home>/auth/pins.json`, as role subjects are: a name that a rename hands to someone else no
  longer lets them in (`auth.pin_mismatch` in the audit log).
- Role subjects of the form `<provider>:<login>` for an OIDC provider are a config error
  (`preferred_username` isn't stable): use `<provider>:id/<sub>` or a group.
- `forge_actor(provider, login, author_id=...)`: with the forge's id, the actor id is
  `forge:<provider>:id/<author_id>`.
- Session revocation (`DELETE /auth/sessions/{id}`, `logout?all=1`) goes ahead when the audit
  log can't be written, answering 503 with an error saying it isn't recorded (as
  `jigworks token revoke`), and logs a warning.

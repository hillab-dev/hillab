### Security (M4 review fixes: routes and the CLI client)

- `POST /runs` over TCP no longer lets the caller choose the event: it is always `manual`, and any other value is refused with 422. Before this, a `submit` token could send `event: push` with a main ref and a feature-branch commit, and get a secret bound to `refs/heads/main`. The Unix socket still takes the caller's event.
- `POST /runs` now checks `ref` and `commit` against the same patterns as `POST /submit`. The two routes share one definition, so neither value can look like a git option or be a symbolic name.
- `POST /submit` now needs the `submit` action in the project: a developer, or a token for that project. A viewer of a project could start runs of it before.
- A request whose `Authorization` header is present but empty, or not `Bearer <credential>`, now gets 401. It no longer falls through to the session cookie, which skipped the cookie's CSRF check.
- A refused drain, undrain or requalify (a station in a lab the caller may not operate) is now audited as `station.drained`, `station.returned` or `station.requalified` with `outcome: refused` and the reason. The refusal stands even if the audit log is down.
- The OpenAPI document now names the scope and action (`x-jigworks-scope`, `x-jigworks-action`) of the routes added through `include_router` too: `/submit`, `/audit`, `/secrets/*` and `/auth/sessions*`.
- `POST /approvals` takes an optional `repo`: the repo the commit waits in.
- The API passes the caller to the daemon for a TCP repro, so the audit names the caller and not a local user. It also passes the caller for agent registration, so a worker's name can be tied to its token.
- `jigworks submit` no longer sends its `Authorization` header when it follows a redirect. The daemon client never followed redirects; it now reports one as an error.
- The CLI refuses to send a login session (`jwsess_`) over plain http to another machine and asks for the https URL. It prints a warning on stderr when it sends a token that way.

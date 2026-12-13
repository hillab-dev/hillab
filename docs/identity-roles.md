# Identity and roles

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
* A refused approval or override is in the audit log too, with the reason. Records keep `by`
  (the name) and `by_id` (the stable id), so a rename can't hide who acted.

### Checks on the config

Jigworks refuses a config with a malformed subject, a provider prefix that isn't in
`auth.providers`, `"*"` anywhere but `viewer`, roles or lab admins without `auth:`, or (with
`auth:`) two repos with the same project name. Each error names its place, such as
`repos[2].roles.maintainer[1]`. It warns, without refusing, about an empty `auth.admins` and a
`lab-admin` policy that no lab with admins can satisfy.

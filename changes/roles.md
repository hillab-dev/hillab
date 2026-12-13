* People who log in get roles from config (decision 0016, section 4): `viewer`, `developer` and
  `maintainer` per repo (`repos[].roles`), `lab-admin` per lab (`labs[].admins`), and admins
  (`auth.admins`). Subjects are logins, teams, groups or immutable ids (`github:id/583231`);
  `"*"` is any person who may log in, as a viewer. Roles add up; with login configured, a person
  who matches nothing may do nothing, reads included. Tokens and the Unix socket work as before.
* Login and team names are pinned to the provider's immutable ids on first match
  (`<home>/auth/pins.json`, 0600): a renamed or reused name gets no role, and the audit log
  says so (`auth.pin_mismatch`).
* Who may approve an untrusted commit and override a run is per repo (`repos[].policy`):
  maintainers by default, lab admins as an option. A PR's author can't approve its own commit
  unless `self_approve: true` (admins and the Unix socket excepted). A `/jigworks approve`
  comment counts only when maintainers may approve, and never from the PR's author. Refusals
  are in the audit log; approvals and overrides record `by_id`, the approver's stable id.
* Every route's check goes through one place, `auth/policy.py`, and a test fails if a new route
  declares no action or lets a person reach another project's run, job, station or lease.
* Config checks name their place (`repos[2].roles.maintainer[1]`): malformed subjects, unknown
  providers, `"*"` outside viewer, roles without `auth:`, and two repos with the same project
  name when login is configured.

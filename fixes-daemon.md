### Security

- A `/jigworks approve <sha>` comment on one repo's pull request no longer approves another
  repo's run of the same commit: approvals now filter by repo. `jigworks approve` (and
  `POST /approvals`) refuses a commit waiting in more than one repo unless `--repo` names one.
- An agent's name belongs to the token that first registered it: registering the same name with
  another token is refused (409), across restarts (`<home>/agents/<name>.owner.json`). An agent
  whose token is restricted (decision 0014) takes only jobs, and secrets, of the projects the
  token may act for, or the projects its labs allow (decision 0015).
- The daemon resolves a run's commit to one full SHA before deciding its trust, and checks
  out, records and requests that SHA (a symbolic or short commit can't move in between).
- `jigworks repro` over TCP is audited as the caller, never as the client's `requested_by`, and
  refuses a run whose repo isn't configured. Over the Unix socket a local directory's run can
  still be reproduced, without secrets: a run of a repo that isn't configured never gets any.
- A PR comment's approval is recorded by the comment author's immutable forge id.
- A refused override (a code or test failure, no reason) is in the audit log with
  `outcome: refused` and the reasons.
- The config refuses two repos with the same project name whether or not `auth:` is set, and two
  `labs:` entries with the same id.

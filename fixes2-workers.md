### Security (M4 second re-review, stream WORKERS)

- An agent or worker name the coordinator already knows (its stations' inventory files, its
  host profile, a registration, including one over the Unix socket) but that no token owns is
  now refused to every token's registration and tunnel, instead of going to the first token
  that asks. New `jigworks agent adopt NAME --token TOKEN` binds such a name to a token (its id
  or name, as `jigworks token list` shows), and `jigworks agent disown NAME` unbinds one. Both
  run on the coordinator only (the Unix socket, or the home itself when no daemon runs) and are
  audited (`agent.adopted`, `agent.disowned`, required). A brand-new name is still owned by the
  first token that registers it, now from before anything about it is written. (R-S1)
- A worker whose token has `labs` takes tests only on stations of those labs; a worker with any
  restricted token (`labs` or `projects`) no longer takes a run from a local directory. Builds
  and simulations still go by the projects its labs allow (decision 0015, section 1). (R-S2)
- A worker (or agent that runs jobs) removes, when it starts, the attempt directories a killed
  run of it left without a record (their output was never redacted) and its dead processes'
  `jw-secrets-*` directories. (R-S3)
- A secret's `refs` must be full refs (`refs/heads/...` or `refs/tags/...`, globs after the
  prefix): a short one (`main`) is a config error and `jigworks secret set` refuses it, since it
  matched a tag named `main` as well as the branch. A run's short ref is now one full ref (a
  branch; a tag for `tag` runs), never both. (R-S4)

**Upgrading:** agents and workers registered before this release have no owner record, so after
upgrading the coordinator refuses their registration until you bind each one, on the coordinator:
`jigworks agent adopt <name> --token <its token>` for every existing agent and worker
(`jigworks status` lists them). Secrets bound to short refs (`refs: [main]`) must be rewritten
as full refs (`refs/heads/main`) before the daemon starts.

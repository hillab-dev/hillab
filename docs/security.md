# Security and trust

**Jigworks runs code on your machine and your boards.** Most of what it runs is your own:
firmware and tests from your repo's branches. Since 0.3 it can also run pull requests, and a
pull request from someone else's fork is code you haven't read. This page is what Jigworks
does about that, and what it doesn't.

## Who is trusted (decision D17)

| Code | Trust | Builds, host and emulated tests | Hardware |
| --- | --- | --- | --- |
| A push to a branch or tag of a polled repo | trusted | yes | yes |
| A PR from a branch of the repo itself | trusted | yes | yes |
| A PR from a fork, by someone with write access | trusted | yes | yes |
| A PR from a fork, by anyone else | untrusted | `trust.untrusted: build` only | after approval |
| Any PR when no `forge` is configured (authors can't be checked) | untrusted | as above | after approval |
| A commit on no branch or tag, whoever asks for it (API, `enqueue`) | untrusted | as above | after approval |

* PRs only run with `repos[].pull_requests: true` **and** an `events.pr` in the plan on the
  default branch: a fork can't opt a repo in by editing its own copy of the plan.
* **Approval is per commit.** A maintainer (someone with write access) reviews the commit, then
  comments `/jigworks approve <sha>` on the PR (the command must name the commit, so a push that
  lands while they type isn't approved by accident) or runs `jigworks approve <sha>` (the `lab`
  scope over TCP). The commit reruns as `approved`; a new push needs a new approval.
  Approvals are kept in `<home>/approvals.json`.
* An untrusted run's held jobs are `skipped` with reason `pending_approval`; the run is
  `awaiting_approval`, which the forge shows as pending, and the PR comment says how to approve.
* Twister hardware variants flash with Twister's own tooling, past the guardrails below, so they
  run only for trusted code, never for approved fork commits.

## What untrusted code can still do

**`trust.untrusted: wait` (the default) runs nothing from a fork PR until it's approved.**

**Untrusted and approved runs' tests run only in a sandbox** ([decision 0015](decisions/0015-workers-and-sandbox.md)):
on a worker started with `--sandbox podman` (or rootless `docker`), each attempt in a container
of its own with no network, no capabilities, a read-only root, no secrets and no home, and
limits on CPU, memory and processes (`sandbox:` in the worker's `config.yaml`). Its one way out
is a socket to the coordinator's station proxy for its own attempt: it reaches the boards it
leased and nothing else, and never holds a token. The container is removed when the attempt
ends, with anything it started. A record it writes is data: it can fail its own test, but it
can't put a shared board in quarantine unless the coordinator saw that board's error. With no
sandboxed worker connected, those tests wait, then are `broken` (`no_worker`); they never run on
the coordinator. Boards an untrusted test uses must be behind an agent.

**Their builds run in a sandbox too**, on a sandboxed worker that offers the build's system
(`--builds zephyr`, `esp-idf`, `command`, ...): in the build's runtime image, or the worker's
image for its system (`sandbox.images`) or `sandbox.default_image`, with the same limits. The source and the west workspace are mounted
read-only and the build directory is the only writable mount. An untrusted run never builds on
the coordinator.

* **Environments.** An untrusted run uses the environments (west workspaces, ESP-IDF, SDKs) a
  trusted run prepared on that worker, read-only. One that isn't there is prepared in a
  sandbox of its own: no network but the worker's egress proxy, which goes only to public
  addresses on port 443 (never loopback, the LAN, Tailscale or the coordinator) and logs every
  connection in the environment's build log. It is kept in the worker's `envs-untrusted/`,
  which trusted runs never use. The untrusted west manifest, `pip` packages and SDK scripts
  run there, and nowhere else.
* **Yocto.** An untrusted Yocto build fetches its layers and sources through the egress proxy,
  then builds with no network, in a work dir and caches of its own; the trusted downloads and
  sstate are mounted read-only as mirrors. It needs a Podman worker (the build runs as the
  worker's own user). Its old work dirs go after 3 days.
* **The source.** The coordinator packs the commit's files for the worker without following
  symlinks: a link inside the tree goes as a link, one leading out of it (to a coordinator
  file, say) is left out. The commit's own `.west/` never chooses the workspace: it is the
  worker's own.

Approved code runs on your boards with the same rights as trusted code. Approve only what you've
read: firmware is untrusted too, and a board on USB could act as a keyboard or a network device
toward its bench host. Udev rules that ignore unexpected device classes contain that.

## Environments

* **Every run** loses the daemon's own secrets: the variables `config.yaml` reads with
  `env:NAME` (forge tokens, chat webhook URLs, webhook secrets), `JIGWORKS_INDEX_URL` (it
  can hold a database password) and `JIGWORKS_AGENT_TOKEN` (an agent's or worker's own token).
  Builds and tests never need them.
* **Untrusted and approved runs** get an allowlist only: `PATH`, `HOME`, locale, `ZEPHYR_*`,
  `IDF_*`, toolchain paths, `JIGWORKS_*` and whatever `trust.env_allow` adds; then anything named
  like a secret (`*TOKEN*`, `*SECRET*`, `*PASSW*`, `*_KEY`, `*AUTH*`, ...) is dropped even if a
  pattern allowed it. `SSH_AUTH_SOCK` is not passed, so fork code can't use your SSH agent.

## Boards: flash guardrails

Before any flash (a test's, a canary's, one from `jigworks lab lease`), Jigworks refuses images
that would lock or permanently change the part:

* Intel HEX data in nRF52 `UICR.APPROTECT`, nRF53/nRF91 `APPROTECT`, `SECUREAPPROTECT` and
  `ERASEPROTECT` (except the erased value and the values that keep debug open), and in STM32
  option bytes (RDP level 2 is permanent).
* Build configuration that locks debug access or burns eFuses at first boot:
  `CONFIG_NRF_APPROTECT_LOCK`, `CONFIG_NRF_SECURE_APPROTECT_LOCK`, ESP32 secure boot and flash
  encryption.

The refusal is a `guardrail_refused` diagnosis of kind `code`: the image asked for it. A device
that is meant to test production lock-down sets `allow_protection_writes: true` in the
inventory; only do that for boards you're willing to lose. Firmware that writes these registers
itself at runtime (not through its image or Kconfig) isn't caught: review it.

After every job and lease, stations with a canary are reflashed with it
(`health.reflash_after_job`), so no test's firmware is left running on the board.

## The daemon and its API

* The API is a Unix socket readable only by its owner (mode 0600). The TCP listener
  (`api.listen`) is off by default; when on, a request needs a token (`jigworks token`),
  stored hashed in `tokens.json` (mode 0600) with scopes `read`, `submit`, `lab`, `agent`,
  `admin`, or a person's login session. What answers without one is listed in
  [Deploying](deploying.md#exposing-the-whole-api). It speaks plain HTTP: put TLS in front with a reverse proxy (e.g. Caddy) if it leaves the host.
* Over TCP a run can only be of a repo in `config.yaml`, never a URL or local path the caller
  names: either would be code the daemon runs. Callers never choose a run's trust.
* `lab` scope: requalify, drain, leases, overrides, approvals, repro.
* Webhooks need the repo's `webhook_secret` (HMAC for GitHub and Forgejo/Gitea, the token header
  for GitLab). A verified push only makes the daemon poll the repo, so a webhook can't start
  anything polling wouldn't.
* An override (`jigworks override`) is refused unless every failed or broken job has only
  station diagnoses; the run records who and why.
* `/healthz` and `/readyz` need no token, like `/hooks`; they answer with a status and codes
  (`starting`, `stopping`, `index`, `audit`), never a message.
* A backup (`jigworks backup`) holds tokens' hashes, agents' keys and secrets' values (unless
  `--no-secrets`): encrypt it before it leaves the machine (`age`, `gpg`). It never holds the
  index. A restore refuses links, absolute names, `..` and devices in the archive and checks
  every file's hash before anything moves into place ([Deploying](deploying.md#restore)).

## People, secrets and the audit log (decision 0016)

* People log in through GitHub or an OIDC provider, only if `auth:` is configured, and only
  those on the provider's allow-list. A person who logs in has no rights until a role in
  `config.yaml` gives them some, reads included. Approve, override, secrets, sessions, tokens and
  the audit log need a login in the last hour (`auth.fresh`). See
  [Logging in and roles](identity.md).
* Sessions are stored hashed and revoked on the next request. Starting a CLI login needs no
  authentication (RFC 8628): pending logins are capped at 10,000, and past that the oldest is
  dropped: a flood can cut short a login in progress, never block a new one. Existing sessions
  and tokens keep working.
* A person or token that may lease in a lab can heartbeat or end another holder's lease there.
* Secrets go only to trusted runs of a configured repo, never to untrusted or approved runs or a
  sandbox, checked by the coordinator twice and by the worker. Redaction catches accidents, not
  a test that sets out to leak: what limits that is which jobs get which secrets, and review.
  See [Secrets for trusted runs](secrets.md).
* The audit log records approvals, overrides, drains, tokens, secrets and logins; the ones that
  matter fail closed. Its hash chain finds an edited or cut log, but the daemon's own Unix user
  can rewrite all of it: copy `audit/` off the machine if that matters to you. An approval or
  override is recorded with the run's labs, so an admin of any of them can read it. The config
  digest at each start shows no secret: literal secrets in it are HMACed with a key only the
  daemon reads (`audit/digest.key`, 0600), so a changed secret is a `config.changed` but the
  digest can't be used to test guesses. Failed logins and other audit events without a person
  are rate-limited in the log per client address (or run, lease, station). Behind a reverse proxy on another
  host, that address is the proxy's, and one client can use up the others' budget, unless the
  daemon trusts the proxy's `X-Forwarded-For`: set `FORWARDED_ALLOW_IPS` to the proxy's address
  in the daemon's environment (uvicorn's setting; the default trusts only 127.0.0.1 and ::1).

## Remote agents

* An `agent` token can register stations and nothing else. The coordinator keeps each agent's key
  in `<home>/agents/*.yaml` (mode 0600).
* An agent's (or worker's) name belongs to the token that first registered it
  (`<home>/agents/<name>.owner.json`); no other token can take it over. A name the coordinator
  already knows with no owner (from before owners were kept, or registered over the Unix
  socket) is refused to every token until an operator runs `jigworks agent adopt NAME --token
  TOKEN` on the coordinator; `jigworks agent disown NAME` unbinds one. Both are audited.
* A worker with a restricted token takes only what that token may act for: with `projects`,
  those projects' runs; with `labs`, tests on those labs' stations and builds and simulations of
  the projects those labs allow. It never takes a run from a local directory.
* A worker that was killed removes, when it starts again, its attempt directories with no
  record (never redacted) and its dead processes' secrets' directories.
* The agent's API can power, flash and read every board it serves. Every request needs the
  agent's key or a lease token, but the API is plain HTTP: keep agents and the coordinator on a
  private network or put TLS in front.
* The agent checks the flash guardrails itself; it doesn't trust the coordinator to have checked.

## Forge tokens and chat webhooks

Forge tokens (`repos[].forge.token`) need only what Jigworks uses:

* **GitHub** fine-grained token on the one repo: **Commit statuses: write**, **Pull requests:
  write**, and **Metadata: read** (to check a PR author's or approver's write access).
* **GitLab**: a project access token with `api` scope and the Developer role.
* **Forgejo/Gitea**: `write:repository` and `write:issue`.

PR comments are posted as the token's owner, so that account appears on every PR. A bot account
(or a GitHub App, later) keeps your own name off them. Chat webhook URLs are secrets too:
anyone with one can post.

Keep the lab on its own VLAN, with outbound access only to the coordinator and your git remote.

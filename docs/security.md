---
description: How HIL Lab decides which code to trust, how it contains pull requests from forks, and where that protection stops.
---

# Security and trust

HIL Lab runs code on your machines and your boards. Most of that code is your own: firmware and
tests from your repo's branches. It can also run pull requests, and a pull request from someone
else's fork is code you haven't read. This page explains how HIL Lab decides what to trust, what
it does to contain code it doesn't trust, and where its protection stops.

## Who is trusted

| Code | Trust | Builds, host and emulated tests | Hardware |
| --- | --- | --- | --- |
| A push to a branch or tag of a polled repo | trusted | yes | yes |
| A PR from a branch of the repo itself | trusted | yes | yes |
| A PR from a fork, by someone with write access | trusted | yes | yes |
| A PR from a fork, by anyone else | untrusted | `trust.untrusted: build` only | after approval |
| Any PR when no `forge` is configured (authors can't be checked) | untrusted | as above | after approval |
| A commit on no branch or tag, whoever asks for it (API, `enqueue`) | untrusted | as above | after approval |

Pull requests run only when the repo has `repos[].pull_requests: true` and the plan on the
default branch has an `events.pr`. A fork can't opt a repo in by editing its own copy of the
plan.

Callers never choose a run's trust. The coordinator decides it.

<figure class="diagram">
--8<-- "docs/diagrams/trust.html"
<figcaption>With no <code>forge</code> configured, HIL Lab can't check who wrote a pull request, so every one is untrusted.</figcaption>
</figure>

## Approving fork code

With `trust.untrusted: wait`, the default, HIL Lab runs nothing from a fork's pull request until
a maintainer approves it. The untrusted run's held jobs are `skipped` with reason
`pending_approval`, and the run is `awaiting_approval`. The forge shows it as pending, and the PR
comment explains how to approve.

Approval is per commit. A maintainer (someone with write access) reviews the commit, then
either:

- comments `/hillab approve <sha>` on the PR, or
- runs `hil approve <sha>` (`hil` is an alias for `hillab`; over TCP this needs the `lab` scope).

The command must name the commit, so a push that lands while the maintainer is typing isn't
approved by accident. The commit then reruns as `approved`, and a new push needs a new approval.
Approvals are kept in `<home>/approvals.json`.

If the PR is closed or merged first, its waiting runs are cancelled at the next poll and the PR
comment says so. Reopening it doesn't start a run: push a commit to it for that, and the new run
waits for approval as usual. HIL Lab can only tell that a PR was closed when the repo has a
[`forge`](config-format.md#repos) section; without one, cancel the run yourself.

Approved code runs on your boards with the same rights as trusted code, so approve only what
you've read. The firmware is untrusted too: a board on USB could act as a keyboard or a network
device toward its bench host. Udev rules that ignore unexpected device classes contain that.

Twister hardware variants flash with Twister's own tooling, which bypasses the
[flash guardrails](#flash-guardrails). They run only for trusted code, never for approved fork
commits.

## How untrusted code is contained

### Tests run in a sandbox

Tests from untrusted and approved runs run only in a sandbox, on a worker started with
`--sandbox podman` (or rootless `docker`). Each attempt gets a container of its own with:

- no network, no capabilities, a read-only root, no secrets and no home directory;
- limits on CPU, memory and processes.

[The sandbox](remote-agent.md#the-sandbox) covers setting up a sandboxed worker and its
`sandbox:` settings.

The container's one way out is a socket to the coordinator's station proxy for its own attempt.
Through it, the test reaches the boards it leased and nothing else, and it never holds a token.
The container is removed when the attempt ends, along with anything it started.

A record the test writes is treated as data. It can fail its own test, but it can't put a shared
board in quarantine unless the coordinator saw that board's error itself. The one exception is a
trusted run, on a worker with `sandbox.trusted: true`: its test is believed when it says that the
board didn't boot or went silent.

If no sandboxed worker is connected, these tests wait, then become `broken` (`no_worker`). They
never run on the coordinator. Boards an untrusted test uses must be behind an agent.

### Builds run in a sandbox

Untrusted builds also run in a sandbox, on a sandboxed worker that offers the build's system.
The same limits apply. The source and the west workspace are mounted read-only, and the build
directory is the only writable mount. An untrusted run never builds on the coordinator.

### Toolchains and environments

An untrusted run uses the environments (west workspaces, ESP-IDF, SDKs) that a trusted run
already prepared on that worker, read-only.

If the environment it needs isn't there, HIL Lab prepares it in a sandbox of its own. That
sandbox has no network except through the worker's egress proxy. The proxy only connects to
public addresses on port 443, never to loopback, the LAN, Tailscale or the coordinator, and it
logs every connection in the environment's build log. The result is kept in the worker's
`envs-untrusted/`, which trusted runs never use. The untrusted west manifest, `pip` packages and
SDK scripts run there and nowhere else.

### Yocto builds

An untrusted Yocto build fetches its layers and sources through the egress proxy, then builds
with no network, in a work dir and caches of its own. The trusted downloads and sstate are
mounted read-only as mirrors. This needs a Podman worker, because the build runs as the worker's
own user. Old untrusted work dirs are deleted after 3 days.

### The source tree

The coordinator packs the commit's files for the worker without following symlinks. A link
inside the tree is sent as a link. A link that leads out of the tree, to a coordinator file for
example, is left out. The commit's own `.west/` never chooses the workspace; the worker's own
workspace is used.

## Environment variables

Every run loses the daemon's own secrets. These are the variables `config.yaml` reads with
`env:NAME` (forge tokens, chat webhook URLs, webhook secrets, login providers' client secrets,
and the values of `secrets:`, which a job gets only through its binding), `HILLAB_INDEX_URL`
(which can hold a database password) and `HILLAB_AGENT_TOKEN` (an agent's or worker's own
token). Builds and tests never need them.

Untrusted and approved runs get an allowlist only: `PATH`, `HOME`, locale, `ZEPHYR_*`, `IDF_*`,
toolchain paths, `HILLAB_*` and whatever `trust.env_allow` adds. After that, anything named like
a secret (`*TOKEN*`, `*SECRET*`, `*PASSW*`, `*_KEY`, `*AUTH*`, ...) is dropped, even if a
pattern allowed it. `SSH_AUTH_SOCK` is not passed, so fork code can't use your SSH agent.

## Flash guardrails

Before any flash, HIL Lab refuses images that would lock the part or change it permanently.
This covers a test's flash, a canary's, one from `hil lab lease`, and an AI assistant's. It refuses:

- Intel HEX data in nRF52 `UICR.APPROTECT`, in nRF53/nRF91 `APPROTECT`, `SECUREAPPROTECT` and
  `ERASEPROTECT` (except the erased value and the values that keep debug open), and in STM32
  option bytes (RDP level 2 is permanent).
- Build configuration that locks debug access or burns eFuses at first boot:
  `CONFIG_NRF_APPROTECT_LOCK`, `CONFIG_NRF_SECURE_APPROTECT_LOCK`, ESP32 secure boot and flash
  encryption.

A refusal is a `guardrail_refused` diagnosis of kind `code`, because the image asked for it. If
a device is meant to test production lock-down, set `allow_protection_writes: true` for it in
the inventory. Only do that for boards you're willing to lose.

Firmware that writes these registers itself at runtime, rather than through its image or
Kconfig, isn't caught. Review it.

After every job and lease, stations with a canary are reflashed with it
(`health.reflash_after_job`), so no test's firmware is left running on the board.

## The coordinator's API

The API listens on a Unix socket readable only by its owner (mode 0600). The TCP listener
(`api.listen`) is off by default. When it's on, a request needs either a token or a person's
login session. Tokens are stored hashed in `tokens.json` (mode 0600), and each has scopes that
limit what it can do ([the API, tokens and TLS](operating.md#the-api-tokens-and-tls)). A token
can expire, and the list shows who made it. The routes that answer without a token are listed in
[exposing the whole API](deploying.md#exposing-the-whole-api).

The API speaks plain HTTP. If it's reachable from outside the host, put a TLS reverse proxy in
front of it ([HTTPS and webhooks](deploying.md#https-and-webhooks)).

Over TCP, a run can only be of a repo in `config.yaml`, never a URL or local path the caller
names, since either would be code the daemon runs.

Webhooks need the repo's `webhook_secret`: HMAC for GitHub and Forgejo/Gitea, the token header
for GitLab. A verified push only makes the daemon poll the repo, so a webhook can't start
anything that polling wouldn't.

An override (`hil override`) is refused unless every failed or broken job has only station
diagnoses. The run records who overrode it and why.

`/healthz` and `/readyz` need no token, like `/hooks`. They answer with a status and codes
(`starting`, `stopping`, `index`, `audit`), never a message.

### Backups

A backup (`hil backup`) holds the tokens' hashes, the agents' keys and the secrets' values,
unless you pass `--no-secrets`. Encrypt it before it leaves the machine, for example with `age`
or `gpg`. A backup never holds the index.

A restore refuses links, absolute names, `..` and devices in the archive, and checks every
file's hash before anything moves into place. See [storage and backups](storage.md).

## People, sessions and the audit log

People log in through GitHub, Google, Microsoft Entra ID or another OpenID Connect provider, but
only if `auth:` is configured and only if they're on the provider's allow-list or accepted an
[invitation](identity.md#invitations). A person who logs in has no rights, not even to read, until
someone gives them a role or they accept an invitation, which comes with one. Approving, overriding,
secrets, sessions, tokens, people's access and the audit log need a login from the last hour
(`auth.fresh`). See [Logging in and roles](identity.md).

Sessions are stored hashed and stop working on the next request after they're revoked.

Roles, suspensions and invitations are in `<home>/auth/access.json` (mode 0600). Whoever can write
that file can make themselves an admin, as with `config.yaml`. A changed role applies on the next
request, and suspending someone ends their sessions and refuses their logins. Nobody is given a role
unless the audit log records it. Taking a role away or suspending someone goes ahead even if it
can't be recorded. If the file can't be read, everyone who logs in is refused; tokens and the Unix
socket keep working.

The coordinator's database also keeps each person's login, name, email and groups, until 400 days
after their last login (`auth.people_keep_days`). Only admins can list them. See
[who has logged in](identity.md#who-has-logged-in).

Starting a CLI login needs no authentication (RFC 8628). Pending logins are capped at 10,000,
and past that the oldest is dropped. A flood of requests can cut short a login in progress, but
it can't block a new one. Existing sessions and tokens keep working.

An invitation link lets one person past the allow-list, so treat it like a password until it's used.
Its secret is 32 random bytes. It comes after the `#` in the link, which browsers don't send, so it
stays out of the logs of the coordinator and of any proxy. The page's own script posts it to the
coordinator, which keeps only a hash. The coordinator checks the invitation again at the moment it's
accepted, so two people with the same link can't both get in. It also checks that whoever made it
could still give that role. Making, cancelling and accepting an invitation are in the audit log.

A person or token that may lease stations in a lab can also heartbeat or end another holder's
lease there.

A project's maintainers can give and take away viewer and developer there, and no other role
([what a maintainer can manage](identity.md#what-a-maintainer-can-manage)).

A [personal token](identity.md#personal-tokens) has its owner's current roles at most and can't do
anything that needs a recent login, so someone who steals one can't use it to make more tokens or
give themselves a role. It always expires, and stops when its owner is suspended or hasn't logged in
for 30 days. Teams and groups are known only as of the owner's last login.

### Secrets

Secrets go only to trusted runs of a configured repo, never to untrusted or approved runs or to
a sandbox. The coordinator checks this twice and the worker checks it again. Redaction catches
accidents, not a test that sets out to leak a secret. What limits that is which jobs get which
secrets, and review. See [Secrets for trusted runs](secrets.md).

### The audit log

The [audit log](audit-log.md) records approvals, overrides, drains, tokens, secrets and logins.
The required events fail closed: if they can't be recorded, the action doesn't happen. An
approval or override is recorded with the run's labs, so an admin of any of those labs can read
it.

The log's hash chain detects an edited or truncated log. The daemon's own Unix user can still
rewrite all of it, so copy `audit/` off the machine if that matters to you.

The config digest recorded at each start shows no secret. Literal secrets in it are HMACed with
a key only the daemon can read (`audit/digest.key`, mode 0600). A changed secret shows up as a
`config.changed` event, but the digest can't be used to test guesses.

Failed logins and other audit events without a person are rate-limited in the log per client
address (or per run, lease or station). If the coordinator sits behind a reverse proxy on
another host, that address is the proxy's, and one client could use up everyone else's budget.
To prevent that, have the daemon trust the proxy's `X-Forwarded-For`: set `FORWARDED_ALLOW_IPS`
to the proxy's address in the daemon's environment. This is uvicorn's setting, and by default it
trusts only 127.0.0.1 and ::1.

## Remote agents and workers

An `agent` token can register stations and do nothing else. The coordinator keeps each agent's
key in `<home>/agents/*.yaml` (mode 0600).

An agent's or worker's name belongs to the token that first registered it, so another token,
even another agent's, can't take over its stations. A name with no owner is refused to every
token until an operator binds it on the coordinator, over the Unix socket only
([agent names and their tokens](remote-agent.md#agent-names-and-their-tokens)).

When an agent's token expires or is revoked, the coordinator closes the agent's tunnel within
about 5 seconds and refuses its registrations.

A worker with a restricted token takes only the work that token may act for. With `projects`,
that's those projects' runs. With `labs`, it's tests on those labs' stations, plus builds and
simulations of the projects those labs allow. A worker never takes a run from a local directory.

When a worker that was killed starts again, it removes its attempt directories that have no
record, since those were never redacted. It also removes the secret directories of its dead
processes.

The agent's API can power, flash and read every board the agent serves. Every request needs the
agent's key or a lease token, but the API is plain HTTP. Keep agents and the coordinator on a
private network, or put TLS in front.

The agent checks the flash guardrails itself. It doesn't rely on the coordinator having checked.

## Forge tokens and chat webhooks

Forge tokens (`repos[].forge.token`) need only the permissions HIL Lab uses:

| Forge | Token and permissions |
| --- | --- |
| GitHub | A fine-grained token on the one repo, with Commit statuses: write, Pull requests: write, and Metadata: read (to check a PR author's or approver's write access) |
| GitLab | A project access token with `api` scope and the Developer role |
| Forgejo/Gitea | `write:repository` and `write:issue` |

PR comments are posted as the token's owner, so that account appears on every PR. Use a bot
account to keep your own name off them. HIL Lab can't post as a GitHub App.

Chat webhook URLs are secrets too: anyone who has one can post.

## AI models and assistants

By default, HIL Lab calls no AI model and sends nothing to a model provider.

An [AI assistant](ai-tools.md) reads what you give it access to: what its token allows, or
your own access if it runs commands in your shell. It may send that to its provider: logs, test names, messages and measurements. Logs come from firmware,
so they can also carry text written to mislead an assistant. For code you don't trust, give the
assistant only the `read` scope, or don't connect one.

## Network

Keep the lab on its own VLAN, with outbound access only to the coordinator and your git remote.

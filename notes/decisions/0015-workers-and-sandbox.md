# 0015 · Workers and the sandbox

Status: accepted by the maintainer (Dec 12 2026); section 6 added Dec 13. Built and
bench-checked, M3 closed with 0.14.2 (Dec 13 2026). Settles D41 and D42 of the
[Phase 3 plan](../plans/phase3_plan.md) for milestone M3. Secrets (D44) stay for M4: here the rule is only that none reach a sandbox.

## Context

The coordinator runs project code today:

* **Test attempts** run in a child process of the daemon (`jigworks.sched.attempt`). For a
  station behind an agent, the child opens the agent's lease with the agent's key and calls its
  drivers through the tunnel. The child could use that key on any station the agent serves,
  and it runs as the daemon's user, next to its home, tokens and config.
* **Builds and simulations** run on the coordinator, in a runtime container when the plan names
  one and on the host when it doesn't. Only Yocto builds go elsewhere: to a build agent
  (`jigworks agent --builds yocto`, homelab). `ptest` and `oeqa` tests then run on that agent,
  because the image's work dir is there.
* **Untrusted runs** (fork PRs, D17) wait for a maintainer's approval (`trust.untrusted: wait`,
  the default) or run their builds and simulations first (`build`). After approval they run
  like trusted ones, with only the environment filtered (`util/env.py`).

M3 is done when the coordinator's processes during a soak are only its own, and an untrusted
attempt that tries to read a token or reach a station it didn't lease fails as a test failure,
with the attempt recorded.

## Decision

### 1. Workers

A **worker** is a `jigworks worker` process. It dials the coordinator as an agent does (M1's
tunnel), serves no stations, and runs jobs:

```sh
jigworks worker --coordinator https://ci.example --home ~/jw-worker \
    --runs builds,sims,tests --sandbox podman
```

* `--runs` names what it takes: `builds` (optionally by system: `builds:yocto`), `sims`
  (simulated and container tests: native_sim, BabbleSim, QEMU, `command`, `twister` without a
  board) and `tests` (test code for lab stations). Its `config.yaml` has the build limits,
  caches and runtimes, as a build agent's does today.
* Jobs are sent to it over its tunnel, as build jobs are sent to build agents today (the
  `AgentJobs` API). Nothing listens on the worker. The coordinator pushes the source tarball and
  the artifacts a job needs, by hash, and fetches the record, attachments and artifacts when the
  job ends.
* A build agent (`jigworks agent --builds yocto`) keeps working: it is a worker that offers
  `builds:yocto`. An agent that serves stations may also be a worker (`--runs` on `jigworks
  agent`), so a small lab can run everything on one bench host.
* A worker's token is an `agent` token. 0014's lists restrict it: with `projects`, it takes only
  those projects' jobs; with `labs`, it takes only tests on those labs' stations, plus builds
  and simulations of projects those labs allow. A lab owner's worker then never runs another
  project's code.

### 2. Where each job runs

* The daemon picks a connected worker that offers the job's kind (and build system), has its
  runtime's engine, and may take the job (its token, and the sandbox if the run is untrusted).
  It prefers, in order: a worker that holds the build's work dir (Yocto, as today); for a lab
  test, a worker in the station's lab (the console's round trip is shortest there); then the
  least busy one.
* A test that runs where its build did (`ptest`, `oeqa` on QEMU) still goes to the build's
  worker.
* **`execution.local`** in the coordinator's config (default `true`, so one-machine setups work
  as now): when no worker may take a job, the daemon runs it itself as today. With `false`, the
  job waits like a job that waits for a station, and the queue says `waiting for a worker`.
  If no connected worker could ever take it, the job is `unschedulable` after
  `execution.wait` (default 10 minutes). The reference coordinator sets `false`: that is
  criterion 3.
* **Untrusted jobs never run locally**, whatever `execution.local` says. They need a worker with
  a sandbox (section 4).
* `jigworks run` without a daemon runs locally as now: it is the developer's own code.
* Records say where a job ran: `environment.worker` (today's `environment.agent` for build
  agents, kept as an alias for one release) and `environment.sandbox` (the engine and the image
  digest, or `none`).

### 3. Test code reaches stations through the coordinator

The coordinator keeps every agent lease. A worker gets none of them, and no agent's key.

* When a lab test starts, the daemon leases its stations from their agents (as the attempt
  child does today) and mints an **attempt token**. The token is random, stored hashed, and
  bound to the attempt, its stations and roles, and an expiry (the job's timeout plus the
  teardown grace).
* New routes, `/attempts/{id}/stations/{role}/...`, mirror the agent's D18 routes: power,
  flash (the image uploaded by hash, with a size cap per attempt), gpio and meter primitives
  (`wait_edge` and `sample` stay on the agent), and the console WebSocket. The token gives
  access to its attempt's stations only. The coordinator forwards each call through the agent's
  tunnel with the agent's key. A call for another station, another attempt, or after the
  attempt ended is refused: `403`, recorded in the attempt's proxy log, and surfaced to the test
  as a `DriverError` with code `not_leased`.
* The worker's attempt child gets a `StationHandle` built on these routes (the remote client
  with a different base URL and the token). Tests don't change. `expect` runs on the worker's
  copy of the console, behind the same jitter buffer.
* When the attempt ends, or times out, the coordinator revokes the token, then runs station
  teardown and ends the agent leases itself. Station teardown is Jigworks code, so the
  coordinator may run it. Test code that outlives its attempt can no longer reach a station.
* The daemon's own local attempts (with `execution.local`) use the same routes, over the Unix
  socket. Every lab test then takes the same path, and an attempt child holds no agent key.

### 4. The sandbox

An attempt of an untrusted run (a build, a simulation, or test code for a lab station) runs in a
**rootless container per attempt** on a worker started with `--sandbox podman` (or `docker`,
rootless). It is removed when the attempt ends.

* **Image.** The job's runtime image (the plan's `runtime:`), or the worker's
  `sandbox.default_image` for jobs without one. The worker resolves it to a digest and records
  it. The worker installs Jigworks into it, its own version from its own wheel, without network,
  through today's derived-image mechanism (cached per image and version). If the job has no
  runtime and the worker has no default image, the job is `broken`
  (`sandbox_needs_image`), with that explanation. Optional `sandbox.registries` limits where
  untrusted plans may pull from.
* **No network.** The container runs with `--network none`. Its only way out is a Unix socket
  mounted at `/run/jigworks/coordinator.sock`. The worker relays it to the coordinator, accepts
  only the attempt's own `/attempts/{id}/...` routes, and adds the attempt token itself. The
  sandbox never holds a token: the socket is its only credential, and it dies with the attempt.
  Simulated `ip` and `ethernet` media keep working: they live in the container's own network
  namespace (`NET_ADMIN` there, as today).
* **No secrets or home.** The environment is today's untrusted allow-list and nothing else.
  `HOME` is a tmpfs. The worker's home, config, token and caches are not mounted. The mounts
  are the job's source, its artifacts (read-only), and the attempt directory (its only
  writable mount besides tmpfs).
* **Limits.** `--cap-drop ALL` (plus `NET_ADMIN` for an ip medium), `no-new-privileges`, a
  read-only root filesystem, `--pids-limit`, CPU and memory from the worker's config, a size
  cap on the attempt directory and tmpfs, and the job's timeout as wall time. On timeout the
  worker kills the container. Its sweep (today's labelled-container sweep, run at start and
  after each job) removes anything left.
* **Caches.** Untrusted builds read the shared caches (ccache, Yocto sstate and downloads,
  environment instances) read-only, through a throwaway writable layer. They never write a
  cache a trusted build reads. An environment an untrusted run needs that doesn't exist yet
  (a new west or pip lock) is prepared in a separate sandbox that may reach the internet but
  not the coordinator. That instance is kept apart (keyed by lock and trust), and only untrusted
  runs use it.
* **Records from a sandbox are data.** The coordinator validates them and sets their identity
  fields itself (run, job, attempt, stations). A station diagnosis in an untrusted record counts
  toward the station's health only if the proxy saw the matching driver error. Otherwise it is
  kept as a test diagnosis. Untrusted code can fail its own test but can't quarantine a shared
  station.
  *Amended Dec 27 2026 (issue 243, the maintainer's decision):* a trusted run's record from a
  sandbox is also believed when it says that the board didn't boot or went silent
  (`SEEN_BY_THE_TEST`). Only the test can notice that, so the proxy never sees it, and without it
  such a job got no retry and no canaries. The sandbox's own faults (`executor_lost`) still never
  count against a board.
* **Trusted runs** run on workers without a sandbox by default (the runtime container as
  today). `sandbox.trusted: true` in a worker's config sandboxes everything it runs.
* Approval stays as D17 has it. The sandbox limits what approved code can do; it doesn't
  replace the approval. `trust.untrusted: build` (builds and simulations before approval)
  requires a sandboxed worker from now on.

### 5. What this doesn't cover

* **A container is not a VM.** A kernel escape from a rootless container lands as the worker's
  unprivileged user, on a machine that holds no coordinator secrets. A VM per attempt stays an
  option per worker (the plan's risk table).
* **Firmware is untrusted too.** An approved PR's image runs on the board, and a board on USB
  could act as a keyboard or a network device toward its bench host. That is true today, and
  it is the bench host's to contain (udev rules that ignore unexpected device classes). The
  docs say so. M3 adds no code for it.
* **Secrets** (M4): a worker gets a run's secrets for one attempt; the sandbox never gets any.

### 6. Sandbox backends (addendum, Dec 13 2026: the maintainer agreed to the direction)

Section 4 describes one way to sandbox: a rootless OCI container through the Podman or Docker
CLI. Others will be wanted: gVisor or Kata for a stronger boundary, bubblewrap or nsjail where
there's no container engine, a microVM (Firecracker) or a VM per job on macOS (Tart). So the
sandbox is a contract, an interface and a test suite, and section 4's container is the first
backend.

* **The contract.** Whatever the backend, a sandboxed job:
  * reaches nothing but what its **network policy** allows: `none` (the relay socket only:
    builds, simulations, test code) or `egress` (the internet, never the coordinator, the
    worker's API or the LAN: preparing an environment, section 4's caches);
  * holds no secret, no token and no home: the environment is the untrusted allow-list, `HOME`
    and `/tmp` are its own and empty;
  * sees the source, artifacts and workspace read-only, and writes one directory (the build or
    attempt directory);
  * has CPU, memory, process and size limits, and the job's timeout as wall time;
  * leaves nothing behind: stopped by name, and swept by label at start and after each job;
  * says what it used, for the record (`environment.sandbox`: backend, runtime, image digest).
* **Egress is a proxy, not a network.** A sandbox with the `egress` policy still has no
  network of its own. Its only way out is a Unix socket to an HTTPS proxy the worker runs for
  that one command (`remote/egress.py`), reached through `HTTPS_PROXY` and a forwarder inside.
  The proxy takes `CONNECT` to port 443 only, resolves the host itself, refuses any name that
  resolves to an address that isn't public (loopback, the LAN, link-local, CGNAT and so
  Tailscale) or is the coordinator's, connects to the address it checked, and logs every
  request into the environment's build log. No firewall rules, no root, and every backend gets
  the same policy.
* **Untrusted environments.** On a sandboxed worker an untrusted run that needs an environment
  nobody prepared (a new west manifest or Zephyr version, an ESP-IDF release) prepares it:
  each command (`west init`, `west update`, the venv's `pip`, `west sdk install`, ESP-IDF's
  `install.sh`) runs in an `egress` sandbox of the system's image, writing only the worker's
  `envs-untrusted/` and `toolchains-untrusted/`. It reads the trusted environments and git
  store and never writes them (no `_stash` into the store). Trusted runs never list the
  untrusted directories; untrusted runs use both. A preparation that fails, a refusal by the
  proxy included, is the run's own failure (`environment_failed`), not a station's.
* **Untrusted Yocto builds** (homelab) take two steps on a worker of their own. First kas
  checks the layers out and `bitbake --runall=fetch` downloads every source, in an `egress`
  sandbox; then the build runs with no network. Both run as the worker's own user (Podman's
  `--userns keep-id`: bitbake refuses root, and the kas image's entrypoint switches users only
  when asked to), so only Podman can run them. They use their own work dir
  (`<work>/untrusted/yocto/<key>`, removed after 3 days unused) and their own downloads and
  sstate (`cache/yocto-untrusted/`); the trusted ones are mounted read-only and read as
  mirrors (`SOURCE_MIRROR_URL`, `SSTATE_MIRRORS`), never written. The sandboxed worker runs as
  a separate user, not in the `docker` group (on homelab, the agent's user is: an escape as it
  would be root), and sees the trusted caches through a read-only bind mount
  (`sandbox.yocto_mirrors`), nothing else of the agent's.
* **The interface** (`remote/sandbox.py`). The worker and the build runner talk only to it,
  never to an engine:
  * `check()`: at the worker's start, that the backend works and is unprivileged;
  * `prepare(image, purpose)`: the job's root filesystem, ready (pulled, Jigworks added, cached);
    `SandboxError` with a code (`sandbox_needs_image`, `sandbox_image_refused`,
    `sandbox_setup_failed`) when it can't be;
  * `adopt(image)`: an image the build runner already pulled (it pulls a build's as for a
    trusted container build);
  * `command(prepared, name, argv, rw, ro, socket_dir, env, labels, network, workdir)`: a host
    command that runs `argv` in the sandbox and exits with it;
  * `register(name, ledger)`: the sandbox on its attempt's ledger before it starts, so the
    ledger's sweep removes it whatever ends the attempt;
  * `describe(prepared)`: what the record says ran it.

  A job's image is chosen before the backend: the plan's runtime image, else the worker's
  `sandbox.images` entry for the build's system (`zephyr`, `esp-idf`, ...), else
  `sandbox.default_image`; `sandbox.registries` applies to all of them. A backend without
  images (bubblewrap) refuses a job that names one.
* **The `oci` backend** is section 4's container, unchanged, with one option: `sandbox.runtime`,
  the OCI runtime the engine uses (`crun` or `runc` by default; `runsc` for gVisor, `kata` for a
  VM per container). It keeps the image's entrypoint, as trusted container builds do (the
  ESP-IDF image puts `idf.py` on the path there); images come only from allowed registries.
* **The conformance suite.** The escape probes (secrets, tokens, homes, network, the
  coordinator's and the worker's ports, writable source and root, a process outliving its job, a
  station not leased) are one parametrized test that every backend runs on Linux (CI or a
  bench). A backend is offered when it passes there. `jigworks worker --sandbox NAME` picks it;
  `podman` and `docker` stay as names for `oci` on that engine.

## Consequences

* **Tests.** The fake lab gets a worker fixture, and the suite runs lab tests through workers
  and the proxy. A fixture plan, as an untrusted run, tries to:
  * read the coordinator's and the worker's tokens, home and environment;
  * open TCP to the coordinator, an agent and the internet;
  * call a station it didn't lease, and another attempt's station;
  * flash past its size cap;
  * leave a process running after its attempt;
  * fake a station diagnosis.

  Each attempt must fail as a test failure, with the attempt recorded and the station's health
  unchanged. Criterion 3 gets a test that the daemon has no children during a run with
  `execution.local: false`. M6 repeats the escape list live with a fork PR (criterion 4).
* **Timing.** Phase 2a's console timing tests and a soak run again with test code on a worker,
  since the console now takes one more hop (agent → coordinator → worker). A worker in the
  station's lab, or on the coordinator's machine, keeps that hop short.
* **The bench.** The Lenovo runs a worker as a separate user (`jigworks-worker`) with rootless
  Podman, and the daemon sets `execution.local: false`. homelab's build agent becomes a worker
  (`--runs builds:yocto,sims`). These need your OK and your sudo: a new user, Podman from
  Ubuntu's archive, and subuid/subgid ranges.
* **Steps.**
  1. The station proxy and attempt tokens; the daemon's own attempts use them.
  2. `jigworks worker`, routing jobs to workers, `execution.local`.
  3. The sandbox: the relay socket, the derived image, limits, the cache rules, and records as
     data.
  4. The escape tests, then the bench: the Lenovo's and homelab's workers, timing tests, a
     soak.
* `environment.agent` on build records becomes `environment.worker`; both are written for one
  release.

# Remote stations: `jigworks agent`

The daemon (the **coordinator**) doesn't have to sit next to the boards. Run `jigworks agent` on
each bench host; it registers its stations with the coordinator, which schedules them like its
own. Builds and test code run on the coordinator, or on a [worker](#workers-decision-0015);
every driver call (power, flash, reset) goes to
the agent over HTTP and the console streams back over a WebSocket. A test can't tell a remote
station from a local one: same handle, same errors, same records (decision D20).

The agent dials out (decision D39): it opens one WebSocket to the coordinator and keeps it open,
and everything the coordinator sends the agent travels through it. The bench host listens only
on its own localhost, so it needs no inbound port, port forwarding or VPN, and can sit behind NAT
on another network.

```
 coordinator (daemon, builds, test code)          bench host (jigworks agent)
 ───────────────────────────────────────          ────────────────────────────
 /agents/<name>/tunnel  <═══ one WebSocket, opened by the agent ═══ (reconnects on its own)
   carrying:
 lease, power, flash, reset ── HTTP ────────────> the agent's own drivers, guardrails, locks
 console.expect() <──────── WebSocket ─────────── console bytes
 artifacts ── PUT /artifacts/<sha256> ─────────> cache (sent once per image)
 POST /agents/register  <──── every 5 s ───────── agent: name, key, stations
```

## Set it up

The agent opens its stations' drivers itself, so a driver package (an outside one, like
`examples/driver-shelly`) is installed on the agent's host, not the coordinator's. The agent
tells the coordinator which drivers it has; a station naming one it lacks isn't given jobs
([writing drivers](writing-drivers.md)). Coordinator and agents run the same Jigworks version:
the agent protocol changes between versions, and a coordinator refuses an agent that speaks
another.

On the coordinator, listen on the network and make a token with the `agent` scope:

```yaml
# <home>/config.yaml on the coordinator
api:
  listen: 0.0.0.0:8780
```

```sh
jigworks token create bench1 --scope agent      # the secret is printed once
```

On the bench host, with its inventory (the same format as a local one):

```sh
export JIGWORKS_AGENT_TOKEN=...                 # from the coordinator; never on the command line
jigworks agent -i lab/ --coordinator http://ci-host:8780
```

### Agent names and their tokens

An agent's name (`--name`, default the host name) belongs to the token that first registers it:
the coordinator keeps that in `<home>/agents/<name>.owner.json`, and refuses the name to any
other token. A name the coordinator already knows with no owner (an agent registered before
names had owners, or one registered over the coordinator's Unix socket) is refused to every
token until you bind it, on the coordinator:

```sh
jigworks token list                             # the token's name or id
jigworks agent adopt bench1 --token bench1      # only this token may register `bench1` now
jigworks agent disown bench1                    # unbind it (to move it to another token)
```

Both work over the Unix socket only (never over the network), or on the home itself when no
daemon runs, and both are audited (`agent.adopted`, `agent.disowned`). The token's `labs` and
`projects` come with it: a worker whose token has `labs` takes tests on those labs' stations
only, and a worker with a restricted token never takes a run from a local directory.

The agent serves its API on `127.0.0.1:8790` (`--listen` changes it) and reaches the
coordinator through its tunnel. Both ends ping it every 5 s; a tunnel that stalls is closed
within ~15 s and the agent reconnects (0.5 s, doubling to 10 s between tries), keeping the same
address on the coordinator. While it's down the coordinator treats the agent as unreachable,
as for any network outage below.

`--advertise http://bench1:8790` is the older way: the agent listens on the network
(`0.0.0.0:8790`) and the coordinator connects to it at that URL. It still works, and needs the
coordinator to reach every bench host.

`jigworks status` and `jigworks lab list` on the coordinator then show the agent and its stations.
`status` also shows the agent's host profile, sent with each registration and probed again every
10 minutes, so a tool installed or a user added to `dialout` shows up without a restart:

```
  agent   pi        ok   tunnel  seen 2s ago  4 stations
          linux/arm64; reaches gpio, i2c, probe, serial, usb; has nrfutil 9.0.0, JLinkExe, pyocd 0.46.1, esptool, uhubctl 2.6.0; no west, nrfjprog, openocd
```

The coordinator keeps the last profile in `<home>/agents/<agent>.profile.json`; `jigworks check`
uses it to say which stations a lab job can run on ([decision
0009](decisions/0009-tool-placement.md)).
`jigworks lab lease`, `lab requalify`, `run` and `repro` on the coordinator use remote stations too. To work on a remote station from your own machine, see
[working from your laptop](remote-access.md).

The agent keeps its key in `<home>/agent/key` (0600) across restarts; the coordinator keeps each
agent's stations and key in `<home>/agents/<agent>--<lab>.yaml` (0600). An agent can also be used
without registering: write such a file yourself with `key: env:NAME`.

Run the agent with the same `--home` as anything else on that host, so they share its station
locks (see [Sharing a bench host](#sharing-a-bench-host)).

## Workers (decision 0011)

An agent can also run whole build jobs, for builds too heavy for the coordinator (Yocto). Start
it with the systems it builds; it needs no inventory then:

```sh
jigworks agent --builds yocto --home ~/jw --coordinator http://ci-host:8780
```

* The coordinator sends every build of an offered system to a connected agent that offers it,
  preferring one that already holds that build's work dir (a Yocto rebuild there takes minutes,
  not hours), and builds locally when none is connected (with `execution.local: false`, it
  waits for one instead; [below](#workers-decision-0015)).
* It sends the plan's directory as a tarball (its git-tracked and untracked-but-not-ignored
  files; once per content, by hash). The agent unpacks it, builds in its own home (store, work
  dirs, Yocto caches) with its own `config.yaml` limits (`builds: {cpus, memory}`), and keeps
  the record, attachments and artifacts until the coordinator fetches them. A build's work dir
  is keyed by the plan's repo (or the coordinator's host and path), not where the source
  unpacked, so each commit reuses it.
* `ptest` and `oeqa` tests of an image built on an agent run on that agent, where the build's
  work dir is. Their records say `environment.agent`.
* Artifacts come back into the coordinator's store, verified by hash, so other tests, reports
  and `repro` use them as a local build's.
* Builds run one at a time on an agent; tests as they come. A job keeps running when the
  coordinator goes away, and the coordinator gives up on an agent that doesn't answer for 10
  minutes (`agent_error`, `broken`).

## Workers (decision 0015)

A worker runs test code and simulations for the coordinator, so the coordinator doesn't have
to ([decision 0015](decisions/0015-workers-and-sandbox.md)). It serves no stations and dials
out like an agent:

```sh
JIGWORKS_AGENT_TOKEN=... jigworks worker --coordinator http://ci-host:8780 --home ~/jw-worker
```

* `--runs tests` takes test code for lab stations; `--runs sims` takes simulated and container
  tests (native_sim, BabbleSim, QEMU, `command`). Both by default. `--builds` adds builds of a
  system (`zephyr`, `esp-idf`, `yocto`) or a plan's own build commands (`command`);
  repeatable. An agent that serves stations takes the same `--runs` and `--builds` options, so
  one bench host can run its own boards' tests.
* A worker resolves a build's environment itself, as the coordinator does for its own builds
  (decision 0010): its ambient or adopted workspaces, or one it builds in its own home
  (`environments.build: auto`), with its own toolchains and `builds:` limits. The lock goes back
  with the record, into the run's provenance and the coordinator's `env diff`; a repro sends
  the run's lock, and the worker rebuilds it if it hasn't got it. Tests of that build go to the
  same worker when it takes them, since the environment's files (BabbleSim's, say) are there.
* The coordinator sends the plan's source and the test's images by hash, and fetches the
  record and attachments when the attempt ends. Records say `environment.worker`.
* A lab test on a worker reaches its stations through the coordinator, at the worker's
  `--coordinator` URL, with a token for its attempt's stations only. Station teardown stays on
  the coordinator. A worker that is also the station's agent is chosen first: the console's
  path is shortest there.
* A worker that was killed leaves its attempts behind: when it starts again it removes those
  with no record (their output was never redacted) and its dead processes' secrets' directories
  (`jw-secrets-*`).
* Tools a test uses from the host (BabbleSim, QEMU) must be on the worker. A runtime image
  (decision 0008) brings its own.
* `execution.local` in the coordinator's config (default `true`) runs a job on the coordinator
  when no worker takes it. With `false`, the coordinator runs no test code: the job waits for a
  worker, and is `broken` (`no_worker`) if none comes within `execution.wait` (default `10m`).
  It then resolves no environment and checks no toolchain at the start of a run: the workers
  do, per build.

### The sandbox

`jigworks worker --sandbox podman` (or `docker`, rootless) takes untrusted work: the tests of
fork PRs and approved commits, which never run anywhere else. Each attempt runs in a container
of the job's runtime image, or `sandbox.default_image` for jobs without one, with the worker's
own Jigworks installed into a derived image (built once per image and version; installing
Jigworks' dependencies needs the network then). The image needs `python3` and `pip`.

```yaml
# the worker's config.yaml
sandbox:
  # one image, one set of toolchains: the arm variant builds Cortex-M boards, posix only native_sim
  default_image: ghcr.io/embeddedcontainers/zephyr:arm-1.0.1SDK@sha256:...
  images:          # a build's image by its system, before default_image
    esp-idf: docker.io/espressif/idf:v6.1.1@sha256:...
  registries: [ghcr.io/embeddedcontainers/, docker.io/espressif/]   # images may come only from these
  runtime: null    # the engine's OCI runtime: its default (crun, runc), or runsc (gVisor), kata
  yocto_mirrors: /srv/jigworks/yocto-trusted   # trusted downloads/ and sstate/, read-only
  cpus: 2
  memory: 4g
  pids: 1024
  tmpfs: 1g        # HOME and /tmp, each
  trusted: false   # true: sandbox trusted runs' attempts too
```

Untrusted builds run there too, if the worker offers their system (`--builds command`,
`zephyr`, `esp-idf`, ...): in the build's runtime image, else `images` for its system, else
`default_image`, the source and workspace read-only, the build directory the only writable
mount. The image's entrypoint runs first, as in a trusted container build (the ESP-IDF image
sets up `idf.py` there). They use the environments trusted runs prepared on that worker,
read-only; one that isn't there is prepared in a sandbox whose only way out is the worker's
egress proxy (public HTTPS only), into `envs-untrusted/` and `toolchains-untrusted/` under
the worker's home, which only untrusted runs use. An untrusted Yocto build (`--builds
yocto`, Podman only) fetches through the egress proxy, then builds offline in a work dir and
caches of its own; `sandbox.yocto_mirrors` names trusted caches it reads as mirrors.

`--untrusted-only` makes a sandboxed worker take nothing else: trusted runs keep running where
they did (on the coordinator, or on the workers and agents that took them before). That is
the way to add a sandbox to a bench without moving its own builds and tests, which use the
environments its coordinator already prepared.

`podman` and `docker` are the `oci` backend, a container per job; others (a microVM, a VM
per job on macOS) fit the same interface, and each must pass the same escape tests
([decision 0015, section 6](decisions/0015-workers-and-sandbox.md)).

The worker refuses a rootful engine (a container escape there is root on the worker);
`allow_rootful: true` is for tests only. Simulators run inside the sandbox (no container in a
container), and an `ip` medium gets `NET_ADMIN` in the sandbox's own network namespace only.
[Security](security.md#what-untrusted-code-can-still-do) has what the sandbox keeps out.

## Timing across the network (decision D20)

Test code runs on the coordinator or a worker, not on the bench host, so a test that times two console lines with `t.clock()` would
measure the network too. The agent stamps every console chunk with the time it left the board,
and the coordinator replays chunks with their original spacing, 250 ms late (a jitter buffer).
Timing between console lines then matches the bench host to within a few milliseconds, as long as
network jitter stays under 250 ms (`JIGWORKS_CONSOLE_PLAYOUT_S` changes it). `mark()` (before a
flash or reset) flushes the buffer first, so old output never counts as new.

On the reference bench (a MacBook on Wi-Fi as coordinator, a Pi 4 agent), a test timing a
1 s LED toggle between two console lines measured 0.898-1.024 s over 20 runs before this, and
failed one run against its 0.9-1.1 s limit; with it, 0.9964-1.0051 s and 20 of 20 passed.

A second bench host, an Orange Pi 5 with an NXP FRDM-MCXA153 reached over Tailscale, showed
two more effects, both fixed. When latency dropped mid-stream, re-estimating the clock offset
bunched lines together, so the offset is now fixed at the first chunk. And the serial driver
stamped lines up to 100 ms late (a `read()` that waited out its timeout), locally as much as
remotely. A 500 ms tick measured from the Mac now reads 495-502 ms per tick, mean 497.2 ms,
against 496.8 ms measured on the Orange Pi itself.

The cost is 250 ms more latency per console answer. Timing that needs better than that, or that
isn't on the console, belongs in agent-side primitives (`wait_edge`, `sample`; not built yet).

## Sharing a bench host

The agent takes the host's station locks, so a local daemon or `jigworks lab lease` on the bench
host never uses a board the agent has leased, and the other way round: each registration lists
the stations something else on the host holds, and the coordinator doesn't schedule those.

## When the network fails (decision D19)

| What happens | Coordinator | Agent |
| --- | --- | --- |
| No heartbeat for 15 s during a job | the attempt is `broken` with `agent_unreachable` (station), never `failed`; it's retried elsewhere | tears the station down (power off) and frees it |
| Agent silent for 15 s | its free stations become `suspect`; no canary runs while it's away (it would quarantine healthy boards) | |
| A lease ends while the agent is away | the station goes `suspect`, not `ready` | |
| Agent back | each suspect station gets a canary through the agent, then `ready` | ends any lease left from before, with teardown |

Drilled on the reference bench (a Pi 4 agent, a MacBook coordinator) by freezing the agent
mid-test: the console wait failed with `agent_unreachable` 14 s after the freeze, both stations
went suspect, and both were back in `ready` within a second of the agent resuming.

## Security

The agent's API can power, flash and read every board it serves. It needs its key (or a lease
token) on every request, but speaks plain HTTP: keep agents and the coordinator on a private
network (a lab VLAN, Tailscale) or put TLS in front. An `agent` token can register stations and
nothing else; the coordinator only reaches agents at the URL they registered. An agent's name
belongs to its token ([above](#agent-names-and-their-tokens)).

Test code never holds an agent's key. With a daemon, an attempt reaches its stations through
the daemon's station proxy with a token bound to that attempt's stations
([decision 0015](decisions/0015-workers-and-sandbox.md)): the daemon keeps the key, refuses
calls for any other station, and revokes the token when the attempt ends.

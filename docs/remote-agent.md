# Remote stations and workers

The coordinator doesn't have to sit next to the boards. Run `hil agent` (`hil` is an alias for
`hillab`) on each bench host, and it registers that host's stations with the coordinator, which
schedules them like its own. You can also run `hil worker` on other machines to take builds, test
code and simulations off the coordinator.

A test can't tell a remote station from a local one. It gets the same handle, the same errors
and the same records.

## How an agent connects

The agent dials out. It opens one WebSocket to the coordinator (`/agents/<name>/tunnel`) and
keeps it open, and everything the coordinator sends the agent travels through it. The bench
host listens only on its own localhost, so it needs no inbound port, port forwarding or VPN, and
it can sit behind NAT on another network.

Builds and test code run on the coordinator or on a [worker](#workers). The agent runs the
station's drivers. Through the tunnel:

| What | Direction | How |
| --- | --- | --- |
| Lease, power, flash, reset | coordinator to agent | HTTP calls to the agent's own drivers, guardrails and locks |
| Console output (`console.expect()`) | agent to coordinator | WebSocket stream of console bytes |
| Firmware images | coordinator to agent | `PUT /artifacts/<sha256>`, cached on the agent, sent once per image ([old ones are removed](storage.md#old-build-artifacts)) |
| Registration (name, key, stations) | agent to coordinator | `POST /agents/register` every 5 s |

## Set up an agent

Run the same HIL Lab version on the coordinator and its agents, and upgrade them together. The
agent protocol changes between some versions, and a coordinator refuses an agent that speaks
another protocol. An agent on another release with the same protocol connects, and `hil status`
and the dashboard say so.

The agent opens its stations' drivers itself, so install any driver package (an outside one,
like `examples/driver-shelly`) on the agent's host, not the coordinator's. The agent tells the
coordinator which drivers it has, and a station naming a driver its agent lacks gets no jobs.
See [writing drivers](writing-drivers.md).

On the coordinator, listen on the network and make a token with the `agent` scope:

```yaml
# <home>/config.yaml on the coordinator
api:
  listen: 0.0.0.0:8470
```

```sh
hil token create bench1 --scope agent         # the secret is printed once
```

On the bench host, start the agent with its inventory, which uses the same format as a local
one:

```sh
export HILLAB_AGENT_TOKEN=...                 # from the coordinator; never on the command line
hil agent -i lab/ --coordinator http://ci-host:8470
```

Run the agent with the same `--home` as anything else on that host, so they share its station
locks (see [Sharing a bench host](#sharing-a-bench-host)).

### Check that it registered

`hil status` and `hil lab list` on the coordinator show the agent and its stations.
`status` also shows the agent's host profile. The agent sends it with each registration and
probes it again every 10 minutes, so a newly installed tool or a user newly added to `dialout`
shows up without a restart:

```
  agent   pi        ok   tunnel  seen 2s ago  4 stations  hillab 0.18.1
          linux/arm64; reaches gpio, i2c, probe, serial, usb; has nrfutil 9.0.0, JLinkExe, pyocd 0.46.1, esptool, uhubctl 2.6.0; no west, nrfjprog, openocd
```

The coordinator keeps the last profile in `<home>/agents/<agent>.profile.json`, and
`hil check` uses it to tell you which stations a lab job can run on.

From then on, `hil lab lease`, `lab requalify`, `run` and `repro` on the coordinator use
remote stations too. To work on a remote station from your own machine, see
[working from your laptop](remote-access.md).

### The tunnel

The agent serves its API on `127.0.0.1:8790` (`--listen` changes it) and reaches the
coordinator through its tunnel. Both ends ping the tunnel every 5 s. A tunnel that stalls is
closed within about 15 s, and the agent reconnects, waiting 0.5 s between tries at first and
doubling up to 10 s. It keeps the same address on the coordinator. While the tunnel is down, the
coordinator treats the agent as unreachable, as in any [network failure](#when-the-network-fails).

`--advertise http://bench1:8790` is the older way to connect. The agent listens on the network
(`0.0.0.0:8790`) and the coordinator connects to it at that URL. It still works, but the
coordinator must be able to reach every bench host.

### Agent names and their tokens

An agent's name (`--name`, the host name by default) belongs to the token that first registers
it. The coordinator records the owner in `<home>/agents/<name>.owner.json` and refuses the name
to any other token.

A name the coordinator already knows without an owner is refused to every token until you bind
it. This happens with an agent registered before names had owners, or one registered over the
coordinator's Unix socket. Bind or unbind it on the coordinator:

```sh
hil token list                                # the token's name or id
hil agent adopt bench1 --token bench1         # only this token may register `bench1` now
hil agent disown bench1                       # unbind it (to move it to another token)
```

Both commands work only over the Unix socket, never over the network, or directly on the home
when no daemon runs. Both are audited (`agent.adopted`, `agent.disowned`). Disowning an agent
closes its tunnel.

### When an agent's token expires or is revoked

The coordinator closes the agent's tunnel within about 5 seconds. A job running through it ends
`broken`, and the agent's stations become `suspect`. An agent that doesn't dial out counts as
silent once its registrations are refused, so its stations become `suspect` after 15 s.

Tokens don't expire unless you make them with `--expires`. If an agent's does, replace it before
that date. On the coordinator:

```sh
hil token create bench1-2027 --scope agent --expires 365d
hil agent disown bench1
hil agent adopt bench1 --token bench1-2027
```

Then give the agent the new token, restart it, and revoke the old one.

### Keys and files

The agent keeps its key in `<home>/agent/key` (mode 0600) across restarts. The coordinator
keeps each agent's stations and key in `<home>/agents/<agent>--<lab>.yaml` (0600). You can also
use an agent without registering it: write that file yourself with `key: env:NAME`.

## Sharing a bench host

The agent takes the host's station locks. A local daemon or `hil lab lease` on the bench host
never uses a board the agent has leased, and the agent never uses one they hold. Each
registration lists the stations something else on the host holds, and the coordinator doesn't
schedule those.

## When the network fails

A network problem is the lab's fault, never your code's. Here is what each side does:

| What happens | Coordinator | Agent |
| --- | --- | --- |
| No heartbeat for 15 s during a job | The attempt is `broken` with `agent_unreachable` (a station diagnosis), never `failed`, and is retried elsewhere | Tears the station down (power off) and frees it |
| Agent silent for 15 s | Its free stations become `suspect`. No canary runs while it's away, because it would quarantine healthy boards | |
| The coordinator restarts | Each agent it knows has 60 s to reconnect, shown as `reconnecting`, before its stations go `suspect`. Jobs for its stations wait until it's back | Reconnects by itself, usually within 30 s |
| A lease ends while the agent is away | The station goes `suspect`, not `ready` | |
| Agent back | Each suspect station gets a canary through the agent, then goes `ready` | Ends any lease left from before, with teardown |

On the reference bench (a Pi 4 agent and a MacBook coordinator), freezing the agent mid-test
gave this result: the console wait failed with `agent_unreachable` 14 s after the freeze, both
stations went `suspect`, and both were back in `ready` within a second of the agent resuming.

## Console timing across the network

Test code runs on the coordinator or a worker, not on the bench host. A test that times two
console lines with `t.clock()` would therefore measure the network too. To avoid that, the
agent stamps every console chunk with the time it left the board, and the coordinator replays
the chunks with their original spacing, 250 ms late (a jitter buffer). The clock offset is
fixed at the first chunk, so a mid-stream drop in latency doesn't bunch lines together.

Timing between console lines then matches the bench host to within a few milliseconds, as long
as network jitter stays under 250 ms. `HILLAB_CONSOLE_PLAYOUT_S` changes the delay. `mark()`,
called before a flash or reset, flushes the buffer first, so old output never counts as new.

Measured on the reference bench, with a MacBook on Wi-Fi as coordinator and a Pi 4 agent, a test
timing a 1 s LED toggle between two console lines:

- without the jitter buffer: 0.898 to 1.024 s over 20 runs, and one run failed its 0.9 to 1.1 s
  limit;
- with it: 0.9964 to 1.0051 s, and 20 of 20 passed.

On a second bench host, an Orange Pi 5 with an NXP FRDM-MCXA153 reached over Tailscale, a
500 ms tick measured from the Mac reads 495 to 502 ms per tick (mean 497.2 ms), against
496.8 ms measured on the Orange Pi itself.

It holds over the internet too. A third bench host reaches its coordinator through a public HTTPS
address, with a round trip of about 90 ms that varies by 70 to 90 ms from one message to the next.
Over 21 runs, the same 1 s LED toggle read 1.0010 to 1.0019 s.

When the network varies by more than the buffer, the attempt gets a `link_jitter` note, and its
verdict stands. On that link, 15 of 105 attempts got one, all with a round trip that peaked above
1.7 s. If your test times the console and you see that note, don't trust the timing.

The cost is 250 ms of extra latency on every console answer. Timing that needs to be more
precise, or that isn't on the console, can use calls that run on the agent: GPIO's `set` and
`wait_edge`, which return times on the bench host's clock, and a meter's `sample` (see
[the inventory format](inventory-format.md#gpio)).

## Workers

A worker takes builds, test code and simulations off the coordinator. Say the coordinator is a
small VM and Zephyr builds are slow there. Run a worker on a build server:

```sh
export HILLAB_AGENT_TOKEN=...      # an agent-scope token from the coordinator
hil worker --coordinator http://ci-host:8470 --home ~/hl-worker --builds zephyr
```

The worker serves no stations. Like an agent, it dials out to the coordinator and nothing on it
listens on the network. This one takes test code for lab stations, simulated tests and Zephyr
builds. These options choose what a worker takes:

| Option | Takes |
| --- | --- |
| `--runs tests` | Test code for lab stations, which reaches its stations through the coordinator |
| `--runs sims` | Simulated and container tests: `native_sim`, BabbleSim, QEMU, `command` |
| neither | Both of the above |
| `--builds SYSTEM` | Builds of a system: `zephyr`, `esp-idf`, `yocto`, a plug-in's, or `command` (a plan's own build commands). Repeatable |

An agent that serves stations takes the same `--runs` and `--builds` options, so one bench host
can build and run its own boards' tests. An agent that only builds needs no inventory:

```sh
hil agent --builds yocto --home ~/hl --coordinator http://ci-host:8470
```

The worker's token limits what it takes. With `--project`, it takes those projects' runs. With
`--lab`, it takes tests on those labs' stations, plus builds and simulations of the projects
those labs allow ([restricted tokens](labs.md#who-may-use-a-lab)). A worker with a restricted
token never takes a run from a local directory. `--no-secrets` keeps a worker from receiving
secrets ([secrets on a worker](secrets.md#on-a-worker)).

### When the coordinator runs work itself

`execution.local` in the coordinator's config decides what happens when no worker takes a job.
With the default, `true`, the coordinator runs the job itself.

With `false`, the coordinator runs no test code. The job waits for a worker and ends `broken`
(`no_worker`) if none comes within `execution.wait` (default `10m`). The coordinator then also
resolves no environment and checks no toolchain at the start of a run; the workers do that, per
build.

### Builds on a worker

The coordinator sends every build of a system to a connected worker or agent that offers it.
A Yocto build goes to the one that already holds its work dir, where a rebuild takes minutes
instead of hours. Any other build goes to the least busy one, and to the same one each time when
all are idle, because its caches are warm. When none is connected, it builds locally, unless
`execution.local` is `false`.

The coordinator sends the plan's directory as a tarball, once per content, by hash. The tarball
holds the git-tracked files and the untracked files that aren't ignored. The worker unpacks it
and builds in its own home (store, work dirs, Yocto caches) within its own `config.yaml` limits
(`builds: {cpus, memory}`). A build's work dir is keyed by the plan's repo (or the coordinator's
host and path), not by where the source was unpacked, so each new commit reuses it.

The worker resolves the build's environment itself, as the coordinator does for its own builds.
It uses its ambient or adopted workspaces, or builds one in its own home
(`environments.build: auto`) with its own toolchains. The environment lock goes back with the
record, into the run's provenance and the coordinator's `env diff`. A repro sends the run's
lock, and the worker rebuilds that environment if it doesn't have it.

The worker keeps the record, attachments and artifacts until the coordinator fetches them.
Artifacts come back into the coordinator's store, verified by hash, so other tests, reports and
`repro` use them like a local build's.

Builds run one at a time on a worker or agent. Tests run as they come.

### Tests on a worker

The coordinator sends the plan's source and the test's images by hash, and fetches the record
and attachments when the attempt ends. Records say `environment.worker`, or `environment.agent`
for a test that ran on an agent.

- pytest and test kit tests on boards are shared between the workers that take them. A run starts on
  the worker that built it, and goes on to the next once that one has about four jobs. A build
  counts as four. Such a test gets the build's variables (`ZEPHYR_BASE`, say) only on the worker
  that built it, so don't rely on them in a test that runs on a board.
- Other tests stay with the worker that built them, when it takes them, because they need files
  that are only there: simulations (BabbleSim's, say), Twister, and any test of a Yocto image.
  `ptest` and `oeqa` tests of an image built on an agent always run on that agent, where the
  build's work dir is.
- A build or test that a worker couldn't run is retried on another worker, if there is one (a
  Yocto build stays with the worker that holds its work dir).
- A lab test on a worker reaches its stations through the coordinator, at the worker's
  `--coordinator` URL, with a token for that attempt's stations only. Station teardown stays on
  the coordinator. Between equally busy workers, one that is also the station's agent is chosen,
  because the console's path is shortest there.
- Tools a test uses from the host, such as BabbleSim and QEMU, must be installed on the worker.
  A runtime image brings its own.

### When a worker or the coordinator goes away

A job on a worker or agent keeps running when the coordinator goes away. The coordinator gives
up on one that doesn't answer for 10 minutes, and the job ends `broken` (`agent_error`).

A worker that was killed leaves its attempts behind. When it starts again, it removes the
attempts that have no record, since their output was never redacted, and the secrets
directories (`hl-secrets-*`) of its dead processes.

### The sandbox

A worker started with `--sandbox` takes untrusted work: the builds and tests of fork PRs and of
approved commits. That work runs nowhere else. To add a sandbox to a bench for fork PRs, while
the bench's own builds and tests stay where they are:

```sh
HILLAB_AGENT_TOKEN=... hil worker --coordinator http://ci-host:8470 --home ~/hl-sandbox \
  --sandbox podman --untrusted-only --builds zephyr
```

```yaml
# ~/hl-sandbox/config.yaml
sandbox:
  default_image: ghcr.io/embeddedcontainers/zephyr:arm-1.0.1SDK@sha256:...
  registries: [ghcr.io/embeddedcontainers/]
```

Each attempt runs in a rootless container of the job's runtime image, or of
`sandbox.default_image` for a job without one. The worker installs its own HIL Lab into a
derived image, built once per image and version. Installing HIL Lab's dependencies needs the
network at that point, and the image needs `python3` and `pip`.

`--untrusted-only` makes a sandboxed worker take nothing else. Trusted runs keep running where
they did: on the coordinator, or on the workers and agents that took them before. Their
environments stay where the coordinator already prepared them. Without `--untrusted-only`, a
sandboxed worker takes trusted work too.

Every setting, with its default where it has one:

```yaml
# the worker's config.yaml
sandbox:
  backend: oci     # the default: a rootless container through --sandbox podman or docker
  # one image, one set of toolchains: the arm variant builds Cortex-M boards, posix only native_sim
  default_image: ghcr.io/embeddedcontainers/zephyr:arm-1.0.1SDK@sha256:...
  images:          # a build's image by its system, before default_image
    esp-idf: docker.io/espressif/idf:v6.1.1@sha256:...
  registries: [ghcr.io/embeddedcontainers/, docker.io/espressif/]   # images may come only from these
  runtime: null    # the engine's OCI runtime: its default (crun, runc), or runsc (gVisor), kata
  yocto_mirrors: /srv/hillab/yocto-trusted   # trusted downloads/ and sstate/, read-only
  cpus: 2
  memory: 4g
  pids: 1024
  tmpfs: 1g        # HOME and /tmp, each
  trusted: false   # true: sandbox trusted runs' attempts too
```

`backend: oci` is the only sandbox built in: Podman or Docker, one container per job. A plug-in
can provide another, such as a microVM or a VM per job on macOS, and reads its own settings from
`sandbox.options`. It has to keep the same promises: no network except the egress proxy, no
capabilities, a read-only root and these limits
([writing plug-ins](writing-plugins.md#sandboxes)).

Untrusted builds run in the sandbox if the worker offers their system (`--builds command`,
`zephyr`, `esp-idf`, ...). The image is the build's runtime image, else `images` for its system,
else `default_image`. The source and workspace are mounted read-only, and the build directory is
the only writable mount. The image's entrypoint runs first, as in a trusted container build; the
ESP-IDF image sets up `idf.py` there.

Untrusted builds use the environments that trusted runs prepared on that worker, read-only. An
environment that isn't there is prepared in a sandbox whose only way out is the worker's egress
proxy (public HTTPS only). It goes into `envs-untrusted/` and `toolchains-untrusted/` under the
worker's home, which only untrusted runs use.

An untrusted Yocto build (`--builds yocto`, Podman only) fetches through the egress proxy, then
builds offline in a work dir and caches of its own. `sandbox.yocto_mirrors` names trusted
caches it reads as mirrors.

A few more rules:

- The worker refuses a rootful engine, because a container escape there is root on the worker.
  `allow_rootful: true` is for tests only.
- The worker asks the engine (`podman info`, `docker info`) whether it runs rootless. If that
  command fails or prints nothing, the worker doesn't start, and the error gives the exit code
  and the first lines the engine printed. On Linux, an error about user namespaces, a re-exec
  or "Permission denied" usually means the host restricts unprivileged user namespaces (the
  sysctls `kernel.apparmor_restrict_unprivileged_userns` and `user.max_user_namespaces`).
- Simulators run inside the sandbox, with no container inside a container. An `ip` medium gets
  `NET_ADMIN` in the sandbox's own network namespace only.

[Security](security.md#how-untrusted-code-is-contained) describes what the sandbox keeps out and
what untrusted code can still do.

## Security

The agent's API can power, flash and read every board it serves. It requires its key (or a
lease token) on every request, but it speaks plain HTTP. Keep agents and the coordinator on a
private network (a lab VLAN, a VPN) or put TLS in front
([HTTPS and webhooks](deploying.md#https-and-webhooks)).

An `agent` token can register stations and nothing else. The coordinator only reaches agents at
the URL they registered, and an agent's name belongs to its token (see
[agent names and their tokens](#agent-names-and-their-tokens)).

Test code never holds an agent's key. With a daemon, an attempt reaches its stations through the
daemon's station proxy, with a token bound to that attempt's stations. The daemon keeps the key,
refuses calls for any other station, and revokes the token when the attempt ends.

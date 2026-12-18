# 0022 · Laptop access and link quality

Status: accepted by the maintainer (Dec 15 2026), with section 8's answers: a held lease;
forwarding only to declared addresses; the off-network test from the guest Wi-Fi; uploads
streamed and resumable. Settles D54 and D55 of the [Phase 4 plan](../plans/phase4_plan.md) for
milestone M3, and the plan's upload item (audit 6.3).

## 1. What the code does today

* **Interactive leases exist, but only on the coordinator host.** The API has `POST /leases`,
  `/leases/{id}/heartbeat` and `/leases/{id}/end` under the `lease` scope
  (`api/station_routes.py`). `jigworks lab lease` takes one, then opens the station in its own
  process (`open_station`), which talks to the agent through the coordinator's tunnel. That
  only works where the tunnel is: on the coordinator host (`cli/lab.py`, audit 6.3).
* **A station proxy exists, in the wrong place.** Sandboxed workers drive a station through the
  coordinator: `service/workers/proxy.py` mirrors the agent's routes under
  `/attempts/{attempt}/stations/{station}`, checks each call against the attempt's grant, and
  forwards it with the agent's key, which never leaves the coordinator. The worker runs the
  ordinary remote client with that prefix as its agent's URL. It is part of the `workers`
  service plug-in, so core can't use it.
* **No port forwarding** from anyone to a DUT service through the agent.
* **Link quality is binary.** An agent is `ok` or `lost` (`remote/registry.py`). The tunnel's
  WebSocket pings detect a stall but aren't measured; jitter above the console's 250 ms
  playout buffer (`client.py`, `PLAYOUT_S`) isn't detected.
* **Uploads are whole-file from memory**: `client.py` reads the image with `read_bytes()`, the
  proxy reads the whole body, and both use a fixed 300 s timeout.

## 2. Laptop access (D54)

**The proxy moves to core and takes a second kind of grant.** `jigworks.remote.proxy` holds the
proxy, with one grant check and two grant kinds:

* an **attempt grant** (decision 0015): the `workers` plug-in issues and ends these, and mounts
  the proxy under `/attempts/{attempt}/stations/{station}` as now;
* a **lease grant**: core issues one with each interactive lease, and the proxy is mounted
  under `/leases/{lease}/stations/{station}`. Its token is the lease's own, returned by
  `POST /leases` to its holder; it is good for that station only, until the lease ends.

A laptop then does what a worker does: it runs the ordinary remote client (`RemoteNode`, the
generic call, the console stream, uploads) with the proxy prefix as its agent's URL and the
lease token as its key. No new client code path, and no direct route to agents (0019).

**The CLI.** Every command takes `--url` (or `JIGWORKS_URL`) and authenticates with
`JIGWORKS_TOKEN` or the session from `jigworks login`, as `submit` and `history` do. Without
`--url` they act on this machine's daemon, as `lab lease` does now.

* `jigworks lab lease <station> [--for 2h]` **holds** the lease in its terminal: it sends the
  heartbeats, records the lease (id, station, coordinator, token) in a file in the user's
  state directory, readable by the user only, and removes it when the lease ends. With `-c` or
  a TTY it still offers the Python shell with the station's handle.
* `jigworks lab console|power|flash|reset|forward <station>` use the held lease for that
  station from another terminal. Without one, `console`, `power` and `reset` take a short lease
  of their own for the command's length; `flash` and `forward` refuse and say to hold a lease
  first, since the canary would undo a flash when a short lease ends.
* `power on|off|cycle`; `flash <file>` (with the station's flash driver, uploaded as in
  section 5); `reset`; `console` (interactive, `Ctrl-]` to leave; `--log FILE` to keep a copy);
  `forward <local-port>:<device-port> [--role R]` (section 3).

**When the lease ends** (by the holder, its time, an idle timeout, or missed heartbeats): the
station's teardown runs, and **its canary runs only if the lease flashed or forwarded**, as D54
says. The proxy records which. A lease that only watched the console or cycled power returns
to `ready` without one. The idle timeout (`leases.idle`, default 30 minutes) counts time with
no proxied operation and no open stream.

**Scopes.** Starting a lease needs `lease`, as now. Through a lease grant, the generic call's
operations need nothing more: the lease is the permission. The audit plug-in, when installed,
records the lease's start and end and each flash and forward.

## 3. Port forwarding

A device declares what may be forwarded to it:

```yaml
devices:
  - role: dut
    target: imx93-11x11-lpddr4x-frdm
    forward: { ports: [22] }                    # the address is the board's link (below)
  - role: gateway
    target: ...
    forward: { address: 192.168.50.2, ports: [22, 80] }
```

`address` is an IP address the agent can reach, or `link` (the default): the board's address
on the agent's own link to it, as `network_host()` finds it (the FRDM-IMX93's USB network,
`fe80::...%usbN`). A device without `forward` refuses every forward.

The laptop's `jigworks lab forward 2222:22` listens on `127.0.0.1:2222`. Each connection opens
a WebSocket stream through the coordinator,
`/leases/{lease}/stations/{station}/streams/tcp/{role}/{port}`, which the coordinator passes to
the agent on the tunnel's existing multiplexed streams. The agent checks the port against the
device's `forward` and the lease, then connects. Bytes pass unchanged; the agent never
connects anywhere else.

## 4. Link quality (D55)

The coordinator sends a **ping frame** on each agent's tunnel every 2 s, carrying its own
monotonic timestamp; the agent echoes it at once. From the echoes the coordinator keeps, per
agent:

* **RTT**: the latest, an EWMA, and the maximum over the last minute;
* **jitter**: an EWMA of the change in RTT from one ping to the next (as RFC 3550 does for
  packet delay);
* **loss**: the share of the last 60 pings with no echo within 5 s.

The frame is new in protocol 3 (section 5). Until an agent's first echo its link shows "not
measured". Where they show:

* `jigworks status` and `GET /agents`: next to `ok`/`lost`;
* the report: on the attempt's page;
* each attempt's record: `environment.link` with RTT, jitter and loss over the attempt (no
  record format change: `environment` is already a free dict);
* a **`link_jitter` note** on an attempt when jitter went over the console playout buffer
  during it. It is a note, not a diagnosis: the attempt's verdict doesn't change.

Scheduling ignores link quality for now, as D55 says.

## 5. Uploads, streamed and resumable

An image goes from the client (a laptop, a worker, or the coordinator) to the agent's artifact
store, addressed by its SHA-256 digest:

* **Streamed**: the client reads from disk in chunks; the proxy passes chunks through without
  holding the body; the agent writes them to `<digest>.part` and moves the file into place
  only when the digest checks out.
* **Resumable**: `HEAD /artifacts/{digest}` answers 200 for a complete artifact, or 404 with
  the length of the partial one it holds (`Upload-Offset`). The client sends the rest with
  `Content-Range`. A partial upload is kept for 24 hours, and within the agent's existing
  artifact store limit.
* **Timeouts follow progress**: an upload fails when no bytes have moved for 60 s, not after
  a fixed 300 s.

The agent's artifact routes keep their paths. The ranges, `Upload-Offset` and the tunnel's
ping frame make this **protocol 3**: a hard cutover as in M2 (coordinator and agents upgraded
together; an older agent is refused at registration with the version message).

## 6. Order of work

Each step leaves the suite green and is its own commit, as in M2.

1. **Uploads**: streamed and resumable on the client, the proxy and the agent; protocol 3.
2. **The proxy in core**, with attempt grants (the `workers` plug-in) and lease grants (core);
   the workers suites pass unchanged.
3. **Laptop leases**: the lease token; the held lease and its file; `--url` on `lab lease`;
   the idle timeout; the canary only after a flash or forward.
4. **The commands**: `lab console`, `power`, `flash` and `reset`.
5. **Forwarding**: the inventory's `forward`; the TCP stream through the coordinator and the
   tunnel; `lab forward`.
6. **Link quality**: the ping frame; RTT, jitter and loss in the registry, `status`, the API,
   the record and the report; the `link_jitter` note.
7. **Docs**: `docs/remote-access.md` (from a laptop: install, `login`, hold a lease, the
   commands, forwarding; a plain reverse proxy in front of the coordinator, with WebSocket
   upgrades); the inventory, agent and API docs.
8. **The bench**: the dev build on every machine; the demos; then criterion 4 from the
   maintainer's laptop on the guest Wi-Fi: console, power cycle and flash on a board, and SSH
   to the FRDM-IMX93 through `lab forward`. A network drill for the link numbers, as
   `notes/evidence/net-drill-*`.

**Done when** (plan): criterion 4, and criterion 6's measuring half, pass from the
maintainer's laptop on a network other than the coordinator's.

## 7. Not in M3

* Health by scope (board, bench, link): M4's D56. M3 measures the link; M4 decides what it
  counts against. (Canaries already don't count link failures against the board, Dec 15.)
* Scheduling by link quality.
* A console in the browser: M3b's dashboard can use these streams later.
* UDP forwarding, and forwarding from a test (rather than a person) to a DUT.

## 8. Questions for the maintainer (answered Dec 15 2026)

1. How the commands relate to the lease: **a held lease**; `console`, `power` and `reset` may
   take a short one; `flash` and `forward` need a held one.
2. What may be forwarded: **only the addresses and ports a device declares.**
3. The off-network test: **from the guest Wi-Fi**, which can't reach the main LAN, through the
   coordinator's tailnet URL. Tailscale stays a convenience: the docs show a plain reverse
   proxy.
4. Uploads: **streamed and resumable.**

## 9. Decisions made during the work

* **A lease says whether it is driven only through the proxy** (`via_proxy` on `POST /leases`;
  `lab lease --url` sets it). Only such a lease skips the canary when it didn't flash, and only
  it has the idle timeout: a lease taken on the coordinator's own host (`lab lease` without
  `--url`, the MCP server's `lease_station` for someone at the bench) can drive the station
  without the proxy, so the proxy can't tell what it did. Those keep the canary after every
  lease, as before.
* **A station the coordinator serves itself** (no agent) is refused a `via_proxy` lease, with a
  message saying to lease it on the coordinator's host. The proxy forwards to agents only.
* **Heartbeats don't count as use** for the idle timeout, neither the lease's nor the agent
  lease's; an open console stream does. A `lab lease` shell opens its consoles, so it isn't
  idle while it runs; `--hold` opens nothing. An upload or operation in flight counts as use.
* **The MCP server's `lease_station` drops the token** from what it returns: the lease is for a
  person at the bench, and the token has no business in a conversation.
* **One agent lease for the whole interactive lease.** Ending an agent lease runs station
  teardown, which powers the board off: if each `lab power|flash|reset|console` opened and ended
  its own, `lab power on` would undo itself. The proxy keeps the first agent lease a lease grant
  opens, hands it to every later command, ignores their `end`, and the coordinator heartbeats it
  between commands (the agent gives up after `LOST_S`). It ends with the interactive lease.
* **`environment.link` is keyed by agent** (`{"bench1": {"rtt_ms", "rtt_max_ms", "jitter_ms",
  "jitter_max_ms", "loss", "pings"}}`): an attempt on several stations can span agents. The
  `link_jitter` note compares `jitter_max_ms` with the console's playout buffer (250 ms).
* **Only tunnels are measured.** The ping frame rides the tunnel; an agent the coordinator
  reaches at a URL shows "not measured". Every agent in this lab dials out.
* **From the bench:** `lab flash` sends a disk image's `.bmap` with it (`x.wic.zst` takes
  `x.wic.bmap`), or the FRDM-IMX93's write went unverified; and a board flashed through its
  recovery Linux stays there until `lab reset` boots the new image, as the recovery driver
  always did (the guide says so).
* **From the review:** a node operation other than a read (`oeqa`, say) counts as changing the
  board, like a flash or erase; reset and power don't. `lab lease` holds only with `--hold`
  (piped stdin still runs in its shell), and `--hold` needs a daemon or `--url`. A shell lease
  taken on the coordinator's host opens the station itself, so other terminals can't drive it
  while the shell is open (they'd need a second agent lease or the same serial port); with
  `--hold` they share the lease's one agent lease through the proxy.
* **A second upload of the same image waits for the first** (step 1's fix): two attempts send
  one image to one agent at once in a fan-out, and the store refusing the second broke it.

# Working on a board from your laptop

A lab's boards sit on bench hosts, often on another network. You don't need to be there to work
on one: lease a station through the coordinator, then power it, flash it, open its console and
reach its network ports from your own machine. Everything goes through the coordinator, the same
way a test's driver calls do. Your laptop needs no route to the bench host, and nothing on the
bench host listens on its network (decision 0022).

```
 your laptop                         coordinator                         bench host (agent)
 ───────────                         ───────────                         ──────────────────
 jigworks lab lease ── POST /leases ──> lease + a token for it
 jigworks lab power/flash/reset ─────> station proxy ── tunnel ────────> drivers
 jigworks lab console <──────────────> station proxy <═ tunnel ════════> console
 ssh -p 2222 127.0.0.1                                                    the board's
   └─ jigworks lab forward 2222:22 ══> station proxy ══ tunnel ════════>   port 22
```

## What you need

- The coordinator's URL, reachable from where you are (`https://ci.example`).
- A credential that may lease stations: run `jigworks login --url https://ci.example` (developer
  role or above), or set `JIGWORKS_TOKEN` to a token made with
  `jigworks token create alice --scope lab`.
- The station's id: `jigworks lab list` on the coordinator, or `GET /stations`.

Set `JIGWORKS_URL` once and every command below uses it; `--url` on a command overrides it.

```sh
export JIGWORKS_URL=https://ci.example
jigworks login --url $JIGWORKS_URL
```

## Hold a lease

```sh
jigworks lab lease frdm-imx93 --for 2h --hold
```

```
Station home-lab/frdm-imx93 is yours until 16:40 (lease l_01JF...).
From another terminal: jigworks lab console|power|flash|reset frdm-imx93
Ctrl-C to give it back: its canary runs if you flashed it.
```

The station is yours: the scheduler gives it no jobs until the lease ends. Leave this terminal
open; it keeps the lease alive. Ctrl-C (or closing the terminal) gives the station back.

Without `--hold`, in a terminal, you get a Python shell with the station's handle instead, as on
the coordinator's own host (`station`, `dut`, `flash(path)`). With `-c CODE` it runs that code
and gives the station back.

The lease records itself in `~/.local/state/jigworks/leases/` (readable by you only: it holds
the lease's token), so the commands below find it from any terminal on this machine.

## Drive the station

From another terminal:

```sh
jigworks lab power frdm-imx93 cycle           # on, off or cycle
jigworks lab flash frdm-imx93 build/zephyr/zephyr.hex
jigworks lab reset frdm-imx93
jigworks lab console frdm-imx93 --log console.txt
```

- `--role ROLE` picks another device on a multi-device station (default: `dut`).
- `lab flash` uses the station's own flash driver and guardrails ([security](security.md)), and
  uploads the image to the bench host in pieces. A dropped connection resumes where it stopped;
  an image already there isn't sent again.
  A disk image's block map goes with it (`x.wic.zst` takes `x.wic.bmap` from the same folder),
  so a Linux board's write is checked block by block. A Linux board flashed through its recovery
  Linux stays there: `lab reset` (or `lab power ... cycle`) boots the new image.
- `lab console` is interactive: what you type goes to the board. Ctrl-] leaves. Without a
  terminal it sends its standard input, so `echo help | jigworks lab console frdm-imx93` works
  in a script.
- The board stays as you left it between commands: powered, flashed, booted. The station is torn
  down (powered off) only when the lease ends.

Without a held lease, `power`, `reset` and `console` take a short lease of their own for the
command's length. `flash` and `forward` refuse: a short lease would end as soon as the command
did, and the canary would put the old firmware straight back.

## Reach the board's network

A device lists the ports a lease's holder may forward to in the
[inventory](inventory-format.md):

```yaml
devices:
  - role: dut
    target: imx93-11x11-lpddr4x-frdm
    forward: { ports: [22] }    # the board's address on the bench host's link to it
```

Then, while you hold the lease:

```sh
jigworks lab forward frdm-imx93 2222:22
ssh -p 2222 root@127.0.0.1
```

`lab forward` listens on `127.0.0.1` only, and runs until Ctrl-C. Each connection is carried
through the coordinator to the bench host, which connects to the board. Only the ports the
inventory lists are reachable; a device without `forward` refuses every forward.

## When the lease ends

A lease ends when you give it back, when its time is up, when its terminal stops sending
heartbeats, or after **30 minutes unused**: no command, and no open console or forward
(`leases.idle` in the coordinator's config; `null` turns it off).

Then the station's teardown runs. **Its canary runs only if you flashed it or forwarded to
it**, so the next job starts from known firmware. A lease that only watched the console or
cycled power gives the station straight back as `ready`.

A lease taken on the coordinator's own host (`jigworks lab lease` without `--url`) could drive
the board by other means, so its canary always runs, and it has no idle limit.

## The link

Every agent's tunnel is measured: the coordinator pings it every 2 seconds. `jigworks status`
shows each agent's round-trip time, jitter and loss:

```
  agent   bench1     ok   tunnel  seen 1.2s ago  2 stations  rtt 38 ms (max 61)  jitter 4.1 ms  loss 0%
```

Each hardware attempt's record keeps what its link did while it ran (`environment.link`). If
jitter went over the console's playout buffer (250 ms), the attempt gets a `link_jitter` note:
console timings in that attempt (response times, silence) may be off by that much. A note
doesn't change the attempt's status.

## Limits

- A station the coordinator serves itself (no agent) can't be leased from another machine.
  Lease it on the coordinator's host.
- Forwarding carries TCP only.
- An agent reached at a URL, rather than dialing out, isn't measured: its link shows "not
  measured".

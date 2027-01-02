---
description: Lease a lab board from your own machine, then power it, flash it, open its console and reach its network ports.
---

# Working from your laptop

A lab's boards sit on bench hosts, often on another network. Lease a station through the
coordinator, and you can power it, flash it, open its console and reach its network ports from
your own machine.

Everything goes through the coordinator, the same way a test's driver calls do. Your laptop
talks only to the coordinator: `hil lab lease` (`hil` is an alias for `hillab`) asks it for a lease
and a token, and the `lab power`, `flash`, `reset`, `console` and `forward` commands go to its
station proxy. The proxy passes them through the agent's tunnel to the bench host, which runs the
drivers or connects to the board's port. Your laptop needs no route to the bench host, and nothing
on the bench host listens on its network.

<figure class="diagram">
--8<-- "docs/diagrams/remote-access.html"
</figure>

## What you need

- The coordinator's URL, reachable from where you are (`https://ci.example`).
- A credential that may lease stations: run `hil login --url https://ci.example` (developer
  role or above), or set `HILLAB_TOKEN` to a token made with
  `hil token create alice --scope lab`.
- The station's id: `hil lab list` on the coordinator, or `GET /stations`.

Set `HILLAB_URL` once and every command below uses it; `--url` on a command overrides it.

```sh
export HILLAB_URL=https://ci.example
hil login --url $HILLAB_URL
```

## Hold a lease

```sh
hil lab lease frdm-imx93 --for 2h --hold
```

```text
Station home-lab/frdm-imx93 is yours until 16:40 (lease l_01JF...).
From another terminal: hillab lab console|power|flash|reset frdm-imx93
Ctrl-C to give it back: its canary runs if you flashed it.
```

The scheduler gives the station no jobs until the lease ends. Leave this terminal open, because
it keeps the lease alive. Ctrl-C, or closing the terminal, gives the station back.

Without `--hold` you get a Python shell with the station's handle instead, as on
the coordinator's own host (`station`, `dut`, `flash(path)`). With `-c CODE` it runs that code
and gives the station back.

The lease records itself in `~/.local/state/hillab/leases/`, so the commands below find it from
any terminal on this machine. Only you can read that directory, because it holds the lease's
token.

## Drive the station

From another terminal:

```sh
hil lab power frdm-imx93 cycle              # on, off or cycle
hil lab flash frdm-imx93 build/zephyr/zephyr.hex
hil lab reset frdm-imx93
hil lab console frdm-imx93 --log console.txt
```

- `--role ROLE` picks another device on a multi-device station (default: `dut`).
- `lab flash` uses the station's own flash driver and guardrails (see [security](security.md)).
  It uploads the image to the bench host in pieces. A dropped connection resumes where it
  stopped, and an image already on the bench host isn't sent again.
- A disk image's block map goes with it (`x.wic.zst` takes `x.wic.bmap` from the same folder),
  so a Linux board's write is checked block by block. A Linux board flashed through its recovery
  Linux stays in recovery until you run `lab reset` (or `lab power ... cycle`), which boots the
  new image.
- `--name NAME` picks one of a device's [several consoles](inventory-format.md#several-consoles) for
  `lab console` (default: the device's default console).
- `lab console` is interactive: what you type goes to the board, and Ctrl-] leaves. Without a
  terminal it sends its standard input, so `echo help | hil lab console frdm-imx93` works
  in a script. It first says what it opened, such as the port and its baud rate, and on an RTT
  console it warns when the running firmware has no RTT control block. Both go to standard error,
  so they stay out of piped output.
- Between commands the board stays as you left it: powered, flashed, booted. The station is torn
  down (powered off) only when the lease ends.

Without a held lease, `power`, `reset` and `console` take a short lease of their own that lasts
as long as the command. `flash` and `forward` refuse to run without a held lease. A short lease
would end as soon as the command did, and the canary would put the old firmware straight back.

## Reach the board's network

In the [inventory](inventory-format.md), each device lists the ports that a lease holder may
forward to:

```yaml
devices:
  - role: dut
    target: imx93-11x11-lpddr4x-frdm
    forward: { ports: [22] }    # the board's address on the bench host's link to it
```

Then, while you hold the lease:

```sh
hil lab forward frdm-imx93 2222:22
ssh -p 2222 root@127.0.0.1
```

`lab forward` listens on `127.0.0.1` only and runs until you press Ctrl-C. Each connection is
carried through the coordinator to the bench host, which connects to the board. Only the ports
the inventory lists are reachable, and a device without `forward` refuses every forward.

## When the lease ends

A lease ends when you give it back, when its time is up, when its terminal stops sending
heartbeats, or after 30 minutes unused. Unused means no command and no open console or forward.
`leases.idle` in the coordinator's config sets the limit, and `null` turns it off.

Then the station's teardown runs. If you flashed the station or forwarded to it, its canary
runs too, so the next job starts from known firmware. A lease that only watched the console or
cycled power gives the station straight back as `ready`.

A lease taken on the coordinator's own host (`hil lab lease` without `--url`) could drive
the board by other means, so its canary always runs. It has no idle limit.

## Check the link

The coordinator pings every agent's tunnel every 2 seconds. `hil status` shows each agent's
round-trip time, jitter and loss:

```text
  agent   bench1     ok   tunnel  seen 1.2s ago  2 stations  rtt 38 ms (max 61)  jitter 4.1 ms  loss 0%
```

Each hardware attempt's record keeps what its link did while it ran (`environment.link`). If
jitter went over the console's playout buffer (250 ms), the attempt gets a `link_jitter` note.
Console timings in that attempt, such as response times and silences, may be off by that much.
A note doesn't change the attempt's status.

## Limits

- A station the coordinator serves itself, with no agent, can't be leased from another
  machine. Lease it on the coordinator's host.
- Forwarding carries TCP only.
- An agent that the coordinator reaches at a URL, instead of one that dials out, isn't measured.
  Its link shows "not measured".

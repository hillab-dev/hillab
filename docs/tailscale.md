# Using Tailscale

[Tailscale](https://tailscale.com/) joins machines on different networks into one private
network, a tailnet. It's one way to build the [host network](hosts.md) that your coordinator,
bench hosts, laptops and CI share.

Nothing in HIL Lab needs it. Agents already connect out through NAT, so you can do without it if:

- all your machines are on one LAN, or
- the coordinator has a name with HTTPS that everyone can reach, through a
  [reverse proxy](deploying.md#https-and-webhooks).

Without a public name or a proxy of your own, Tailscale gives you:

- a private HTTPS address for the coordinator, which laptops and CI jobs can reach from anywhere
- SSH to bench hosts at other sites, for maintenance

## What has been tested

HIL Lab's own lab runs its coordinator and Linux and macOS agents over a tailnet, and
GitHub-hosted jobs submit to it through Funnel. Its HTTPS address comes from another proxy built
on Tailscale. Not yet verified:

- agents connecting through `tailscale serve` itself
- a CI job joining the tailnet
- a Funnel that exposes only `/hooks`
- the access rules below, exactly as written

## Before you start

You need a coordinator that [runs as a service](deploying.md), and a tailnet you administer. In
Tailscale's admin console, on the DNS page, enable MagicDNS and
[HTTPS certificates](https://tailscale.com/kb/1153/enabling-https).

!!! warning "Machine names become public"
    Certificates are recorded in public logs, with the machine's name and your tailnet's name.
    Rename a machine first if its name gives something away.

The examples use a host named `coordinator` in a tailnet named `example.ts.net`, so its address is
`https://coordinator.example.ts.net`. Replace both.

## Set the access rules

A new tailnet lets every machine reach every other. For a lab, a bench host needs only the
coordinator. In the tailnet policy file, give each kind of machine a
[tag](https://tailscale.com/kb/1068/tags) and allow only what it needs:

```json
{
  "tagOwners": {
    "tag:hil-coordinator": ["autogroup:admin"],
    "tag:hil-bench":       ["autogroup:admin"],
    "tag:hil-ci":          ["autogroup:admin"]
  },
  "grants": [
    // Agents, workers, CI and people reach the coordinator's HTTPS address
    {
      "src": ["tag:hil-bench", "tag:hil-ci", "autogroup:member"],
      "dst": ["tag:hil-coordinator"],
      "ip":  ["tcp:443"]
    },
    // Admins reach every lab machine over SSH
    {
      "src": ["autogroup:admin"],
      "dst": ["tag:hil-coordinator", "tag:hil-bench"],
      "ip":  ["tcp:22"]
    }
  ],
  "ssh": [
    {
      "action": "check",
      "src":    ["autogroup:admin"],
      "dst":    ["tag:hil-coordinator", "tag:hil-bench"],
      "users":  ["autogroup:nonroot"]
    }
  ]
}
```

If the tailnet has other uses, merge this into your policy instead of replacing it. Rules only
add access, so these restrict nothing until you remove the default allow-all rule. Removing it
affects every machine in the tailnet, so first add rules for whatever else relies on it.

These rules decide who can open a connection. Every caller still needs a HIL Lab
[token](operating.md#the-api-tokens-and-tls) or [login](identity.md), even on the tailnet.

## Set up the coordinator

[Install Tailscale](https://tailscale.com/download) on the coordinator's host and join with its
tag:

```sh
sudo tailscale up --advertise-tags=tag:hil-coordinator
```

Keep HIL Lab's API on loopback, so the only way in from another machine is through Tailscale:

```yaml
# <home>/config.yaml
api:
  listen: 127.0.0.1:8470
```

With the container image, publish the port on the host's loopback instead
(`-p 127.0.0.1:8470:8470`), as in [the image](deploying.md#the-image).

Then have Tailscale serve it over HTTPS:

```sh
sudo tailscale serve --bg 8470
tailscale serve status
```

With `--bg`, it stays on after a reboot. Check it from another machine on the tailnet:

```sh
curl https://coordinator.example.ts.net/healthz
```

If people [log in](identity.md), set the address in `config.yaml` too, and restart the daemon:

```yaml
auth:
  public_url: https://coordinator.example.ts.net
```

GitHub logins work on this private address, because it's the browser that follows the redirect.
Links in commit statuses open only for people on the tailnet.

Tailscale passes each client's address in `X-Forwarded-For`. The daemon trusts that header from
loopback, so the audit log shows tailnet addresses. In a container, the requests come from the
container network instead: set `FORWARDED_ALLOW_IPS` as [the image](deploying.md#the-image)
describes.

## Connect a bench host

Join with the bench tag:

```sh
sudo tailscale up --advertise-tags=tag:hil-bench
```

This prints a link to approve in a browser. To join from a script or an Ansible playbook, with no
browser, create a tagged [auth key](https://tailscale.com/kb/1085/auth-keys) in the admin console
and pass it with `--auth-key`. Treat the key as a secret.

A tagged machine's Tailscale key doesn't expire by default. An untagged one's does, and its agent
then drops off the tailnet until someone logs in again.

Point the agent at the coordinator's address. `hil` is an alias for `hillab`:

```sh
export HILLAB_AGENT_TOKEN=...      # an agent-scope token from the coordinator
hil agent -i lab/ --coordinator https://coordinator.example.ts.net
```

[Remote stations and workers](remote-agent.md#set-up-an-agent) covers the token and the rest of
the setup, which is the same as on any network. Workers connect the same way, with
`hil worker --coordinator`. On the coordinator, `hil status` should list the agent as `ok`.

The boards on a bench host don't join the tailnet. You reach them
[through a lease](remote-access.md).

### SSH for maintenance

HIL Lab doesn't use SSH to reach a bench host, but you'll want it for updates and repairs.
The host's usual SSH server works over the tailnet. On Linux, Tailscale can handle SSH itself, so
there are no keys to hand out:

```sh
sudo tailscale set --ssh
```

If you're connected to the machine's Tailscale address over SSH at the time, that session hangs.
Before you update or reboot a host, [drain its stations](hosts.md#patching-or-rebooting-a-bench-host).

## Connect a laptop

Install Tailscale, join the tailnet and use the same address:

```sh
export HILLAB_URL=https://coordinator.example.ts.net
hil login --url $HILLAB_URL
```

The dashboard is at that address too. [Working from your laptop](remote-access.md) covers
leases, flashing and consoles.

## Connect CI

A self-hosted runner can join the tailnet like any other machine. A GitHub-hosted runner is on
the internet, and has two ways in.

=== "Join the tailnet from the job"

    The coordinator stays private. Tailscale's
    [GitHub Action](https://tailscale.com/docs/integrations/github/github-action) adds the runner
    to the tailnet for the length of the job.

    1. In Tailscale's admin console, under **Trust credentials**, create an OpenID Connect
       credential for GitHub. Limit its subject to your repository, and give it the
       **Auth Keys: Write** scope and the tag `tag:hil-ci`.
    2. In the repository's settings, add the variables `HILLAB_URL`, `TS_CLIENT_ID` and
       `TS_AUDIENCE` (the last two are shown when you create the credential), and the secret
       `HILLAB_TOKEN`.
    3. Join before the submit step:

    ```yaml
    name: hil
    on:
      push:
        branches: [main]
    permissions:
      contents: read
      id-token: write        # lets the Tailscale step prove which repository it runs for
    jobs:
      hil:
        runs-on: ubuntu-latest
        timeout-minutes: 90
        steps:
          - uses: tailscale/github-action@v4
            with:
              oauth-client-id: ${{ vars.TS_CLIENT_ID }}
              audience: ${{ vars.TS_AUDIENCE }}
              tags: tag:hil-ci
              ping: coordinator.example.ts.net      # wait until the coordinator is reachable
          - uses: astral-sh/setup-uv@v5
          - run: uvx hillab submit --timeout 60m
            env:
              HILLAB_URL: ${{ vars.HILLAB_URL }}
              HILLAB_TOKEN: ${{ secrets.HILLAB_TOKEN }}
    ```

    Not yet verified with HIL Lab.

=== "Make the API public with Funnel"

    [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) gives the coordinator's address to
    the whole internet, so CI needs no Tailscale. Read
    [exposing the whole API](deploying.md#exposing-the-whole-api) first: tokens are then the only
    thing between the internet and your lab.

    ```sh
    sudo tailscale funnel --bg 8470
    ```

    The address stays the same. Tailscale describes Funnel as beta, and limits its bandwidth.

    To go back to the tailnet only:

    ```sh
    sudo tailscale funnel reset           # also clears what `tailscale serve` set up
    sudo tailscale serve --bg 8470
    ```

[Your bench in CI](bench-in-ci.md) covers the token and the rest of the CI setup.

### Webhooks only

The coordinator can poll your forge without any inbound access. To have a push start a run
sooner, expose `/hooks` and nothing else. Funnel can do that on another port while
`tailscale serve` keeps the API private on 443:

```sh
sudo tailscale funnel --bg --https=8443 --set-path=/hooks http://127.0.0.1:8470/hooks
```

The webhook's URL is then `https://coordinator.example.ts.net:8443/hooks`. Funnel allows only the
ports 443, 8443 and 10000. From a machine outside the tailnet, check that
`https://coordinator.example.ts.net:8443/healthz` answers 404. Not yet verified with HIL Lab;
[webhooks from the internet](deploying.md#webhooks-from-the-internet) explains the setup and what
a webhook can do.

## When something goes wrong

**An agent drops for about 15 seconds whenever a Linux board boots.** On hosts that use
`systemd-networkd`, configuring the board's USB link can delete Tailscale's routing rules.
[A Linux board's USB network link](bench-guide.md#a-linux-boards-usb-network-link) has the fix.

**An SSH command in a script hangs.** The SSH rule above uses `check`, which now and then asks a
person to sign in again, and a script can't. Run the script from a tagged machine, with its own
rule that uses `accept`: Tailscale doesn't allow `check` for tagged sources.

**The name doesn't resolve, or the connection times out.** Run `tailscale status` on both
machines, then `tailscale ping coordinator`. If the ping works and HTTPS doesn't, look at the
access rules and `tailscale serve status`.

**Console timings look noisy.** When two machines can't connect directly, Tailscale relays their
traffic, which adds delay. `tailscale ping` says whether the path is direct, and `hil status`
shows each agent's round-trip time, jitter and loss. [Check the link](remote-access.md#check-the-link)
says when that affects a result.

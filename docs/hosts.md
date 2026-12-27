---
description: Choose how to manage the machines a lab runs on, and how the coordinator, bench hosts, laptops and CI reach each other.
---

# Hosts and the host network

HIL Lab runs on machines you provide: a coordinator, bench hosts and perhaps some workers. It
manages the boards and the tests. Installing those machines, keeping them patched and letting
them reach each other is up to you, with whatever tools you already use.

## Two choices

| Choice | What it covers | Ways to do it |
| --- | --- | --- |
| **Host management** | The operating system, packages, udev rules, HIL Lab itself and the services that run it | By hand, or with a tool such as [Ansible](ansible.md) or Balena |
| **Host network** | How the coordinator, bench hosts, workers, laptops and CI reach each other | A LAN or VLAN, a reverse proxy with a public name, or an overlay network such as [Tailscale](tailscale.md) or NetBird |

The two are independent: you can use Ansible on a plain LAN, or Tailscale on machines you set up
by hand. One machine with its boards plugged in needs neither.

HIL Lab doesn't call any of these tools, so they aren't [extensions](extending.md), and there's
nothing to name in `config.yaml`. [Platform support](platform-support.md#untested)
lists the ones that are untested.

## The host network and test networks

Two kinds of network meet in a lab:

- The **host network** connects the machines HIL Lab runs on. Agents, workers, `hil submit`
  (`hil` is an alias for `hillab`) and the dashboard use it.
- A **test network** is part of what a test exercises: a board's Ethernet, Wi-Fi or USB link, or
  the simulated `ip` medium between two nodes. It belongs to the station or the
  [plan](plan-format.md).

Keep them apart where you can. A board under test doesn't need to be on the host network, and
joining a bench host to an overlay network doesn't put its boards there. To reach a board's
network port from your laptop, [forward it through a lease](remote-access.md#reach-the-boards-network).

A bench host is often on both. If a board's link changes the host's routes, the agent can lose
the coordinator: see [a Linux board's USB network link](bench-guide.md#a-linux-boards-usb-network-link).

## What HIL Lab needs from the host network

Agents and workers connect out to the coordinator, so the coordinator is the only machine the
others must reach.

| From | To | For |
| --- | --- | --- |
| Agents and workers | The coordinator's API | Registering, and the WebSocket tunnel that carries everything else |
| Laptops and browsers | The coordinator's API | The dashboard, the report, `hil login` and leases |
| CI | The coordinator's API | `hil submit` |
| Your forge | `/hooks` on the coordinator | Webhooks, if you use them. Polling needs no inbound access |
| The coordinator | Your git remote | Fetching commits |

HIL Lab doesn't need inbound access to a bench host. You may want some for maintenance, such as
SSH.

The coordinator's API is plain HTTP on port 8470. If it crosses a network you don't control, put
HTTPS in front: [HTTPS and webhooks](deploying.md#https-and-webhooks) has the general setup, and
[Tailscale](tailscale.md) is one alternative.

A private network doesn't replace HIL Lab's own access control. Every caller still needs a
[token](operating.md#the-api-tokens-and-tls) or a [login](identity.md).

## What HIL Lab needs from host management

Whatever tool you use, it has to set up:

| Machine | Needs | Described in |
| --- | --- | --- |
| Coordinator | The container image or the system unit, `config.yaml`, backups | [Deploying a coordinator](deploying.md) |
| Bench host | HIL Lab, flash tools, udev rules, serial port access, the inventory, the agent's token and its service | [Building a bench](bench-guide.md), [remote stations](remote-agent.md) |
| Worker | HIL Lab, toolchains, a rootless container engine for untrusted code | [Workers](remote-agent.md#workers) |

Install the same HIL Lab version on all of them, and [upgrade them together](operating.md#upgrading).
The repository has service files for agents on Linux, macOS and Windows in
[`deploy/agent`](https://github.com/hillab-dev/hillab/tree/main/deploy/agent).

If the agent runs in a container, as it would on a container-based system such as Balena's, the
container needs the host's USB and serial devices, including ones that disappear and come back
when a board is power-cycled.

### Patching or rebooting a bench host

Restarting a host in the middle of a job makes the attempt `broken`. Take its stations out of
scheduling first:

1. Run `hil lab drain <station>` for each station on the host. A busy station finishes its job
   first.
2. When `hil lab list` shows them all `drained`, patch or reboot the host.
3. When `hil status` shows the agent again, run `hil lab requalify <station>` for each one. The
   station goes back to `ready` only if its canary passes, so a board that didn't survive the
   update gets no jobs. (`hil lab undrain` puts a station back without a check.)

[The Ansible playbook for this](ansible.md#update-a-host-thats-in-use) does the same steps, one
host at a time.

## Next

[Ansible](ansible.md) sets up and updates bench hosts. [Tailscale](tailscale.md) sets up a private
host network. [Security](security.md) covers who is
trusted with what.

---
description: HIL Lab doesn't need the cloud. If you want to use it, decide whether to run the coordinator, workers or both on your own VMs.
title: HIL Lab in the cloud
---

# HIL Lab in the cloud

HIL Lab doesn't need the cloud. Everything can run on your own machines, on your own network, and
[one computer with a board](desk-bench.md) is enough to start.

There is no hosted HIL Lab service to sign up for. These pages show how to run the same open-source software
on a VM that you rent and control.

Your boards stay on your bench, with an [agent](remote-agent.md) on the bench host. The other two parts of a
lab can run on cloud VMs:

* The **coordinator** queues the runs, decides where each job goes and keeps the results. CI, agents and
  people connect to it.
* **Workers** do the heavy work: they build the firmware and run simulations and test code.

## Which one do you need?

| Your situation | Put in the cloud |
| --- | --- |
| Your machines can reach each other and are fast enough | Nothing. [Run the coordinator on your own machine](deploying.md) |
| Your benches, CI and people are on different networks | [The coordinator](cloud-coordinator.md) |
| Builds or simulations are slow, or they slow down the coordinator or a bench host | [A worker](cloud-workers.md) |
| Both | Both, on separate VMs |

Set up the coordinator first, because a worker needs its address and a token from it. The coordinator can also
stay in your office, as long as the worker's VM can reach it.

A cloud coordinator set up from our file runs no jobs itself. Builds and test code need a worker, or a bench
agent started with `--builds` and `--runs`.

## How the VMs differ

| | Coordinator | Worker |
| --- | --- | --- |
| Size to start from | 1 CPU, 2 GB of memory | 4 CPUs, 8 GB of memory, 100 GB of disk |
| Open to the internet | Ports 80 and 443 | Nothing |
| When it's off | No runs start, and nobody can see the results | Its jobs wait for another worker |
| Backups | [Every day](cloud-coordinator.md#backups) | None needed |
| Setup file | `coordinator-cloud-init.yaml` | `worker-cloud-init.yaml` |

You also need SSH to each VM, from your own address only. Both pages have commands for DigitalOcean, AWS,
Google Cloud, Azure and Hetzner. The files are in
[`deploy/cloud`](https://github.com/hillab-dev/hillab/tree/main/deploy/cloud).

## Changing provider or leaving the cloud

HIL Lab uses no provider's own services, only an Ubuntu VM. The setup files are the same for every provider.
What differs is how you create the VM, its firewall and its address.

To move a coordinator, [take a backup and restore it](cloud-coordinator.md#backups) on the new machine, which
can be one of your own. The backup has your results, configuration and tokens. Add `--with-artifacts` if you
want the build outputs too, and copy `hillab.env` yourself. If you use your own domain, point it at the new
machine, and agents and CI keep the same address.

A worker has nothing to move. Create a new one and delete the old one.

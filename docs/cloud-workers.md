---
description: Run HIL Lab workers on cloud VMs, with a size and configuration for Zephyr, ESP-IDF and Yocto builds, simulations and tests on boards.
---

# Workers in the cloud

A [worker](remote-agent.md#workers) runs builds, simulations and test code for a coordinator. It needs no
boards, and it dials out, so it needs no inbound port either. The coordinator can be
[in the cloud](cloud-coordinator.md) too, or anywhere else the VM can reach.

One file sets up a worker for Zephyr builds and simulated tests:
[`deploy/cloud/worker-cloud-init.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/cloud/worker-cloud-init.yaml).
For [other kinds of work](#other-work), you change a few lines. Parts of this setup are
[untested](platform-support.md#untested).

## Choose a size {#sizing}

| The worker's jobs | CPUs | Memory | Disk |
| --- | --- | --- | --- |
| Test code for boards only (`--runs tests`) | 2 | 4 GB | 40 GB |
| Zephyr or ESP-IDF builds, and simulations | 4 | 8 GB | 100 GB |
| The same, two builds at a time | 8 | 16 GB | 160 GB |
| Yocto builds | 16 | 32 GB | 300 GB |

Start there, and change the size once you've seen your own builds run:

* **CPU:** a build uses every core, so more cores make it faster. Test code for boards mostly waits for the
  board.
* **Memory:** count the builds and simulations that run at the same moment. A small Zephyr app needs far less
  than 8 GB. Large C++ apps and link-time optimization need more.
* **Disk:** the worker keeps a workspace for each Zephyr or ESP-IDF version your plans name, plus the SDKs. A
  full Zephyr workspace takes about 10 GB, and less if you
  [list only the projects you use](#prepare-your-plans). When less than 20 GB is free, the worker deletes the
  workspaces it hasn't used for longest. If that isn't enough, it can't prepare new ones. You can change the
  limit with [`environments.min_free_gb`](config-format.md#environments).
* **Yocto:** the Yocto Project
  [asks for](https://docs.yoctoproject.org/ref-manual/system-requirements.html) 140 GB of free disk for one
  basic image, and more for several.

Choose x86-64. BabbleSim and the 32-bit `native_sim` don't run on Arm. For those tests the coordinator has to
be x86-64 Linux too, because it checks them against its own system before a run starts.

If the worker runs test code for boards, pick a region near the coordinator. The board's console and every
command to it pass through there.

## Create the VM

Download the file and put your coordinator's name in it, here and below in place of `ci.acme.example`:

```sh
curl -fsSLO https://raw.githubusercontent.com/hillab-dev/hillab/main/deploy/cloud/worker-cloud-init.yaml
sed -i.bak 's/ci\.example\.com/ci.acme.example/' worker-cloud-init.yaml
```

Then create an Ubuntu 24.04 VM with it. These commands make one with 4 CPUs and at least 8 GB of memory.
Only SSH from your own address can reach it: put that address in place of `203.0.113.7`. The commands expect
your SSH key in the account, as [the coordinator's steps](cloud-coordinator.md) set it up.

=== "DigitalOcean"

    ```sh
    doctl compute droplet create hillab-worker --image ubuntu-24-04-x64 --size s-4vcpu-8gb \
      --region nyc3 --ssh-keys KEY_ID --user-data-file worker-cloud-init.yaml --wait
    doctl compute firewall create --name hillab-worker --droplet-ids DROPLET_ID \
      --inbound-rules "protocol:tcp,ports:22,address:203.0.113.7/32" \
      --outbound-rules "protocol:tcp,ports:all,address:0.0.0.0/0 protocol:udp,ports:all,address:0.0.0.0/0"
    ```

    `doctl compute ssh-key list` shows the `KEY_ID`, and the first command prints the `DROPLET_ID`.

=== "AWS"

    ```sh
    aws ec2 create-security-group --group-name hillab-worker --description "HIL Lab worker"
    aws ec2 authorize-security-group-ingress --group-name hillab-worker --protocol tcp --port 22 --cidr 203.0.113.7/32
    aws ec2 run-instances --instance-type c7i-flex.xlarge --key-name hillab --security-groups hillab-worker \
      --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
      --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=100,VolumeType=gp3}' \
      --user-data file://worker-cloud-init.yaml
    ```

    Log in as `ubuntu`.

=== "Google Cloud"

    ```sh
    gcloud compute instances create hillab-worker --zone us-central1-a --machine-type e2-standard-4 \
      --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
      --boot-disk-size 100GB --no-service-account --no-scopes \
      --metadata-from-file user-data=worker-cloud-init.yaml
    ```

    `--no-service-account` keeps the jobs on the VM from using your project's credentials. SSH is open to
    the addresses that the `default` network's `default-allow-ssh` rule allows. Log in with
    `gcloud compute ssh hillab-worker --zone us-central1-a`.

=== "Azure"

    ```sh
    az group create --name hillab-worker --location eastus
    az network nsg create --resource-group hillab-worker --name hillab-worker
    az network nsg rule create --resource-group hillab-worker --nsg-name hillab-worker --name ssh \
      --priority 100 --protocol Tcp --destination-port-ranges 22 --source-address-prefixes 203.0.113.7/32
    az vm create --resource-group hillab-worker --name hillab-worker --size Standard_D4als_v6 \
      --image Ubuntu2404 --admin-username azureuser --ssh-key-values ~/.ssh/id_ed25519.pub \
      --nsg hillab-worker --public-ip-sku Standard --os-disk-size-gb 100 --custom-data worker-cloud-init.yaml
    ```

    Log in as `azureuser`.

=== "Hetzner"

    ```sh
    hcloud firewall create --name hillab-worker
    hcloud firewall add-rule hillab-worker --direction in --protocol tcp --port 22 --source-ips 203.0.113.7/32
    hcloud server create --name hillab-worker --type cpx32 --location nbg1 --image ubuntu-24.04 \
      --ssh-key hillab --firewall hillab-worker --user-data-from-file worker-cloud-init.yaml
    ```

For a larger size, a new account may have to ask for more quota.

Your repos' code runs on this VM. Don't give the VM a cloud role or credentials that the code shouldn't have.

## Connect it

On the coordinator, make a token for the worker (`hil` is an alias for `hillab`):

```sh
hil token create cloud1 --scope agent         # the secret is printed once
```

If the coordinator runs in a container, run the command there, as
[Coordinator in the cloud](cloud-coordinator.md#connect-a-bench-and-ci) does. To limit whose jobs the worker takes, add `--project` or `--lab`
([restricted tokens](labs.md#who-may-use-a-lab)).

Log in to the VM, wait for the first boot to finish, and give the worker its token. `hillab-join` asks for
it, so it stays out of your shell history:

```sh
cloud-init status --wait
sudo hillab-join
```

Then run `hil status` on the coordinator. It lists the worker as `ok`, under the VM's host name. If it
isn't there, `journalctl -u hillab-worker` on the VM says why.

## Prepare your plans

A new VM has no Zephyr on it. The worker downloads the version that your plan names, so name one:

```yaml
defaults:
  zephyr: v4.5.0
```

If the plan names no version, or only a `toolchain`, its builds end `broken` on a new worker.

A [Twister](zephyr.md#twister-and-ztest) test also needs that Zephyr workspace, and gets it from a build. Give
the test a `build:` with the same target. One of the test apps will do:

```yaml
builds:
  - id: unit-host
    source: tests/unit/checksum
    targets: [native_sim/native/64]

tests:
  - id: unit
    runner: twister
    build: unit-host
    args: ["-T", tests/unit]
    variants:
      host: { provider: native_sim, target: native_sim/native/64 }
```

`hil check` warns that Twister uses the build only for ordering. Keep it anyway: on a worker, it also tells
Twister which workspace to use.

The first build with each version downloads Zephyr's repositories and the SDK, so it takes much longer than
later ones. The download doesn't count towards the build's `timeout`.

To download less and save disk, list only the Zephyr projects that your builds use:

```yaml
defaults:
  zephyr: { version: v4.5.0, projects: [hal_nordic, cmsis_6] }
```

Without `projects`, the worker downloads every module in Zephyr's manifest. Include the HAL of each chip you
build for and any library your app uses, because a build that needs a project you left out fails.

## Run more jobs at once

Two settings limit this, and both default to one build at a time:

| Setting | Where | Limits |
| --- | --- | --- |
| [`workers`](config-format.md#workers) | The coordinator's `config.yaml` | Jobs of each kind that one run starts at once, on all workers together |
| [`builds.at_once`](config-format.md#builds) | The worker's `config.yaml` | Builds on this worker, from all runs |

If you add a second worker, raise `workers.build` on the coordinator too. Otherwise each run still builds one
thing at a time. For two workers that each do one build at a time:

```yaml
# the coordinator's config.yaml
workers: { build: 2, host: 4, emulated: 4 }
```

`host` and `emulated` count simulated tests. Tests on boards have no such limit: they wait for a board.

Raising `builds.at_once` helps less than adding a worker, because two builds on one VM share its cores. It's
worth it if your builds spend much of their time in steps that use one core.

A few larger workers download less than many small ones, because each keeps its own workspaces. A run's
simulations also stay on the worker that built them.

## Other kinds of work {#other-work}

Change `/var/lib/hillab/config.yaml` on the VM, then run `sudo systemctl restart hillab-worker`. To have it
on new VMs, change the same part of `worker-cloud-init.yaml`.

### Tests on boards

```yaml
agent:
  runs: [sims, tests]
```

A [cloud coordinator](cloud-coordinator.md) runs no test code. If none of your bench agents take it either
(`--runs tests`), turn it on here, or tests on boards end `broken`.

The worker runs the pytest and test kit code, and reaches the boards through the coordinator. Install whatever
that code imports or calls on the VM. If your tests time the console, read about
[console timing across the network](remote-agent.md#console-timing-across-the-network).

### ESP-IDF builds

```yaml
agent:
  builds: [zephyr, esp-idf]
```

ESP-IDF needs a few more packages:

```sh
sudo apt-get install -y flex bison libffi-dev libssl-dev libusb-1.0-0
```

Name the version in the plan, such as `esp-idf: v6.1`, and the worker installs it.

### Yocto builds

Give Yocto a VM of its own. A build runs in a container, so the worker needs Docker:

```sh
sudo apt-get install -y docker.io
sudo usermod -aG docker hillab
```

```yaml
agent:
  builds: [yocto]
builds:
  cpus: 14
  memory: 28g
```

These limits are for a VM with 16 CPUs and 32 GB, and leave some of it for the system. The first build takes
hours. Later ones are much shorter, because they reuse what's in `/var/lib/hillab`, so keep the disk when you
stop the VM. [Yocto and embedded Linux](linux-boards.md) has the rest.

!!! warning
    Anyone in the `docker` group can become root on the VM, and that includes the code in your builds.

### Pull requests from forks

Code from a fork runs only on a worker with [a sandbox](remote-agent.md#the-sandbox). Use a separate VM for
that worker.

## Upgrade, stop and remove

When you upgrade the coordinator, upgrade the worker to the same version:

```sh
sudo /opt/hillab/bin/pip install "hillab==VERSION"
sudo systemctl restart hillab-worker
```

The VM has its own `west` in `/opt/west`, with the Python modules that one Zephyr release needs. If a later
Zephyr needs others, install its `scripts/requirements.txt` with `sudo /opt/west/bin/pip install -r`.

You can stop the VM while no jobs are running. The worker reconnects when the VM starts again. You still pay
for the disk, and DigitalOcean and Hetzner charge the full price for a stopped VM. If a coordinator that runs
no jobs itself has no worker connected, a job waits for `execution.wait` and then ends `broken`
(`no_worker`).

You don't need to back up a worker. Results go to the coordinator, and the worker can download or build the
rest again. To remove one, delete the VM and its firewall, then revoke its token on the coordinator with
`hil token revoke cloud1`.

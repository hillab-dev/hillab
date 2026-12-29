---
description: Run a HIL Lab coordinator on a cloud VM, on DigitalOcean, AWS, Google Cloud, Azure or Hetzner, from one cloud-init file.
---

# Coordinator in the cloud

Put the coordinator on a small cloud VM when your benches, workers and CI are on different networks.
Agents and workers dial out to it, so no bench needs an inbound port. For a VM that runs builds and
simulations, see [Workers in the cloud](cloud-workers.md).

One file sets up the VM:
[`deploy/cloud/coordinator-cloud-init.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/cloud/coordinator-cloud-init.yaml).
On its first boot, Ubuntu installs Docker and starts the coordinator, PostgreSQL and Caddy from
[`deploy/compose.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/compose.yaml), and
Caddy gets the TLS certificate. The steps below are for DigitalOcean, which takes the fewest. The same
file works on [other clouds](#other-clouds).

It has to be a VM, because the coordinator keeps its records on a local disk, runs all the time and
holds WebSockets open. Services that run containers without a persistent disk, such as DigitalOcean's
App Platform, don't fit.

## What you need

* A domain name where you can add a DNS record. To try it out, you can
  [do without one](#without-a-domain).
* An account at a cloud provider, with your SSH key in it.
* A browser for DigitalOcean's web console, or the provider's command-line tool, logged in. For
  DigitalOcean that's [`doctl`](https://docs.digitalocean.com/reference/doctl/how-to/install/),
  with an API token that can write: a read-only one gets `403 Forbidden`.
* Somewhere for jobs to run: a bench host with an [agent](remote-agent.md#set-up-an-agent), and a
  [worker](cloud-workers.md) for builds and test code. The coordinator runs no jobs itself.

!!! warning "The API is on the internet"
    Agents and CI reach this coordinator over the internet, so its whole API is public, and only
    tokens and logins protect it. Read
    [what a caller without a credential can reach](deploying.md#exposing-the-whole-api) first.

## Create the VM on DigitalOcean

Download the file and put your own name in it, here and below in place of `ci.acme.example`:

```sh
curl -fsSLO https://raw.githubusercontent.com/hillab-dev/hillab/main/deploy/cloud/coordinator-cloud-init.yaml
sed -i.bak 's/ci\.example\.com/ci.acme.example/' coordinator-cloud-init.yaml
```

Or replace every `ci.example.com` in an editor. Don't add secrets to the file, because anything that
runs on the VM can read its user data.

Then create the VM, its firewall and the DNS record. 2 GB of memory holds the coordinator and
PostgreSQL for a small lab, and [How big a machine](deploying.md#sizing) covers larger ones. Use
the provider's firewall rather than `ufw` on the VM: ports that Docker publishes bypass `ufw`.

=== "In the browser"

    1. Open [Create Droplet](https://cloud.digitalocean.com/droplets/new) and choose:

        | Section | Choose |
        | --- | --- |
        | **Choose an image** | Ubuntu, version 24.04 (LTS) x64 |
        | **Choose configuration type** | **Bundled**, then **Basic** and a plan with 2 GB of memory. If there is none, try another region |
        | **Authentication** | **SSH Keys**, and tick your key. **Add SSH Key** adds a new one, which you then tick too |
        | **Additional Options** | Turn on **Startup scripts** and paste the whole of your `coordinator-cloud-init.yaml`, from its first line, `#cloud-config` |
        | **Give your Droplet a name** | `hillab` |

        Check the pasted file before you select **Create Droplet**: it can't be changed afterwards.

    2. Open [Create a firewall](https://cloud.digitalocean.com/networking/firewalls/new). It
       starts with an SSH rule for everyone: edit it, and replace its sources with the address you use
       SSH from. Add inbound rules for HTTP (port 80) and HTTPS (port 443), and leave their sources and
       the outbound rules as they are. Under **Apply to Droplets**, pick `hillab`. Give the firewall a
       name, such as `hillab`.

    3. Add a DNS `A` record for your name with the Droplet's IPv4 address. If the domain's DNS is at
       DigitalOcean, open the domain under
       [Domains](https://cloud.digitalocean.com/networking/domains), select **Create a record**, and
       fill in `ci` as the **Hostname** and the Droplet under **Will direct to**.

=== "doctl"

    1. Create the firewall first, so the VM is never without one. It applies to every VM with the tag
       `hillab`. Replace `203.0.113.7` with the address you use SSH from:

        ```sh
        doctl compute tag create hillab
        doctl compute firewall create --name hillab --tag-names hillab \
          --inbound-rules "protocol:tcp,ports:22,address:203.0.113.7/32 protocol:tcp,ports:80,address:0.0.0.0/0 protocol:tcp,ports:443,address:0.0.0.0/0" \
          --outbound-rules "protocol:tcp,ports:all,address:0.0.0.0/0 protocol:udp,ports:all,address:0.0.0.0/0 protocol:icmp,address:0.0.0.0/0"
        ```

    2. Create the VM. `doctl compute ssh-key list` and `doctl compute region list` show what to put in
       for the key and the region. If the account has no key, add yours with
       `doctl compute ssh-key import my-key --public-key-file ~/.ssh/id_ed25519.pub`:

        ```sh
        doctl compute droplet create hillab --tag-name hillab \
          --image ubuntu-24-04-x64 --size s-1vcpu-2gb --region nyc1 \
          --ssh-keys YOUR_KEY_ID --user-data-file coordinator-cloud-init.yaml \
          --wait --format Name,PublicIPv4
        ```

        Not every region has every size. If it says `Size is not available in this region`,
        `doctl compute size list -o json` lists the regions of each size.

    3. Add a DNS `A` record for your name with the address that the last command printed. If the domain's
       DNS is at DigitalOcean:

        ```sh
        doctl compute domain records create acme.example \
          --record-type A --record-name ci --record-data VM_ADDRESS
        ```

Then [check it](#check-that-its-up).

## Other clouds

The file works on any cloud that offers Ubuntu 24.04 and takes cloud-init user data. Edit it
as above, create the VM with one of these, then add the DNS record.

=== "AWS"

    ```sh
    aws ec2 import-key-pair --key-name hillab --public-key-material fileb://~/.ssh/id_ed25519.pub
    aws ec2 create-security-group --group-name hillab --description "HIL Lab coordinator"
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 22 --cidr 203.0.113.7/32
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 80 --cidr 0.0.0.0/0
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 443 --cidr 0.0.0.0/0
    aws ec2 run-instances --instance-type t3.small --key-name hillab --security-groups hillab \
      --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
      --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40,VolumeType=gp3}' \
      --user-data file://coordinator-cloud-init.yaml
    ```

    These commands use the default VPC of the region that `aws configure get region` shows. The
    instance's public address changes when you stop and start it, so give it an
    [Elastic IP](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/elastic-ip-addresses-eip.html).
    Use the `InstanceId` and `AllocationId` that the commands print:

    ```sh
    aws ec2 allocate-address
    aws ec2 wait instance-running --instance-ids INSTANCE_ID
    aws ec2 associate-address --instance-id INSTANCE_ID --allocation-id ALLOCATION_ID
    ```

    Add the DNS record with the `PublicIp` from the first of these. Log in as `ubuntu`, not `root`.

=== "Google Cloud"

    ```sh
    gcloud services enable compute.googleapis.com
    gcloud compute addresses create hillab --region us-central1
    gcloud compute firewall-rules create hillab-web --allow tcp:80,tcp:443 --target-tags hillab
    gcloud compute instances create hillab --zone us-central1-a --machine-type e2-small \
      --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
      --boot-disk-size 40GB --address hillab --tags hillab \
      --metadata-from-file user-data=coordinator-cloud-init.yaml
    ```

    These commands use the project that `gcloud config set project` chose, which needs a billing
    account. The `default` network already lets SSH in from anywhere. To narrow that, change its
    `default-allow-ssh` rule, which applies to every VM on the network. Log in with
    `gcloud compute ssh hillab --zone us-central1-a`.

=== "Azure"

    ```sh
    az group create --name hillab --location eastus
    az network nsg create --resource-group hillab --name hillab
    az network nsg rule create --resource-group hillab --nsg-name hillab --name ssh --priority 100 \
      --protocol Tcp --destination-port-ranges 22 --source-address-prefixes 203.0.113.7/32
    az network nsg rule create --resource-group hillab --nsg-name hillab --name web --priority 110 \
      --protocol Tcp --destination-port-ranges 80 443
    az vm create --resource-group hillab --name hillab --size Standard_D2als_v6 --image Ubuntu2404 \
      --admin-username azureuser --ssh-key-values ~/.ssh/id_ed25519.pub --nsg hillab \
      --public-ip-sku Standard --os-disk-size-gb 40 --custom-data coordinator-cloud-init.yaml
    ```

    The last command prints the VM's `publicIpAddress`, for the DNS record. Log in as
    `azureuser`, not `root`.

    `Standard_B2als_v2` costs less, but a new subscription may have no quota for it. `az vm create` then
    fails with `QuotaExceeded`, sometimes inside a long traceback. `az vm list-usage --location eastus
    --output table` shows your quota for each family of sizes. Any x64 size with 2 GB of memory or more
    will do.

=== "Hetzner"

    ```sh
    hcloud ssh-key create --name hillab --public-key-from-file ~/.ssh/id_ed25519.pub
    hcloud firewall create --name hillab
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 22 --source-ips 203.0.113.7/32
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 80 --source-ips 0.0.0.0/0
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 443 --source-ips 0.0.0.0/0
    hcloud server create --name hillab --type cpx12 --location nbg1 --image ubuntu-24.04 \
      --ssh-key hillab --firewall hillab --user-data-from-file coordinator-cloud-init.yaml
    ```

    `hcloud` needs an API token with **Read & Write** permission, from **Security**, **API tokens** in
    your project. `hcloud context create hillab` asks for it. `hcloud server-type list` shows the other
    types: pick one with 2 GB of memory or more. An Arm one works too, unless you run BabbleSim or 32-bit
    `native_sim` tests: the coordinator refuses those on Arm, even if a worker could run them. Types can be out
    of stock in a location, and `hcloud server-type describe cpx12` shows where one is available.

The rest of this page logs in as `root`. Where the VM gives you another user, run `sudo -i` after you
log in.

## Without a domain

HTTPS needs a name, but for a trial it doesn't have to be yours. [sslip.io](https://sslip.io) is a public
service that turns an address into a name: `203-0-113-9.sslip.io` points at `203.0.113.9`. You know
the address once the VM exists, so create the VM with `ci.example.com` left in the file and skip the DNS
record. When `cloud-init status --wait` says `done`, set the name on the VM, with its own address:

```sh
cd /srv/hillab
sed -i 's/ci\.example\.com/203-0-113-9.sslip.io/' Caddyfile config.yaml
./apply
docker compose restart caddy
```

Use that name in place of `ci.acme.example` below. For a coordinator that you keep, use your own domain:
this name depends on somebody else's service and changes with the VM's address.

## Check that it's up

The first boot takes a few minutes. Wait for it to finish, then look at the three containers:

```sh
ssh root@ci.acme.example
cloud-init status --wait
cd /srv/hillab && docker compose ps
```

`docker compose ps` shows `hillab` and `postgres` as `healthy`. Then, from your own machine:

```sh
curl https://ci.acme.example/readyz      # {"ready":true,"failing":[]}
```

| What you see | What to do |
| --- | --- |
| `cloud-init status` says `error` | Read `/var/log/cloud-init-output.log`, then run `/srv/hillab/apply` to try again |
| `docker compose ps` says `hillab` is `Restarting` | `docker compose logs hillab` has the reason, such as a mistake in `config.yaml`. Fix it and run `/srv/hillab/apply` |
| `curl` can't find the host | The DNS record isn't visible to you yet |
| `curl` reports a TLS error | Caddy has no certificate. It needs the DNS record and port 80 or 443 open to everyone. It keeps trying, with longer and longer waits, so once DNS is right, run `docker compose restart caddy`. `docker compose logs caddy` has the reason |

## Connect a bench and CI

`hil` (an alias for `hillab`) runs inside the coordinator's container. Make a token for each bench
host, on the VM:

```sh
cd /srv/hillab
docker compose exec hillab hil token create bench1 --scope agent    # printed once
```

On the bench host, start the agent with it. `--builds` and `--runs` make it take builds and test
code too, if you have no separate worker:

```sh
export HILLAB_AGENT_TOKEN=...
hil agent -i lab/ --coordinator https://ci.acme.example --runs tests --builds zephyr
```

`docker compose exec hillab hil status` lists it as `ok`. To keep it running, make it
[a service](desk-bench.md#keep-it-running). [Your bench in CI](bench-in-ci.md#add-the-ci-step) has
the CI job and its token.

## Change the configuration

The VM's files are in `/srv/hillab`:

| File | What it holds |
| --- | --- |
| `config.yaml` | The coordinator's [configuration](config-format.md), such as `repos` and `auth` |
| `hillab.env` | Secrets that `config.yaml` names as `env:NAME`, one `NAME=value` a line |
| `Caddyfile` | The public name |
| `compose.override.yaml` | The coordinator's version |

After you edit `Caddyfile`, run `docker compose restart caddy`. After you edit any of the others, run
`/srv/hillab/apply`. It copies `config.yaml` into the coordinator's volume and restarts the
coordinator, which waits for running jobs to finish their teardown.

To let people [log in](identity.md#set-up-login), use `https://ci.acme.example` as
`auth.public_url`.

To upgrade, [take a backup](#backups), change the image's tag in `compose.override.yaml`, and run
`/srv/hillab/apply`. Upgrade the agents and workers at the same time.

## Backups

Pull backups to another machine, so you still have them if you lose the VM:

```sh
ssh root@ci.acme.example \
  'cd /srv/hillab && docker compose exec -T hillab hil backup -o -' > hl-$(date +%F).tgz
```

A backup contains [secrets](storage.md#backups), so keep it on an encrypted disk or encrypt the file. For
example, with [`age`](https://age-encryption.org), replace the end of the command with
`| age -r age1... > hl-$(date +%F).tgz.age`.

If you don't log in as `root`, put `sudo sh -c "..."` around the remote command. Run the backup every
day from a machine that stays on. It leaves out PostgreSQL, because a restore
[rebuilds the index](storage.md#restore). It leaves out `hillab.env` too, so keep your own copy.

To restore, create a new VM from the same `coordinator-cloud-init.yaml`. Copy your `hillab.env` to `/srv/hillab/`
and the backup, decrypted if you encrypted it, to `/root/hl.tgz`, then run this on the VM. `--force` replaces the new
coordinator's empty home and index:

```sh
cd /srv/hillab
docker compose stop hillab
docker compose run --rm -T hillab restore --force - < /root/hl.tgz
docker compose cp hillab:/var/lib/hillab/config.yaml config.yaml    # the restored configuration
```

[Check who has access](storage.md#check-who-has-access) in the list it prints. Then run
`/srv/hillab/apply` to start the coordinator, point the DNS record at the new VM, and delete the
backup from it.

## Remove it

Deleting the VM deletes the coordinator and all its records, so take a backup first if you want
them. On DigitalOcean, open the Droplet in the browser and select **Actions**, **Destroy**, then delete
the firewall under **Networking**, **Firewalls**. Or use `doctl`:

```sh
doctl compute droplet delete hillab
doctl compute firewall list      # then: doctl compute firewall delete ID
```

On AWS and Google Cloud, release the reserved address as well, or you keep paying for it. On Azure,
`az group delete --name hillab` deletes the VM and everything else in its resource group.

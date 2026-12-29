---
description: Run a HIL Lab coordinator on a cloud VM, on DigitalOcean, Hetzner, AWS or Google Cloud, from one cloud-init file.
---

# Deploying to the cloud

Put the coordinator on a small cloud VM when your benches, workers and CI are on different networks.
Agents and workers dial out to it, so no bench needs an inbound port.

One file sets up the VM:
[`deploy/cloud/cloud-init.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/cloud/cloud-init.yaml).
On its first boot, Ubuntu installs Docker and starts the coordinator, PostgreSQL and Caddy from
[`deploy/compose.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/compose.yaml). Caddy
gets the certificate. The steps below use DigitalOcean, which needs the fewest, and the same file
works on [other clouds](#other-clouds).

The coordinator needs a VM. It keeps its records on a local disk, runs all the time and holds
WebSockets open, so services that run containers without a persistent disk, such as DigitalOcean's App
Platform, don't fit.

## What you need

* A domain name where you can add a DNS record.
* An account at a cloud provider, with your SSH key in it.
* A browser for DigitalOcean's web console, or the provider's command-line tool, logged in. For
  DigitalOcean that's [`doctl`](https://docs.digitalocean.com/reference/doctl/how-to/install/),
  with an API token that can write: a read-only one gets `403 Forbidden`.
* Somewhere for jobs to run: a bench host with an [agent](remote-agent.md#set-up-an-agent), and a
  [worker](remote-agent.md#workers) for builds and test code. The coordinator runs no jobs itself.

!!! warning "The API is on the internet"
    Agents and CI reach this coordinator over the internet, so its whole API is public, and only
    tokens and logins protect it. Read
    [what a caller without a credential can reach](deploying.md#exposing-the-whole-api) first.

## Create the VM on DigitalOcean

Download the file and put your own name in it, here and below in place of `ci.acme.example`:

```sh
curl -fsSLO https://raw.githubusercontent.com/hillab-dev/hillab/main/deploy/cloud/cloud-init.yaml
sed -i.bak 's/ci\.example\.com/ci.acme.example/' cloud-init.yaml
```

An editor does as well: replace every `ci.example.com`. Don't add secrets to the file. Anything that
runs on the VM can read its user data.

Then create the VM, its firewall and the DNS record. 2 GB of memory holds the coordinator and
PostgreSQL for a small lab, and [How big a machine](deploying.md#sizing) covers larger ones. Use
the provider's firewall rather than `ufw` on the VM: ports that Docker publishes bypass `ufw`.

=== "In the browser"

    1. Open [Create Droplet](https://cloud.digitalocean.com/droplets/new) and choose:

        | Section | Choose |
        | --- | --- |
        | **Choose an image** | Ubuntu, version 24.04 (LTS) x64 |
        | **Choose a Droplet Plan** | A shared CPU plan with 2 GB of memory. If there is none, try another region |
        | **Choose an Authentication Method** | **SSH Keys**, and your key. **Add SSH Key** adds a new one |
        | **Additional Options** | Turn on **Startup scripts** and paste the whole of your `cloud-init.yaml`, from its first line, `#cloud-config` |
        | **Finalize Details** | `hillab` as the hostname |

        Check the pasted file before you select **Create Droplet**: it can't be changed afterwards.

    2. Open [Create a firewall](https://cloud.digitalocean.com/networking/firewalls/new). Limit the
       SSH rule it starts with to the address you use SSH from, and add inbound rules for HTTP (port
       80) and HTTPS (port 443) from anywhere. Leave the outbound rules as they are. Under **Apply to
       Droplets**, pick `hillab`.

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
          --ssh-keys YOUR_KEY_ID --user-data-file cloud-init.yaml \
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

=== "Hetzner"

    ```sh
    hcloud firewall create --name hillab
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 22 --source-ips 203.0.113.7/32
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 80 --source-ips 0.0.0.0/0
    hcloud firewall add-rule hillab --direction in --protocol tcp --port 443 --source-ips 0.0.0.0/0
    hcloud server create --name hillab --type SERVER_TYPE --image ubuntu-24.04 \
      --ssh-key YOUR_KEY --firewall hillab --user-data-from-file cloud-init.yaml
    ```

    `hcloud server-type list` shows the types. Pick one with 2 GB of memory or more. Arm types
    work too.

=== "AWS"

    ```sh
    aws ec2 create-security-group --group-name hillab --description "HIL Lab coordinator"
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 22 --cidr 203.0.113.7/32
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 80 --cidr 0.0.0.0/0
    aws ec2 authorize-security-group-ingress --group-name hillab --protocol tcp --port 443 --cidr 0.0.0.0/0
    aws ec2 run-instances --instance-type t3.small --key-name YOUR_KEY --security-groups hillab \
      --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
      --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40,VolumeType=gp3}' \
      --user-data file://cloud-init.yaml
    ```

    These commands use the region's default VPC. The instance's public address changes when you stop
    and start it, so give it an
    [Elastic IP](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/elastic-ip-addresses-eip.html)
    before you add the DNS record. Log in as `ubuntu`, not `root`.

=== "Google Cloud"

    ```sh
    gcloud compute addresses create hillab --region us-central1
    gcloud compute firewall-rules create hillab-web --allow tcp:80,tcp:443 --target-tags hillab
    gcloud compute instances create hillab --zone us-central1-a --machine-type e2-small \
      --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
      --boot-disk-size 40GB --address hillab --tags hillab \
      --metadata-from-file user-data=cloud-init.yaml
    ```

    The `default` network already lets SSH in from anywhere. To narrow that, change its
    `default-allow-ssh` rule, which applies to every VM on the network. Log in with
    `gcloud compute ssh hillab --zone us-central1-a`.

The rest of this page logs in as `root`. Where the VM gives you another user, run `sudo -i` after you
log in.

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
`/srv/hillab/apply`. It copies `config.yaml` into
the coordinator's volume and restarts the coordinator, which waits for running jobs to finish their
teardown.

To let people [log in](identity.md#set-up-login), use `https://ci.acme.example` as
`auth.public_url`.

To upgrade, [take a backup](#backups), change the image's tag in `compose.override.yaml`, and run
`/srv/hillab/apply`. Upgrade the agents and workers at the same time.

## Backups

Pull a backup to another machine, so that losing the VM doesn't lose it. It contains
[secrets](storage.md#backups), so this encrypts it with `age`:

```sh
ssh root@ci.acme.example \
  'cd /srv/hillab && docker compose exec -T hillab hil backup -o -' |
  age -r age1... > hl-$(date +%F).tgz.age
```

Where you don't log in as `root`, use `sudo sh -c "..."` around the remote command. Run it every day
from a machine that stays on. It leaves out PostgreSQL, because a restore
[rebuilds the index](storage.md#restore). Keep a copy of `hillab.env` too: it isn't in the backup.

To restore, create a new VM from the same `cloud-init.yaml`. Copy your `hillab.env` to `/srv/hillab/`
and the decrypted backup to `/root/hl.tgz`, then run this on the VM. `--force` replaces the new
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
them. On DigitalOcean:

```sh
doctl compute droplet delete hillab
doctl compute firewall list      # then: doctl compute firewall delete ID
```

On AWS and Google Cloud, release the reserved address as well, or you keep paying for it.

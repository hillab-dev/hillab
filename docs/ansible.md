---
description: Set up and maintain bench hosts with Ansible, using the example playbooks, so a host can be rebuilt and several stay the same.
---

# Using Ansible

[Ansible](https://docs.ansible.com/) sets machines up from files that say what should be on them.
For a lab, that means a bench host you can rebuild, and several that stay the same. It's one way to
do [host management](hosts.md). HIL Lab never calls it, and a lab with one or two hosts does fine
without it.

Two example playbooks are in
[`examples/ansible`](https://github.com/hillab-dev/hillab/tree/main/examples/ansible):

| Playbook | What it does |
| --- | --- |
| `bench.yml` | Sets up a bench host: packages, serial port access, udev rules, HIL Lab, the station files and the agent's service |
| `maintain.yml` | Updates a host that's in use: drains its stations, updates and reboots it, and puts each station back once its canary passes |

They use only what comes with Ansible itself, for bench hosts running Ubuntu or Debian. The
coordinator isn't included: [set it up](deploying.md) first. On a Raspberry Pi, the playbooks are
[untested](platform-support.md#untested).

For what comes before `bench.yml` on a single-board computer, writing its SD card and setting up its
operating system with Ansible, see the
[Ansible demo](https://github.com/hillab-dev/hillab-demo-ansible).

## Before you start

You need:

- A coordinator the bench hosts can reach, and a way to run `hil` commands on it over SSH (`hil` is
  an alias for `hillab`).
- SSH access to each bench host, as the user the agent will run as. That user needs `sudo`.
- [Ansible](https://docs.ansible.com/projects/ansible/latest/installation_guide/index.html) on your
  own machine, and a copy of the HIL Lab repository. The playbooks install the service file from
  its `deploy/agent` directory.

## Describe your hosts

In `examples/ansible`, copy `inventory.example.yml` to `inventory.yml` and change it for your lab:

```yaml title="examples/ansible/inventory.example.yml"
--8<-- "examples/ansible/inventory.example.yml"
```

The names under `bench` become the agents' names. Put each host's station files, and the canary
images they name, in its `hillab_lab_dir`. They use the usual
[inventory format](inventory-format.md), which is separate from Ansible's inventory.

`hillab_version` must match the coordinator's version.

### Add the agents' tokens

Each host needs an `agent`-scope token. On the coordinator, make one per host:

```sh
hil token create bench1 --scope agent         # the secret is printed once
```

Keep the tokens in an encrypted file. This opens an editor:

```sh
mkdir -p group_vars/bench
ansible-vault create group_vars/bench/vault.yml
```

```yaml
vault_hillab_agent_tokens:
  bench1: hlt_...
```

On the host, the token ends up in `~/.config/hillab/agent.env`, which only the agent's user can
read.

### Add what your boards need

`bench.yml` installs what every bench host needs. Your boards may need more:

- **udev rules**, for [hub power switching](bench-guide.md#let-hil-lab-switch-ports-without-root)
  and your probes. List the files in `hillab_udev_rules`.
- **Packages**, such as [your own drivers](install.md#packages-your-tests-and-extensions-use). List
  them in `hillab_packages`, each as a name on PyPI or a URL that pip accepts. The
  playbooks put them back if an update of HIL Lab removes them.
- **Environment variables**, such as a password that a station file reads with `env:NAME`. Put them
  in `hillab_agent_env`, with the secret ones in the vault.
- **Flash tools**, such as `nrfutil` or J-Link. Add tasks for them to `tasks/bench.yml`.
  [Building a bench](bench-guide.md#install-the-board-tools) lists what each kind of board uses. If
  a tool isn't on the service's `PATH`, set `PATH` in `hillab_agent_env`.

## Set up a bench host

```sh
ansible-playbook -i inventory.yml bench.yml --ask-become-pass --ask-vault-pass
```

The playbook ends by checking that the agent registered with the coordinator. On the coordinator,
`hil status` then lists the agent as `ok` with its stations. Under it is what the host can reach:
look for `serial`, and for the tools your boards use. A tool you install later shows up within 10
minutes. Then check the boards themselves with [`hil lab check`](bench-guide.md#check-the-bench) on
the host.

You can run it again at any time, and it changes only what differs from the files. If that's
something the agent uses, it restarts the agent, which breaks a job that is running. Once a host is
taking jobs, use `maintain.yml` instead.

### Move an agent you set up by hand

To keep the agent's name, and so its stations and their history:

1. On the coordinator, run `hil lab drain <station>` for each of the host's stations, and wait
   until `hil lab list` shows them `drained`.
2. On the host, stop the old agent and its service. Two agents can't share the boards.
3. Make a token with a new name. An agent's name [belongs to the token](remote-agent.md#agent-names-and-their-tokens)
   that first registered it, so bind it to the new one:

    ```sh
    hil token create bench1-ansible --scope agent
    hil agent disown bench1
    hil agent adopt bench1 --token bench1-ansible
    ```

    If the old token was restricted to a lab, give the new one the same `--lab`.

4. Run `bench.yml`, then `hil lab requalify <station>` for each station.

The playbook keeps the station files in `~/bench/lab` and the agent's home in
`~/.local/share/hillab`. If the old agent used other directories, they stay as they were.

## Update a host that's in use

```sh
ansible-playbook -i inventory.yml maintain.yml --ask-become-pass --ask-vault-pass
```

One host at a time, it:

1. drains the host's stations, and waits up to an hour for running jobs and leases to end
2. updates the system's packages, and makes the same changes as `bench.yml`
3. reboots if the updates need it (`-e hillab_reboot=true` always reboots)
4. waits for the agent to reconnect
5. runs `hil lab requalify` on each station, which returns it to scheduling only if its canary
   passes three times

While a board is drained, a job that needs it and finds no other station that fits ends `broken` with
the reason `no_healthy_station`. It doesn't wait, so update a host when nothing is queued for
boards that only it has.

The last step can take several minutes for each station, because a canary may write a whole system
image each time. Ansible prints nothing until a station is done. `hil status` on the coordinator
shows the one being checked with `owner requalify`.

A station without a canary goes back without a check. A station that somebody else drains stays
drained, whether they did it before the playbook started or while it ran. `hil status` shows who
asked for each drain and why, with `drain pending` while the station is still busy.

If a step fails, the play stops before the next host, and the stations it drained don't take jobs.
If a canary fails, that station stays drained, and the host's other stations go back once theirs
pass. Fix the problem, then run `hil lab requalify <station>` for each one still drained. Running
the playbook again doesn't put them back, because it sees them as drained by someone else.

To update HIL Lab, upgrade the [coordinator](operating.md#upgrading) first, change
`hillab_version`, then run `maintain.yml`. The coordinator may refuse the older agents until
they're updated too.

## Roles from a file {#roles-from-a-file}

You can keep people's roles in a file next to your playbooks and apply it on the coordinator. Start
from what is there now:

```sh
hil access export > access.yml
```

```yaml title="access.yml"
admins:
  - github:alice
projects:
  firmware:
    maintainer:
      - github:@acme/fw-leads
    developer:
      - github:@acme/firmware
labs:
  bench:
    - github:bob
```

Projects and labs are the ones in the coordinator's `config.yaml`, and the people under a lab get
`lab-admin` there. The file must have all three keys. Write `admins: []`, `projects: {}` or `labs: {}` for
none.

```sh
hil access apply access.yml --dry-run     # show the changes
hil access apply access.yml --yes         # make them without asking
```

`apply` makes the roles match the file, so **anyone who isn't in the file loses their role**,
including a role given on the dashboard. Export again first if people use both. It leaves
suspensions, invitations and `config.yaml` alone. If the roles already match, it prints
`No changes.`, which a task can check:

```yaml
- name: People's roles
  ansible.builtin.command: /opt/hillab/bin/hillab access apply /etc/hillab/access.yml --yes
  environment:
    HILLAB_HOME: /var/lib/hillab
  become: true
  become_user: hillab
  register: access
  changed_when: "'No changes.' not in access.stdout"
```

Run it as the user the coordinator runs as. The paths and the user are those of the
[system unit](deploying.md#a-system-service). The example playbooks don't include this task.

## When something goes wrong

**The agent runs but can't open a serial port.** A user service keeps the groups its systemd
manager started with, and with lingering on, logging out doesn't restart that manager. `bench.yml`
handles this. If you added the user to `dialout` by hand, reboot, or run
`sudo systemctl restart user@$(id -u)`, which restarts all of that user's services.

**A board is missing after an update.** A new kernel can come without a driver the old one had. On
Ubuntu, the USB serial driver can be in a separate package, `linux-modules-extra`, installed only
for the old kernel. Check that `/dev/serial/by-id` lists the board.

**The agent can't register, with `HTTP 409`.** Its name belongs to another token.
[Move an agent you set up by hand](#move-an-agent-you-set-up-by-hand) has the commands.

**"No agent called ..."** `maintain.yml` found no agent with the host's name. Run `bench.yml`
first, or if you set the agent up by hand, give the host the same name in Ansible's inventory.

**The playbook waits at "Wait for running jobs to finish".** `hil status` shows what is running and
who holds a lease. The limit is 60 minutes; `-e hillab_drain_minutes=120` changes it.

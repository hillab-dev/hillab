# Ansible playbooks for bench hosts

Two playbooks for bench hosts running Ubuntu or Debian. They need only `ansible-core`.

* `bench.yml` sets a host up: packages, serial port access, udev rules, HIL Lab, the station files
  and the agent's service.
* `maintain.yml` updates a host that's in use: it drains the host's stations, updates and reboots
  it, and puts each station back once its canary passes.

Copy `inventory.example.yml` to `inventory.yml` to start. The steps, the settings and what has been
tested are in [Using Ansible](https://hillab.run/docs/ansible/).

The playbooks install `deploy/agent/systemd/hillab@.service` from this repository. If you copy this
directory elsewhere, copy that file too and set `hillab_unit` to its path.

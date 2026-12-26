# Deploying a coordinator

Run the coordinator, `hil daemon` (`hil` is an alias for `hillab`), as a long-lived service: from
the container image or as a hardened system unit, with health checks, HTTPS and daily backups.

This setup is for a coordinator that runs no jobs itself. Its `config.yaml` sets
`execution.local: false`, so jobs run on [workers](remote-agent.md) and stations are served by
[agents](remote-agent.md). The coordinator then needs no toolchains and no USB access, only git
(and ssh for `git@` URLs). Agents and workers keep their own installs. If your boards are plugged
into the same machine as the daemon, use the
[user unit from building a bench](bench-guide.md#run-the-daemon-as-a-service) instead.

```yaml
# <home>/config.yaml
execution:
  local: false
api:
  listen: 127.0.0.1:8470     # or --listen; the image listens on 0.0.0.0:8470 inside
```

[Config format](config-format.md) lists the rest of the configuration.

## The image

The image is `ghcr.io/hillab-dev/hillab`, for amd64 and arm64. Each release builds it from its
own wheel (`hillab[postgres]`) and pushes it once that wheel is on PyPI. The tags are `X.Y.Z`,
`X.Y` and `latest`; pre-releases get only `X.Y.Z`. `X.Y` points at the highest `X.Y.Z`, and
`latest` at the highest release, so a fix for an older series doesn't move them backwards.

| | |
| --- | --- |
| Base | `python:3.12-slim-bookworm`, pinned by digest |
| Also | git, openssh-client, ca-certificates, tini |
| User | `hillab`, uid and gid 10001 |
| Home | `/var/lib/hillab` (`HILLAB_HOME`), a volume |
| Port | 8470 |
| Runs | `tini -- hillab daemon --listen 0.0.0.0:8470` |
| Health | `hillab health --ready` (the Unix socket in the home) |

Any `hil` command runs in it: the arguments you pass replace `daemon --listen ...`.

```sh
sudo chown 10001:10001 /etc/hillab/index_url && sudo chmod 600 /etc/hillab/index_url
docker volume create hillab
docker run -d --name hillab --restart unless-stopped \
  -v hillab:/var/lib/hillab \
  -p 127.0.0.1:8470:8470 \
  -e HILLAB_INDEX_URL_FILE=/run/secrets/index_url \
  -v /etc/hillab/index_url:/run/secrets/index_url:ro \
  ghcr.io/hillab-dev/hillab:0.22
docker cp config.yaml hillab:/var/lib/hillab/config.yaml
docker exec -u 0 hillab sh -c \
  'chown 10001:10001 /var/lib/hillab/config.yaml && chmod 600 /var/lib/hillab/config.yaml'
docker restart hillab
```

The container runs as uid 10001, so every file it reads must belong to that uid. A mounted
secret file keeps its owner from the host, which is why the first line sets it to
`10001:10001` with mode 0600. `docker cp` leaves the copied `config.yaml` owned by your own uid,
which is why the `chown` runs inside the container. With rootless Podman, use
`podman unshare chown 10001:10001 FILE` for the host-side file. Otherwise Podman takes the same
commands.

Some details matter:

* Publish the port on the host's loopback only (`-p 127.0.0.1:8470:8470`) and put a reverse
  proxy in front ([below](#https-and-webhooks)). The daemon then sees the proxy's address, so
  set `FORWARDED_ALLOW_IPS` to it. That way the audit log and its rate limits see the real
  clients. The value can be an address or a network such as `172.30.47.0/24`. Networks need a
  recent uvicorn: 0.55, which the image installs, works, and older versions take only addresses.
* Without `HILLAB_INDEX_URL` (or `HILLAB_INDEX_URL_FILE`, a file holding the URL), the index is
  SQLite in the volume. Use PostgreSQL in production.
* For repos over ssh (`git@...`), put a deploy key and `known_hosts` in the volume's `.ssh/`.
  The directory must be mode 0700 and the key 0600, both owned by uid 10001.
* Stop the container with `docker stop -t 600`. On `SIGTERM`, running jobs finish their
  teardown, and the daemon waits up to 60 s for each running run in turn.
* Keep `config.yaml` in the volume, where it's backed up with the home. Don't bake it into an
  image of your own.

[`deploy/compose.yaml`](https://github.com/hillab-dev/hillab/blob/main/deploy/compose.yaml)
is a complete example with the coordinator, PostgreSQL 16 and Caddy. The database URL and
password are compose secrets, and only Caddy is published. Its
[`Caddyfile`](https://github.com/hillab-dev/hillab/blob/main/deploy/Caddyfile) uses the split
described [below](#webhooks-from-the-internet): a public name that serves only `/hooks`, and
the API on a private name that answers 404 outside the private address ranges. The secret files
must be readable by each container's user: `chown 10001:10001 index_url` and
`chown 999:999 pg_password` (postgres's uid), both mode 0600. The file's header lists every step.

## How big a machine {#sizing}

A coordinator that runs no jobs is small. Its load follows the number of boards busy at the same
moment, not the number you have. These are measurements of one coordinator with simulated boards,
every one running 15-second tests back to back, on a desktop CPU from 2018 (AMD Ryzen 7 2700):

| Boards busy at once | CPU | Memory | Index | |
| --- | --- | --- | --- | --- |
| None, 100 connected | 0.03 cores | 80 MB | either | |
| 10 | 0.15 cores | 110 MB | SQLite | |
| 20 | 0.3 cores | 150 MB | SQLite | |
| 45 | 0.65 cores | 210 MB | SQLite | Tests take about 3 s longer than with 10 |
| 90 to 100 | 1.3 cores | 280 MB | SQLite | Tests take about 16 s longer |
| 90 to 100 | 1.2 cores | 280 MB | PostgreSQL | Tests take about 6 s longer |

The coordinator is one Python process, so it can't use many cores: past about 50 busy boards, a
faster core helps and more cores don't. Tests that talk to the console a lot cost more than these did,
and longer tests with pauses cost less. Start from this:

| Lab | Coordinator | Index |
| --- | --- | --- |
| Up to 20 boards | 1 CPU, 1 GB of memory | SQLite, or PostgreSQL to be ready to grow |
| Up to 50 boards | 2 CPUs, 2 GB | PostgreSQL |
| Up to 100 boards | 2 fast CPUs, 4 GB | PostgreSQL, on its own machine or with 1 more CPU |

PostgreSQL itself needs little: 80 MB of memory in a lab of 12 boards, and about 7 KB of disk for
each job.

Disk is what grows. In that lab, which builds Zephyr, ESP-IDF and Yocto images, a run of about six
jobs added 10 MB of build artifacts and 0.8 MB of records and logs. At 50 runs a day that is about
16 GB a month. Your images and logs decide the real figure, so check the home's size after a week.
[Old artifacts are removed](storage.md#old-build-artifacts) after 30 days, or above 20 GB in total.
Records and logs stay until you remove them: at that rate, a little over 1 GB a month.

[Workers](remote-agent.md#workers) need the real CPU and memory, because builds and test code run
there. Several workers share the builds and the tests on boards, also those of one repo. A Yocto
build and its tests stay on one worker, and so do the simulations of a build
([tests on a worker](remote-agent.md#tests-on-a-worker)), so size a worker for those.

## A system service

[`deploy/systemd/hillab.service`](https://github.com/hillab-dev/hillab/blob/main/deploy/systemd/hillab.service)
runs the daemon as the `hillab` user from a virtualenv in `/opt/hillab`. First create the user
and the virtualenv:

=== "uv"

    ```sh
    sudo useradd --system --home-dir /var/lib/hillab --shell /usr/sbin/nologin hillab
    UV="$(command -v uv)"   # sudo's PATH usually doesn't include uv
    # uv's Python goes in /opt/hillab-python, which the hillab user can read (not under /root)
    sudo UV_PYTHON_INSTALL_DIR=/opt/hillab-python "$UV" venv --python 3.12 --managed-python /opt/hillab
    sudo "$UV" pip install --python /opt/hillab/bin/python "hillab[postgres]"
    ```

=== "pip"

    ```sh
    sudo useradd --system --home-dir /var/lib/hillab --shell /usr/sbin/nologin hillab
    sudo python3 -m venv /opt/hillab
    sudo /opt/hillab/bin/pip install "hillab[postgres]"
    ```

The pip route needs the system's Python 3.11 or newer. Then install the unit:

```sh
sudo install -d -m 0755 /etc/hillab
sudo install -m 0600 /dev/null /etc/hillab/env     # then edit it, below
sudo install -m 0644 deploy/systemd/hillab.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now hillab
```

`/etc/hillab/env` (mode 0600, owned by root) holds the environment: `HILLAB_INDEX_URL=...`,
`FORWARDED_ALLOW_IPS=...`, and any secrets that `config.yaml` names as `env:NAME`. The home is
`/var/lib/hillab` (the unit's `StateDirectory`), and station locks are under `/run/hillab`.

The unit's settings, and why:

| Setting | Why |
| --- | --- |
| `Type=notify` | The daemon sends `READY=1` once it serves and `STOPPING=1` when it stops |
| `Restart=on-failure` | It comes back after a crash, but not after `systemctl stop` |
| `TimeoutStopSec=10min`, `KillMode=mixed` | Running jobs finish their teardown (up to 60 s per running run, in turn) |
| `UMask=0077` | Everything it writes is readable by the service user only |
| `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices` | It writes only its home and `/run/hillab`, and sees no home directories or devices |
| `NoNewPrivileges`, `CapabilityBoundingSet=` | It never has any capabilities |
| `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `SystemCallFilter=@system-service` | Only the sockets and system calls a network service needs |

`MemoryDenyWriteExecute` is left commented out, because cffi callbacks may need memory that is
both writable and executable. Test it on your install before you turn it on.

A coordinator with local stations (`execution.local: true`, boards on this host) needs more than
this unit allows:

* Drop `PrivateDevices`, or allow the devices with `DeviceAllow=`.
* Add the serial and USB groups: `SupplementaryGroups=dialout plugdev`.
* Add `AF_NETLINK` to `RestrictAddressFamilies`, for udev.
* Drop `RestrictNamespaces` if it runs
  [simulated networks](simulation.md#simulated-networks), which use user and network namespaces.
* Toolchains in the home work as they are. Toolchains elsewhere need `ReadOnlyPaths=` or
  `ProtectHome=read-only`.

Most labs like that are better served by the user unit from building a bench.

### Running commands

The home belongs to the service user alone, so commands that read it (`status`, `lab`, `token`,
`access`, `approve`, `report`, `backup`) have to run as that user, with the unit's environment.
[`deploy/systemd/hillab-admin`](https://github.com/hillab-dev/hillab/blob/main/deploy/systemd/hillab-admin)
does that. It reads `/etc/hillab/env`, sets the unit's home and lock directory, and runs
`/opt/hillab/bin/hillab` as `hillab`.

```sh
sudo install -m 0755 deploy/systemd/hillab-admin /usr/local/bin/
sudo chgrp hillab /etc/hillab /etc/hillab/env      # readable by the service user
sudo chmod 0750 /etc/hillab && sudo chmod 0640 /etc/hillab/env
hillab-admin status                                     # sudo asks for your password
```

To spare one operator the password prompt, allow only this script, and only as `hillab`:

```sh
echo 'alice ALL=(hillab) NOPASSWD: /usr/local/bin/hillab-admin' |
  sudo tee /etc/sudoers.d/hillab-admin && sudo chmod 0440 /etc/sudoers.d/hillab-admin
```

This gives that operator the whole coordinator (tokens, approvals, overrides) without a
password. That's the same access they'd have if the daemon ran under their own account.
Commands that talk to the API (`submit`, `history --url`) need no wrapper, only a token.

A plan directory on this host (`hillab-admin enqueue --plan-root DIR`) must be readable by the
service, which can't see home directories. A drop-in can expose one read-only at the same path,
so a worker on this host finds it there too:

```ini
# /etc/systemd/system/hillab.service.d/plans.conf
[Service]
ProtectHome=tmpfs
BindReadOnlyPaths=/home/alice/plans
```

## Health

Two routes answer without a token, so a load balancer or container runtime can ask. Both are on
the Unix socket and the TCP listener, and they return status codes and short codes only, never
messages.

| Route | 200 | 503 |
| --- | --- | --- |
| `GET /healthz` | `{"ok": true}`: serving | `{"ok": false}`: stopping |
| `GET /readyz` | `{"ready": true, "failing": []}` | `{"ready": false, "failing": [...]}` |

| Code in `failing` | Meaning |
| --- | --- |
| `starting` | The daemon hasn't finished starting |
| `stopping` | It's stopping (`SIGTERM`, `/shutdown`) |
| `index` | `SELECT 1` on the index failed or took more than 2 s |
| `audit` | The audit log is on but can't be written (full disk, wrong owner) |

`hil health` asks over the Unix socket and exits 0 or 1. `--ready` asks `/readyz` instead,
and `--url https://ci.example.com` asks another coordinator and prints the answer.

## HTTPS and webhooks

The daemon serves plain HTTP, so put a reverse proxy that terminates TLS in front of it, on the
same host or another one. Mount the API at the root of the proxy's name, not under a path:
`auth.public_url` is an origin without a path, and logins only work if the API is at its root.
Any proxy works if it passes the `Host` and `X-Forwarded-For` headers, doesn't buffer responses
(run events are long polls of up to 30 s, and `/events` is a stream), and upgrades WebSockets,
which agents' and workers' tunnels and lease consoles use.

The coordinator serves the static report itself at `/report`, behind its own tokens and logins
([publishing the report](operating.md#publish-the-report) says which ones open it), so the proxy
needs nothing extra for it. With Caddy, which gets and renews the certificate itself:

```
# Caddyfile
ci.example.com {
    reverse_proxy 127.0.0.1:8470 {
        stream_close_delay 1h
    }
}
```

`stream_close_delay` matters when you change the Caddyfile. Without it, a reload cuts every open
WebSocket, the agents' tunnels included, and the jobs running at that moment are retried.

With nginx and a certificate you already have:

```nginx
server {
    listen 443 ssl;
    server_name ci.example.com;
    ssl_certificate     /etc/ssl/ci.example.com.crt;
    ssl_certificate_key /etc/ssl/ci.example.com.key;
    location / {
        proxy_pass http://127.0.0.1:8470;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_request_buffering off;
        client_max_body_size 0;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
    }
}
```

Firmware images go through the proxy, and nginx refuses anything over 1 MB unless
`client_max_body_size` says otherwise: jobs then end `broken` with `HTTP 413`. `0` leaves the limit to
HIL Lab, which [has its own](#exposing-the-whole-api).

Then point everything at the proxy's address, `https://ci.example.com`:

* `auth.public_url: https://ci.example.com`, if people [log in](identity.md).
* `report.url: https://ci.example.com/report`, so statuses and messages link to the report.
  With `auth.public_url` set you can leave it out: they link there already.
* `hil submit --url`, `hil mcp --url`, and agents' and workers' `--coordinator`. Agents
  and workers on a private network can also keep using the plain listener.

If the proxy runs on another host, set `FORWARDED_ALLOW_IPS` to its address in the daemon's
environment, so the audit log and its rate limits see the clients' own addresses rather than
the proxy's ([security](security.md#the-audit-log)).

The certificate can come from a public CA or from your organization's own CA. A public CA works
for any name in DNS, even one that resolves only inside your network, if you use a DNS
challenge. An internal CA works if the browsers and the machines that run `hil login` trust
it. Agents, workers and `hil submit` must trust it too: add it to the machine's trust store, or
set `SSL_CERT_FILE` in their environment to a file with the CA's certificate. Until they do, their
log says `CERTIFICATE_VERIFY_FAILED`. An overlay network's built-in HTTPS is another option, such as
[Tailscale's](tailscale.md#set-up-the-coordinator). Nothing in HIL Lab depends on it.

Restarting the proxy cuts every connection. Agents and workers reconnect within seconds, and a job
that was running is retried. `hil submit --wait` keeps waiting through it.

### Webhooks from the internet

Forge webhooks (`POST /hooks`) need no token, because each one is checked against the repo's
`webhook_secret`. That makes `/hooks` the one route worth exposing more widely than the rest. To
let a forge on the internet reach a coordinator that otherwise stays private, give the proxy a
public name that serves `/hooks` and nothing else, and keep the API on a private name or
network. On the public name:

* Pass the body through unchanged. The signature is over its exact bytes, so don't rewrite or
  re-encode it.
* Limit its size. 5 MB is more than any push event.
* Give `/hooks` its own location, so the API's other paths answer 404.

```
# Caddyfile: hooks.example.com is public; ci.example.com resolves only inside
hooks.example.com {
	handle /hooks {
		request_body {
			max_size 5MB
		}
		reverse_proxy 127.0.0.1:8470
	}
	handle {
		respond 404
	}
}
```

```nginx
server {
    listen 443 ssl;
    server_name hooks.example.com;
    ssl_certificate     /etc/ssl/hooks.example.com.crt;
    ssl_certificate_key /etc/ssl/hooks.example.com.key;
    location = /hooks {
        client_max_body_size 5m;
        proxy_request_buffering on;
        proxy_pass http://127.0.0.1:8470;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
    location / { return 404; }
}
```

A verified push only makes the daemon poll the repo sooner. A webhook can't start anything that
polling wouldn't have started anyway.

### Exposing the whole API

Some setups need the API itself on a public name: CI on the internet that runs `hil submit`
(GitHub-hosted Actions, say), or developers working off your network. Every route then answers
anyone. This is what a caller without a credential can reach.

Every route needs a credential, except these:

* `/healthz` and `/readyz`, which say only up or down.
* The dashboard's empty page frames and files under `/ui`.
* The login pages and their files under `/auth/static`, when `auth:` is set.
* The station proxy's refusals.
* `/hooks`, which is checked by its signature.

There is no `/docs`, `/redoc` or `/openapi.json` over TCP. The API document is in the repository.

Request bodies are capped before anything reads them: 1 MiB, 5 MiB for `/hooks`, or 24 MiB
for `/imports/junit`, which carries a test suite's output and files. Larger bodies get `413`.
Artifact uploads through the station proxy are the exception: they check their grant and their
own size cap, and they're streamed, never held in memory. Your proxy may cap bodies too
(`request_body` in Caddy, `client_max_body_size` in nginx), as long as uploads to the proxy's
`.../artifacts/...` paths still fit, because firmware images go there. If your CI
[imports results](import-results.md), `/imports/junit` must fit as well.

`/hooks` gives the same refusal whether the repo is unknown, has no `webhook_secret`, or the
signature is wrong. The coordinator's log says which.

Tokens, sessions, grants and device codes are 256-bit random values, compared in constant time.
Requests aren't rate-limited (only the audit log's events are), because guessing a credential
isn't feasible.

Starting a login needs no credential, so when the table of pending logins is full, the oldest
is dropped rather than new ones refused.

Set `auth.public_url` to the public name, or logins and the browser's CSRF check fail. Like
every device flow, the device login (`hil login`) can be used for phishing: someone starts a
login and sends you its link. The approval page says to approve only a code you just saw in your
own terminal. Tell your users the same.

If the coordinator is on a tailnet, [Tailscale Funnel](tailscale.md#connect-ci) is one way to get
a public name and a certificate.

## Backups {#backups}

`hil backup` takes everything the home must keep while the daemon runs, and `hil restore`
puts it back into an empty home and index. [Storage and backups](storage.md) covers both, along
with a daily backup timer for the system unit, restoring with the unit's user and environment or
in a container, and how to practise a restore.

In a container, take a backup with `docker exec hillab hil backup -o - > hl.tgz`, and
restore by running the same image with the same volume and environment
([restore](storage.md#restore)).

## Next

[Your bench in CI](bench-in-ci.md) points your CI at this coordinator with `hil submit`.
[A team or multi-site lab](team-lab.md) adds labs, roles, secrets and an audit log for a shared one. The
other guides are listed on [Guides](guides.md).

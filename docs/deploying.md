# Deploying a coordinator

Run the coordinator, `hillab daemon`, as a long-lived service: from the container image or as a
hardened system unit, with health checks, HTTPS, daily backups and a restore you have practised.

This setup is for a coordinator that runs no jobs itself. Its `config.yaml` sets
`execution.local: false`, so jobs run on [workers](remote-agent.md) and stations are served by
[agents](remote-agent.md). The coordinator then needs no toolchains and no USB access, only git
(and ssh for `git@` URLs). Agents and workers keep their own installs. If your boards are plugged
into the same machine as the daemon, use the
[bench guide's user unit](bench-guide.md#run-the-daemon-as-a-service) instead.

```yaml
# <home>/config.yaml (the rest as in Operating)
execution:
  local: false
api:
  listen: 127.0.0.1:8470     # or --listen; the image listens on 0.0.0.0:8470 inside
```

The rest of the configuration is in [operating](operating.md#configyaml).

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

Any `hillab` command runs in it: the arguments you pass replace `daemon --listen ...`.

```sh
sudo chown 10001:10001 /etc/hillab/index_url && sudo chmod 600 /etc/hillab/index_url
docker volume create hillab
docker run -d --name hillab --restart unless-stopped \
  -v hillab:/var/lib/hillab \
  -p 127.0.0.1:8470:8470 \
  -e HILLAB_INDEX_URL_FILE=/run/secrets/index_url \
  -v /etc/hillab/index_url:/run/secrets/index_url:ro \
  ghcr.io/hillab-dev/hillab:0.16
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

A few things to get right:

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
described [below](#https-and-webhooks): a public name that serves only `/hooks`, and the API on a
private name that answers 404 outside the private address ranges. The secret files must be
readable by each container's user: `chown 10001:10001 index_url` and `chown 999:999 pg_password`
(postgres's uid), both mode 0600. The file's header lists every step.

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
  [simulated networks](operating.md#simulated-networks), which use user and network namespaces.
* Toolchains in the home work as they are. Toolchains elsewhere need `ReadOnlyPaths=` or
  `ProtectHome=read-only`.

Most labs like that are better served by the bench guide's user unit.

### Running commands

The home belongs to the service user alone, so commands that read it (`status`, `lab`, `token`,
`approve`, `report`, `backup`) have to run as that user, with the unit's environment.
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

`hillab health` asks over the Unix socket and exits 0 or 1. `--ready` asks `/readyz` instead,
and `--url https://ci.example.com` asks another coordinator and prints the answer.

## HTTPS and webhooks

The daemon serves plain HTTP. [Logging in](identity.md#https-in-front-of-the-coordinator) shows
a reverse proxy in front of it with Caddy and nginx, and that setup applies here unchanged.

Forge webhooks (`POST /hooks`) need no token, because each one is checked against the repo's
`webhook_secret`. That makes `/hooks` the one route worth exposing more widely than the rest. To
let a forge on the internet reach a coordinator that otherwise stays private, give the proxy a
public name that serves `/hooks` and nothing else, and keep the API on a private name or
network. On the public name:

* Pass the body through unchanged. The signature is over its exact bytes, so no rewriting or
  re-encoding.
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

Some setups need the API itself on a public name: CI on the internet that runs `hillab submit`
(GitHub-hosted Actions, say), or developers working off your network. Every route then answers
anyone, so here is how the coordinator treats callers it doesn't know.

Every route needs a credential, except these:

* `/healthz` and `/readyz`, which say only up or down.
* The dashboard's empty page frames and files under `/ui`.
* The login pages, when `auth:` is set.
* The station proxy's refusals.
* `/hooks`, which is checked by its signature.

There is no `/docs`, `/redoc` or `/openapi.json` over TCP. The API document is in the repository.

Request bodies are capped before anything reads them: 1 MiB, or 5 MiB for `/hooks`. Larger
bodies get `413`. Artifact uploads through the station proxy are the exception: they check
their grant and their own size cap, and they're streamed, never held in memory. Your proxy may
cap bodies too (`request_body` in Caddy, `client_max_body_size` in nginx), as long as uploads to
the proxy's `.../artifacts/...` paths still fit, because firmware images go there.

`/hooks` gives the same refusal whether the repo is unknown, has no `webhook_secret`, or the
signature is wrong. The coordinator's log says which.

Tokens, sessions, grants and device codes are 256-bit random values, compared in constant time.
Requests aren't rate-limited (only the audit log's events are), because guessing a credential
isn't feasible.

Starting a login needs no credential, so when the table of pending logins is full, the oldest
is dropped rather than new ones refused.

Set `auth.public_url` to the public name, or logins and the browser's CSRF check fail. Like
every device flow, the device login (`hillab login`) can be used for phishing: someone starts a
login and sends you its link. The approval page says to approve only a code you just saw in your
own terminal. Tell your users the same.

The reference bench uses [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) for its public
name: `sudo tailscale funnel --bg 8780`. To go back to the tailnet only, run
`sudo tailscale funnel reset`, which also clears the shared serve configuration, then
`sudo tailscale serve --bg 8780`. It's one way to get a name and a certificate, not a
requirement.

## Backups {#backups}

```sh
hillab backup                         # hillab-backup-<host>-<time>.tgz here
hillab backup -o /backups/hl.tgz
hillab backup -o - | age -r age1... > hl-$(date +%F).tgz.age
```

A backup is a tar.gz of everything the home must keep (the list is in
[operating](operating.md#backups-disk-and-the-index)). You take it online, while the daemon keeps
running. HIL Lab writes its files by atomic replace, so each file in the archive is a complete
version, and append-only logs (the audit log, station histories) are cut at their last complete
line.

The archive's first member, `MANIFEST.json`, records the HIL Lab version, the time, the host,
the index's backend (never its URL), the run count, the index's counts, each audit file's length
and last line's hash, and a sha256 for every file.

| Option | |
| --- | --- |
| `-o FILE` | Written as `FILE.partial` (mode 0600) and renamed when complete. It can't be inside the home. |
| `-o -` | Write to stdout, for a pipe (refused on a terminal) |
| `--no-secrets` | Leave out the secrets' values (`secrets/*/*.value`); the manifest says so. Set them again after a restore. Everything else stays in: tokens' hashes, agents' keys, login pins and `config.yaml`. If `config.yaml` holds a credential itself instead of `env:NAME`, the backup warns on stderr and in the manifest. |
| `--with-artifacts` | Also include `artifacts/` (build outputs; large, and rebuilt by rerunning) |
| `--json` | Print the file's `path`, its file and run counts, what was left out, and any warnings |

A backup never contains the index, sockets, locks, caches or `work/`. The index is derived, and
a dump of it would bring back another machine's queue and leases, so a restore rebuilds it
instead.

A backup does hold tokens' hashes, agents' keys and, unless you pass `--no-secrets`, secrets'
values. Encrypt it before it leaves the machine. HIL Lab doesn't encrypt it for you; put `age`
or `gpg` in the pipe.

[`deploy/systemd/hillab-backup.timer`](https://github.com/hillab-dev/hillab/blob/main/deploy/systemd/hillab-backup.timer)
and its service take a backup once a day into `/var/lib/hillab-backups`. They keep the newest
`KEEP` finished archives (14 by default, at least 1), delete `.partial` files a failed run left
behind after a day, and encrypt each archive with `age` when `AGE_RECIPIENT` is set in
`/etc/hillab/backup.env`. Copy the archives off the machine with whatever tool you already use;
a backup on the same disk doesn't protect you from losing that disk. In a container, run
`docker exec hillab hillab backup -o - > hl.tgz`.

## Restore {#restore}

Run the restore the way the service runs. Use the service's user, or the files come back owned
by root and the service can't read them. Use its environment too, or without
`HILLAB_INDEX_URL` it restores into a SQLite index the service never reads. `systemd-run` gives
you both:

```sh
sudo systemctl stop hillab             # nothing may write the home meanwhile
sudo systemd-run --pipe --wait --quiet -p User=hillab -p Group=hillab -p UMask=0077 \
  -p EnvironmentFile=/etc/hillab/env -E HILLAB_HOME=/var/lib/hillab \
  /opt/hillab/bin/hillab restore - < hl.tgz
#   encrypted: age -d -i key.txt hl.tgz.age | sudo systemd-run --pipe ... restore -
sudo systemctl start hillab
```

In a container, stop the daemon's container and run the same image with the same volume and
environment, as `tests/bench/restore_drill.sh` does:

```sh
docker stop hillab
docker run --rm -i -v hillab:/var/lib/hillab --env-file hillab.env \
  ghcr.io/hillab-dev/hillab:0.16 restore - < hl.tgz
docker start hillab
```

`hillab.env` holds what the daemon's container gets (`HILLAB_INDEX_URL=...`, mode 0600). If you
use `HILLAB_INDEX_URL_FILE`, mount the same secret file instead.

A restore goes into an empty home and an empty index. It refuses (exit 2) a home that has any of
the files a backup keeps, an index database with any HIL Lab table, or a home whose daemon is
running. `--force` empties both first: the home's kept files and every HIL Lab table are deleted.

A restore takes these steps, in order:

1. It extracts the archive into a staging directory inside the home and checks every file's
   sha256 against the manifest. It refuses absolute names, `..`, links and devices (tarfile's
   `data` filter plus a check of its own). It also refuses any file outside the paths a backup
   keeps: the list in operating, an inventory inside the home that the manifest names,
   `external/N/`, and `artifacts/` with `--with-artifacts`. Never the index, `work/` or a cache.
   A bad archive puts nothing in place (exit 1).
2. It checks that nothing in the home is in the way, such as a directory where a file should go
   or the reverse (exit 2, nothing changed). Then it moves the files in, copying them if the
   staging directory and their destination are on different file systems, and sets owner-only
   modes on `audit/`, `secrets/`, `auth/`, `agents/`, `tokens.json` and `config.yaml`. If a move
   fails midway (a full disk, say), it reports "home partially restored" and what failed
   (exit 1). Fix the problem and restore again with `--force`.
3. It finishes as `error` the runs that were queued or running when the backup was taken
   ("interrupted: restored from a backup taken at ..."), since their processes are gone.
4. It rebuilds the index from `results/`, refills the audit log's index and verifies its chain.
5. It compares the index's counts with the manifest's, allowing for runs that were writing while
   the backup was taken.
6. It records `home.restored` in the audit log.

Any failed check exits 1 and says which check failed. If `home.restored` can't be recorded, the
home stays restored, and the command says so and exits 1. An inventory that lived outside the
home is restored under `<home>/external/`, and the command tells you where to put it back.

Because the index is new, the poller has forgotten which commits it saw. Its first poll of each
repo records where the refs are and starts nothing.

## The restore drill

A backup you have never restored might not work. `tests/bench/restore_drill.sh` restores one on
another host the way a real recovery would. It uses the image and a fresh PostgreSQL container
(Docker or Podman), runs `hillab restore`, starts the daemon with `--no-poll`, then checks
`/readyz`, the counts against the manifest, `audit verify`, the stations (drained and
quarantined ones must still be drained and quarantined), and a token you name.

```sh
tests/bench/restore_drill.sh hl-2026-12-13.tgz.age --identity ~/.age/drill.txt \
  --image ghcr.io/hillab-dev/hillab:0.16 --token-file ~/.config/hillab/drill-token
```

The token comes from a file (or `HILLAB_DRILL_TOKEN`), and the database password reaches the
containers through `--env-file`, so neither shows up in a process list.

The drill writes `restore-drill-<date>.json` with the checks, the counts and each step's
duration in seconds, then tears everything down. `--keep` leaves it running so you can look
around. Run it after each upgrade and at least once a quarter. CI runs the same drill in-process
on SQLite and PostgreSQL (`tests/integration/test_restore_drill.py`).

# Deploying a coordinator

How to run the coordinator, `jigworks daemon`, as a service: from the container image or as a
system unit, with health checks, HTTPS, backups and a restore you have practised. The design is
[decision 0017, section 3](decisions/0017-fair-share-and-production-store.md).

This is for a coordinator whose `config.yaml` sets `execution.local: false`: jobs run on
[workers](operating.md#what-runs-where) and stations on [agents](remote-agent.md), so it needs
no toolchains or USB, only git (and ssh for `git@` URLs). Agents and workers keep their own
installs. A one-machine lab with its boards on the same host keeps the
[bench guide's user unit](bench-guide.md#run-the-daemon-as-a-service).

```yaml
# <home>/config.yaml (the rest as in Operating)
execution:
  local: false
api:
  listen: 127.0.0.1:8470     # or --listen; the image listens on 0.0.0.0:8470 inside
```

## The image

`ghcr.io/jigworks-dev/jigworks`, for amd64 and arm64, built by each release from its own wheel
(`jigworks[postgres]`), pushed once PyPI has that wheel. Tags: `X.Y.Z`, `X.Y` and `latest`
(pre-releases get only `X.Y.Z`); `X.Y` names the highest `X.Y.Z` and `latest` the highest
release, so a fix for an older series doesn't move them back.

| | |
| --- | --- |
| Base | `python:3.12-slim-bookworm`, pinned by digest |
| Also | git, openssh-client, ca-certificates, tini |
| User | `jigworks`, uid and gid 10001 |
| Home | `/var/lib/jigworks` (`JIGWORKS_HOME`), a volume |
| Port | 8470 |
| Runs | `tini -- jigworks daemon --listen 0.0.0.0:8470` |
| Health | `jigworks health --ready` (the Unix socket in the home) |

Any `jigworks` command runs in it: the arguments replace `daemon --listen ...`.

```sh
sudo chown 10001:10001 /etc/jigworks/index_url && sudo chmod 600 /etc/jigworks/index_url
docker volume create jigworks
docker run -d --name jigworks --restart unless-stopped \
  -v jigworks:/var/lib/jigworks \
  -p 127.0.0.1:8470:8470 \
  -e JIGWORKS_INDEX_URL_FILE=/run/secrets/index_url \
  -v /etc/jigworks/index_url:/run/secrets/index_url:ro \
  ghcr.io/jigworks-dev/jigworks:0.16
docker cp config.yaml jigworks:/var/lib/jigworks/config.yaml
docker exec -u 0 jigworks sh -c \
  'chown 10001:10001 /var/lib/jigworks/config.yaml && chmod 600 /var/lib/jigworks/config.yaml'
docker restart jigworks
```

The container runs as uid 10001, so the files it reads must be its own: a mounted secret file
keeps its owner on the host (`chown 10001:10001`, mode 0600), and `docker cp` leaves the copied
`config.yaml` owned by your uid, hence the `chown` inside. With rootless Podman, use
`podman unshare chown 10001:10001 FILE` for the host-side file.

Podman takes the same commands. Notes:

* **Publish on the host's loopback** (`-p 127.0.0.1:8470:8470`) and put a proxy in front
  ([below](#https-and-webhooks)). The daemon sees the proxy's address; set
  `FORWARDED_ALLOW_IPS` to it (an address or a network such as `172.30.47.0/24`) so the audit
  log and rate limits see the clients'. Networks need a recent uvicorn (checked with 0.55, as
  the image installs); an old one takes addresses only.
* **The index**: without `JIGWORKS_INDEX_URL` (or `JIGWORKS_INDEX_URL_FILE`, a file holding the
  URL) it's SQLite in the volume. PostgreSQL is the production choice.
* **Repos over ssh** (`git@...`): put a deploy key and `known_hosts` in the volume's `.ssh/`
  (mode 0700, the key 0600, owned by uid 10001).
* **Stop** with `docker stop -t 600`: `SIGTERM` lets running jobs finish their teardown, and
  the daemon waits up to 60 s for each running run in turn.
* Don't bake `config.yaml` into an image of your own; keep it in the volume (it's backed up
  with the home).

[`deploy/compose.yaml`](https://github.com/jigworks-dev/jigworks/blob/main/deploy/compose.yaml)
is a complete example: the coordinator, PostgreSQL 16 and Caddy, with the database URL and
password as compose secrets and only Caddy published. Its
[`Caddyfile`](https://github.com/jigworks-dev/jigworks/blob/main/deploy/Caddyfile) is the
split [below](#https-and-webhooks): a public name that serves only `/hooks`, and the API on a
private name that answers 404 outside the private address ranges. The secret files must be
readable by the containers' users: `chown 10001:10001 index_url`, `chown 999:999 pg_password`
(postgres's), both 0600; the file's header has every step.

## A system service

[`deploy/systemd/jigworks.service`](https://github.com/jigworks-dev/jigworks/blob/main/deploy/systemd/jigworks.service)
runs the daemon as the `jigworks` user from a virtualenv in `/opt/jigworks`:

```sh
sudo useradd --system --home-dir /var/lib/jigworks --shell /usr/sbin/nologin jigworks
sudo python3 -m venv /opt/jigworks
sudo /opt/jigworks/bin/pip install "jigworks[postgres]"
sudo install -d -m 0755 /etc/jigworks
sudo install -m 0600 /dev/null /etc/jigworks/env     # then edit it, below
sudo install -m 0644 deploy/systemd/jigworks.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now jigworks
```

`/etc/jigworks/env` (0600, root's) holds the environment: `JIGWORKS_INDEX_URL=...`,
`FORWARDED_ALLOW_IPS=...` and secrets that `config.yaml` names as `env:NAME`. The home is
`/var/lib/jigworks` (`StateDirectory`), station locks are under `/run/jigworks`.

| Setting | Why |
| --- | --- |
| `Type=notify` | The daemon says `READY=1` once it serves, `STOPPING=1` when it stops |
| `Restart=on-failure` | Back after a crash, not after `systemctl stop` |
| `TimeoutStopSec=10min`, `KillMode=mixed` | Running jobs finish their teardown (up to 60 s per running run, in turn) |
| `UMask=0077` | Everything it writes is the service user's only |
| `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices` | It writes only its home and `/run/jigworks`, sees no home directories or devices |
| `NoNewPrivileges`, `CapabilityBoundingSet=` | No capabilities, ever |
| `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `SystemCallFilter=@system-service` | The sockets and system calls a network service needs |

`MemoryDenyWriteExecute` is left commented out: cffi callbacks may need writable and executable
memory. Try it on your install before you turn it on.

A coordinator with **local stations** (`execution.local: true`, boards on this host) needs
more than this unit allows. Drop `PrivateDevices` (or allow the devices with `DeviceAllow=`),
add the serial and USB groups (`SupplementaryGroups=dialout plugdev`), add `AF_NETLINK` to
`RestrictAddressFamilies` (udev), and drop `RestrictNamespaces` if it runs
[simulated networks](operating.md#simulated-networks) (user and network namespaces). Toolchains in the home are
fine; toolchains elsewhere need `ReadOnlyPaths=` or `ProtectHome=read-only`. Most such labs are
better served by the bench guide's user unit.

### Running commands

The home is the service user's only, so commands that read it (`status`, `lab`, `token`,
`approve`, `report`, `backup`) run as that user, with the unit's environment.
[`deploy/systemd/jigworks-admin`](https://github.com/jigworks-dev/jigworks/blob/main/deploy/systemd/jigworks-admin)
does that: it reads `/etc/jigworks/env`, sets the unit's home and lock directory, and runs
`/opt/jigworks/bin/jigworks` as `jigworks`.

```sh
sudo install -m 0755 deploy/systemd/jigworks-admin /usr/local/bin/
sudo chgrp jigworks /etc/jigworks /etc/jigworks/env      # readable by the service user
sudo chmod 0750 /etc/jigworks && sudo chmod 0640 /etc/jigworks/env
jigworks-admin status                                     # sudo asks for your password
```

To spare one operator the password, allow only this script, only as `jigworks`:

```sh
echo 'alice ALL=(jigworks) NOPASSWD: /usr/local/bin/jigworks-admin' |
  sudo tee /etc/sudoers.d/jigworks-admin && sudo chmod 0440 /etc/sudoers.d/jigworks-admin
```

That gives the operator the whole coordinator (tokens, approvals, overrides) without a
password, which is what running it from their own account gave before. Commands that talk to
the API (`submit`, `history --url`) need no wrapper, only a token.

A plan directory on this host (`jigworks-admin enqueue --plan-root DIR`) must be readable by the
service, which sees no home directories. A drop-in shows it one, read-only, at the same path (so
a worker on this host finds it there too):

```ini
# /etc/systemd/system/jigworks.service.d/plans.conf
[Service]
ProtectHome=tmpfs
BindReadOnlyPaths=/home/alice/plans
```

## Health

Two public routes (no token: a load balancer or container runtime asks without one), on the
Unix socket and the TCP listener. They return status codes and codes only, never messages.

| Route | 200 | 503 |
| --- | --- | --- |
| `GET /healthz` | `{"ok": true}`: serving | `{"ok": false}`: stopping |
| `GET /readyz` | `{"ready": true, "failing": []}` | `{"ready": false, "failing": [...]}` |

| Code | Means |
| --- | --- |
| `starting` | The daemon hasn't finished starting |
| `stopping` | It's stopping (`SIGTERM`, `/shutdown`) |
| `index` | `SELECT 1` on the index failed or took more than 2 s |
| `audit` | The audit log is on but can't be written (full disk, wrong owner) |

`jigworks health` asks over the Unix socket and exits 0 or 1; `--ready` asks `/readyz`,
`--url https://ci.example.com` another coordinator, | `--with-artifacts` | Also `artifacts/` (build outputs; large, and rebuilt by rerunning) |
| `--json` | The file's `path`, its file and run counts, the runs `queued`, the index's `counts` (and `counts_before`), what was left out and any warnings |
prints the answer.

## HTTPS and webhooks

The daemon serves plain HTTP. [Logging in](identity.md#https-in-front-of-the-coordinator) shows
a reverse proxy in front of it, with Caddy and nginx; it applies here unchanged.

Forge webhooks (`POST /hooks`) need no token: each is checked against the repo's
`webhook_secret`. That makes them the one route worth exposing more widely than the rest. To
let a forge on the internet reach a coordinator that stays private, give the proxy a public
name that serves `/hooks` and nothing else, and keep the API on a private name or network:

* pass the body through unchanged (the signature is over its bytes: no rewriting, no
  re-encoding);
* limit it (5 MB is more than any push event);
* its own location, so the API's paths answer 404 on the public name.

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

A verified push only makes the daemon poll the repo sooner, so a webhook can't start anything
polling wouldn't.

### Exposing the whole API

A CI on the internet that runs `jigworks submit` (GitHub-hosted Actions, say), or developers
off your network, need the API itself on a public name. Every route then answers anyone, so
this is what the coordinator does about callers it doesn't know (decision 0027):

* **Every route needs a credential** except `/healthz` and `/readyz` (up or down), the
  dashboard's empty page frames and files under `/ui`, the login pages (with `auth:`), the
  station proxy's refusals and `/hooks` (its signature). There is no `/docs`, `/redoc` or
  `/openapi.json` over TCP: the document is in the repository.
* **Bodies are capped before anything reads them**: 1 MiB, 5 MiB for `/hooks`, answered `413`.
  The station proxy's artifact uploads check their grant and their size cap instead, and are
  streamed, never held. Your proxy may cap them too (`request_body` in Caddy,
  `client_max_body_size` in nginx), as long as uploads to the proxy's `.../artifacts/...`
  paths fit: images go there.
* **`/hooks` refuses with one answer** whether the repo is unknown, has no `webhook_secret` or
  the signature is wrong; the coordinator's log says which.
* **Tokens, sessions, grants and device codes are 256-bit random**, compared in constant time.
  There's no rate limit: guessing one isn't feasible.
* **Starting a login needs no credential**, so a full table of pending logins drops the oldest
  rather than refusing new ones.

Set `auth.public_url` to the public name, or logins and the browser's CSRF check fail. The
device login (`jigworks login`) can be used for phishing, like every device flow: someone
starts one and sends you its link. Its page says to approve only a code you just saw in your
own terminal; tell your users the same.

The reference bench uses [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) for its
public name (`sudo tailscale funnel --bg 8780`; to go back to the tailnet only, `sudo tailscale
funnel reset`, which clears the shared serve configuration too, then `sudo tailscale serve --bg
8780`): one way to get a name and a certificate, not a requirement.

## Backups

```sh
jigworks backup                         # jigworks-backup-<host>-<time>.tgz here
jigworks backup -o /backups/jw.tgz
jigworks backup -o - | age -r age1... > jw-$(date +%F).tgz.age
```

A tar.gz of everything the home must keep (the list is in
[Operating](operating.md#backups-disk-and-the-index)), taken **online**: the daemon keeps
running. Jigworks writes its files by atomic replace, so each one is a whole version, and
append-only logs (the audit log, stations' histories) are cut at their last complete line.
Its first member, `MANIFEST.json`, records the Jigworks version, the time, the host, the
index's backend (never its URL), the run count, the index's counts, each audit file's length
and last line's hash, and a sha256 per file.

| Option | |
| --- | --- |
| `-o FILE` | Written as `FILE.partial` (0600), renamed when complete. Not inside the home |
| `-o -` | To stdout, for a pipe (refused on a terminal) |
| `--no-secrets` | Leave out the secrets' values (`secrets/*/*.value`); the manifest says so. Set them again after a restore. Everything else stays in: tokens' hashes, agents' keys, login pins and `config.yaml`, which warns (on stderr and in the manifest) if it holds a credential itself rather than `env:NAME` |
| `--with-artifacts` | Also `artifacts/` (build outputs; large, and rebuilt by rerunning) |

Never in a backup: the index (it's derived, and a dump would bring back another machine's
queue and leases: a restore rebuilds it), sockets, locks, caches, `work/`. A backup holds
tokens' hashes, agents' keys and, unless `--no-secrets`, secrets' values: **encrypt it**
before it leaves the machine. Jigworks doesn't; `age` or `gpg` in the pipe does.

[`deploy/systemd/jigworks-backup.timer`](https://github.com/jigworks-dev/jigworks/blob/main/deploy/systemd/jigworks-backup.timer)
and its service take one a day into `/var/lib/jigworks-backups`, keep the newest `KEEP` (14;
at least 1) finished archives, delete `.partial` files a failed run left after a day, and
encrypt each with `age` when `AGE_RECIPIENT` is set in `/etc/jigworks/backup.env`. Copy
them off the machine with whatever you already use; a backup on the same disk isn't one. In a
container: `docker exec jigworks jigworks backup -o - > jw.tgz`.

## Restore

Run it as the service runs: the service's user (or the files come back owned by root and the
service can't read them) and its environment (or, without `JIGWORKS_INDEX_URL`, it restores
into a SQLite index the service never reads). `systemd-run` gives it both:

```sh
sudo systemctl stop jigworks             # nothing may write the home meanwhile
sudo systemd-run --pipe --wait --quiet -p User=jigworks -p Group=jigworks -p UMask=0077 \
  -p EnvironmentFile=/etc/jigworks/env -E JIGWORKS_HOME=/var/lib/jigworks \
  /opt/jigworks/bin/jigworks restore - < jw.tgz
#   encrypted: age -d -i key.txt jw.tgz.age | sudo systemd-run --pipe ... restore -
sudo systemctl start jigworks
```

In a container, the same image with the same volume and environment, the daemon's container
stopped (as `tests/bench/restore_drill.sh` does):

```sh
docker stop jigworks
docker run --rm -i -v jigworks:/var/lib/jigworks --env-file jigworks.env \
  ghcr.io/jigworks-dev/jigworks:0.16 restore - < jw.tgz
docker start jigworks
```

`jigworks.env` holds what the daemon's container gets (`JIGWORKS_INDEX_URL=...`, mode 0600);
with `JIGWORKS_INDEX_URL_FILE`, mount the same secret file instead.

Into an **empty** home and index: it refuses (exit 2) a home with any of the files a backup
keeps, or an index database with any Jigworks table, and while a daemon runs on the home.
`--force` empties both first: the home's kept files and every Jigworks table go.

In order, it:

1. extracts into a staging directory inside the home, refusing absolute names, `..`, links
   and devices (tarfile's `data` filter, and a check of its own), and any file outside the
   paths a backup keeps (the list above, an inventory inside the home that the manifest names,
   `external/N/`, and `artifacts/` with `--with-artifacts`: never the index, `work/` or a
   cache), and checks every file's sha256 against the manifest. A bad archive puts nothing in
   place (exit 1);
2. checks that nothing in the home is in the way (a directory where a file goes, or the
   reverse: exit 2, nothing changed), then moves the files in (copying them if the staging
   directory and their place are on different file systems), and sets owner-only modes on
   `audit/`, `secrets/`, `auth/`, `agents/`, `tokens.json` and `config.yaml`. If a move fails
   midway (a full disk), it says "home partially restored" and what failed (exit 1): fix it
   and restore again with `--force`;
3. finishes as `error` the runs that were queued or running when the backup was taken
   ("interrupted: restored from a backup taken at ..."): their processes are gone;
4. rebuilds the index from `results/`, refills the audit log's index and verifies its chain;
5. compares the index's counts with the manifest's (allowing for runs that wrote while the
   backup was taken);
6. records `home.restored` in the audit log.

Any failed check exits 1 and says which. If `home.restored` can't be recorded, the home stays
restored, and the command says so and exits 1. An inventory that lived outside the home is
restored under `<home>/external/`; the command says where to put it back.

The index is new: the poller's memory of which commits it saw is gone, so the first poll of
each repo records where its refs are and starts nothing.

## The restore drill

A backup you haven't restored is a hope. `tests/bench/restore_drill.sh` restores one on another
host the way a real recovery would: the image, a fresh PostgreSQL container (Docker or Podman),
`jigworks restore`, the daemon with `--no-poll`, then `/readyz`, the counts against the
manifest, `audit verify`, the stations (drained and quarantined ones must still be), and a
token you name.

```sh
tests/bench/restore_drill.sh jw-2026-12-13.tgz.age --identity ~/.age/drill.txt \
  --image ghcr.io/jigworks-dev/jigworks:0.16 --token-file ~/.config/jigworks/drill-token
```

The token comes from a file (or `JIGWORKS_DRILL_TOKEN`) and the database password goes to the
containers through `--env-file`, so neither shows in a process list.

It writes `restore-drill-<date>.json` (the checks, the counts, each step's seconds) and tears
everything down (`--keep` leaves it up to look around). Run it after each upgrade and at least
once a quarter. CI runs the same drill in-process on SQLite and PostgreSQL
(`tests/integration/test_restore_drill.py`).

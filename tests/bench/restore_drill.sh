#!/usr/bin/env bash
# The restore drill (decision 0017, section 3.11; success criterion 8): restore a coordinator's
# backup on another host, with the image and a fresh PostgreSQL, start it, and check it.
#
# Usage: tests/bench/restore_drill.sh BACKUP [options]
#   BACKUP               a `jigworks backup` archive (.tgz), or one encrypted with age (.age)
#   --identity FILE      age identity to decrypt it with
#   --image IMAGE        default ghcr.io/jigworks-dev/jigworks:latest
#   --token-file FILE    a file holding a token from the backed-up home (or JIGWORKS_DRILL_TOKEN
#                        in the environment): it must authenticate after the restore
#   --inventory DIR      the lab inventory, if config.yaml's was outside the home
#   --port PORT          the API's port on this host's loopback (default 18470)
#   --out DIR            where restore-drill-<date>.json goes (default .)
#   --keep               leave the containers and volume up (then tear them down yourself)
#   --limits "ARGS"      each container's limits (default "--cpus 2 --memory 2g"; "" for none)
# Needs docker or podman (ENGINE=podman to choose), python3 and curl; age with --identity.
# Writes restore-drill-<date>.json with the counts, the checks and how long each step took.
# Secrets (the token, the database password) never go on a command line: files and --env-file.
set -euo pipefail
umask 077

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

BACKUP=""
IDENTITY=""
IMAGE="ghcr.io/jigworks-dev/jigworks:latest"
TOKEN="${JIGWORKS_DRILL_TOKEN:-}"
INVENTORY=""
PORT=18470
OUT="."
KEEP=0
LIMITS="--cpus 2 --memory 2g"
while [ $# -gt 0 ]; do
  case "$1" in
    --identity) IDENTITY="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --token-file) TOKEN="$(cat "$2")"; shift 2 ;;
    --inventory) INVENTORY="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    --limits) LIMITS="$2"; shift 2 ;;
    -h | --help) usage ;;
    -*) echo "unknown option $1" >&2; usage ;;
    *) [ -z "$BACKUP" ] || usage; BACKUP="$1"; shift ;;
  esac
done
[ -n "$BACKUP" ] || usage
read -r -a LIM <<< "$LIMITS"
[ -f "$BACKUP" ] || { echo "no such file: $BACKUP" >&2; exit 2; }

ENGINE="${ENGINE:-$(command -v podman || command -v docker || true)}"
[ -n "$ENGINE" ] || { echo "needs docker or podman" >&2; exit 2; }

TAG="jw-drill-$$"
NET="$TAG-net"
PG="$TAG-pg"
JW="$TAG-jw"
VOL="$TAG-home"
WORK="$(mktemp -d)"
PGPASS="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
# the password and the URL holding it go to the containers through --env-file (0600, in WORK)
printf 'POSTGRES_USER=jigworks\nPOSTGRES_DB=jigworks\nPOSTGRES_PASSWORD=%s\n' "$PGPASS" > "$WORK/pg.env"
printf 'JIGWORKS_INDEX_URL=postgresql+psycopg://jigworks:%s@%s:5432/jigworks\n' "$PGPASS" "$PG" \
  > "$WORK/jw.env"

cleanup() {
  if [ "$KEEP" = 1 ]; then
    echo "kept: containers $JW $PG, volume $VOL, network $NET"
  else
    "$ENGINE" rm -f "$JW" "$PG" >/dev/null 2>&1 || true
    "$ENGINE" volume rm -f "$VOL" >/dev/null 2>&1 || true
    "$ENGINE" network rm "$NET" >/dev/null 2>&1 || true
  fi
  rm -rf "${WORK:?}"
}
trap cleanup EXIT

now() { python3 -c 'import time; print(f"{time.monotonic():.3f}")'; }
since() { python3 -c "import sys; print(f'{float(sys.argv[2]) - float(sys.argv[1]):.1f}')" "$1" "$(now)"; }
step() { echo "== $*"; }

T_ALL=$(now)

step "the archive"
T=$(now)
if [ -n "$IDENTITY" ]; then
  age -d -i "$IDENTITY" -o "$WORK/backup.tgz" "$BACKUP"
else
  cp "$BACKUP" "$WORK/backup.tgz"
fi
tar -xzOf "$WORK/backup.tgz" MANIFEST.json > "$WORK/manifest.json"
D_ARCHIVE=$(since "$T")

step "a fresh PostgreSQL ($ENGINE)"
T=$(now)
"$ENGINE" network create "$NET" >/dev/null
"$ENGINE" run -d --name "$PG" ${LIM[@]+"${LIM[@]}"} --network "$NET" --env-file "$WORK/pg.env" docker.io/library/postgres:16 >/dev/null
for _ in $(seq 1 60); do
  if "$ENGINE" exec "$PG" pg_isready -U jigworks -h 127.0.0.1 >/dev/null 2>&1; then break; fi
  sleep 1
done
"$ENGINE" exec "$PG" pg_isready -U jigworks -h 127.0.0.1 >/dev/null
D_POSTGRES=$(since "$T")

INV_ARGS=()
DAEMON_INV=()
if [ -n "$INVENTORY" ]; then
  INV_ARGS=(-v "$(cd "$INVENTORY" && pwd):/etc/jigworks/lab:ro")
  DAEMON_INV=(--inventory /etc/jigworks/lab)
fi

step "jigworks restore"
T=$(now)
set +e
"$ENGINE" run --rm -i ${LIM[@]+"${LIM[@]}"} --network "$NET" -v "$VOL:/var/lib/jigworks" \
  --env-file "$WORK/jw.env" "$IMAGE" restore --json - \
  < "$WORK/backup.tgz" > "$WORK/restore.json"
RESTORE_RC=$?
set -e
D_RESTORE=$(since "$T")
echo "restore exit $RESTORE_RC"

step "the daemon"
T=$(now)
# a restored copy must not write into the original's bucket (images before 0.16.1 lack the
# option; their mirror can't read the original's key files, so it uploads nothing)
NO_MIRROR=()
if "$ENGINE" run --rm "$IMAGE" daemon --help 2>/dev/null | grep -q -- --no-mirror; then
  NO_MIRROR=(--no-mirror)
fi
"$ENGINE" run -d --name "$JW" ${LIM[@]+"${LIM[@]}"} --network "$NET" -v "$VOL:/var/lib/jigworks" ${INV_ARGS[@]+"${INV_ARGS[@]}"} \
  --env-file "$WORK/jw.env" -p "127.0.0.1:$PORT:8470" \
  "$IMAGE" daemon --no-poll ${NO_MIRROR[@]+"${NO_MIRROR[@]}"} --listen 0.0.0.0:8470 ${DAEMON_INV[@]+"${DAEMON_INV[@]}"} >/dev/null
READY=0
for _ in $(seq 1 120); do
  if curl -fsS "http://127.0.0.1:$PORT/readyz" > "$WORK/readyz.json" 2>/dev/null; then
    READY=1
    break
  fi
  sleep 1
done
D_READY=$(since "$T")
[ "$READY" = 1 ] || "$ENGINE" logs "$JW" | tail -n 50

step "checks"
set +e
"$ENGINE" exec "$JW" jigworks audit verify --json > "$WORK/audit.json"
AUDIT_RC=$?
"$ENGINE" exec "$JW" jigworks lab list --json ${DAEMON_INV[@]+"${DAEMON_INV[@]}"} > "$WORK/stations.json"
STATIONS_RC=$?
TOKEN_STATUS=null
if [ -n "$TOKEN" ]; then
  printf 'Authorization: Bearer %s\n' "$TOKEN" > "$WORK/auth-header"  # curl -H @file: not argv
  TOKEN_STATUS=$(curl -s -o /dev/null -w '%{http_code}' \
    -H "@$WORK/auth-header" "http://127.0.0.1:$PORT/status")
fi
set -e

DATE="$(date -u +%Y-%m-%dT%H%M%SZ)"
REPORT="$OUT/restore-drill-$DATE.json"
# values reach Python through the environment, never pasted into its source
WORK="$WORK" REPORT="$REPORT" IMAGE="$IMAGE" ENGINE="$ENGINE" TOKEN_STATUS="$TOKEN_STATUS" \
RESTORE_RC="$RESTORE_RC" READY="$READY" AUDIT_RC="$AUDIT_RC" STATIONS_RC="$STATIONS_RC" \
D_ARCHIVE="$D_ARCHIVE" D_POSTGRES="$D_POSTGRES" D_RESTORE="$D_RESTORE" D_READY="$D_READY" \
D_TOTAL="$(since "$T_ALL")" python3 - <<'PY'
import json, os, sys, tarfile
from pathlib import Path

env = os.environ
work, report = Path(env["WORK"]), Path(env["REPORT"])
KEPT = ("drained", "quarantined")  # the states a restore keeps (the rest come back ready)


def load(name):
    try:
        return json.loads((work / name).read_text())
    except (OSError, ValueError):
        return None


def kept_states():
    """Each station's last state in the archive's histories, if it's one a restore keeps."""
    out = {}
    with tarfile.open(work / "backup.tgz", "r:gz") as tar:
        for m in tar:
            parts = m.name.split("/")
            if len(parts) != 4 or parts[:2] != ["results", "stations"] or parts[3] != "history.jsonl":
                continue
            last = None
            for line in tar.extractfile(m).read().decode().splitlines():
                try:
                    last = json.loads(line).get("to") or last
                except ValueError:
                    continue
            if last in KEPT:
                out[parts[2].replace("__", "/")] = last
    return out


manifest = load("manifest.json") or {}
restore = (load("restore.json") or {}).get("data") or {}
stations = (load("stations.json") or {}).get("data")
want = kept_states()
got = {s["id"]: s["state"] for s in stations or []}
state_mismatches = {
    sid: {"expected": w, "got": got.get(sid)} for sid, w in want.items() if got.get(sid) != w
}
token = None if env["TOKEN_STATUS"] == "null" else int(env["TOKEN_STATUS"] or 0)
checks = {
    "restore": env["RESTORE_RC"] == "0",
    "ready": env["READY"] == "1",
    "counts": not restore.get("mismatches"),
    "audit_verify": env["AUDIT_RC"] == "0",
    "home_restored": bool(restore.get("audit_recorded")),
    "stations": env["STATIONS_RC"] == "0",
    "station_states": env["STATIONS_RC"] == "0" and not state_mismatches,
    "token": None if token is None else token == 200,
}
out = {
    "backup": {k: manifest.get(k) for k in ("created", "hostname", "version", "runs", "index_backend")},
    "image": env["IMAGE"],
    "engine": env["ENGINE"],
    "counts": {"expected": manifest.get("counts"), "restored": restore.get("counts")},
    "mismatches": restore.get("mismatches"),
    "settled": restore.get("settled"),
    "stations": stations,
    "station_states": {"kept": want, "mismatches": state_mismatches},
    "checks": checks,
    "ok": all(v is not False for v in checks.values()),
    "seconds": {
        k: float(env[f"D_{k.upper()}"]) for k in ("archive", "postgres", "restore", "ready", "total")
    },
}
report.write_text(json.dumps(out, indent=2) + "\n")
print(json.dumps(out["checks"]))
print(f"report: {report}")
sys.exit(0 if out["ok"] else 1)
PY

#!/usr/bin/env bash
# The restore drill (decision 0017, section 3.11; success criterion 8): restore a coordinator's
# backup on another host, with the image and a fresh PostgreSQL, start it, and check it.
#
# Usage: tests/bench/restore_drill.sh BACKUP [options]
#   BACKUP               a `jigworks backup` archive (.tgz), or one encrypted with age (.age)
#   --identity FILE      age identity to decrypt it with
#   --image IMAGE        default ghcr.io/jigworks-dev/jigworks:latest
#   --token TOKEN        a token from the backed-up home: it must authenticate after the restore
#   --inventory DIR      the lab inventory, if config.yaml's was outside the home
#   --port PORT          the API's port on this host's loopback (default 18470)
#   --out DIR            where restore-drill-<date>.json goes (default .)
#   --keep               leave the containers and volume up (then tear them down yourself)
# Needs docker or podman (ENGINE=podman to choose), python3 and curl; age with --identity.
# Writes restore-drill-<date>.json with the counts, the checks and how long each step took.
set -euo pipefail

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

BACKUP=""
IDENTITY=""
IMAGE="ghcr.io/jigworks-dev/jigworks:latest"
TOKEN="${JIGWORKS_DRILL_TOKEN:-}"
INVENTORY=""
PORT=18470
OUT="."
KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --identity) IDENTITY="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --inventory) INVENTORY="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    -h | --help) usage ;;
    -*) echo "unknown option $1" >&2; usage ;;
    *) [ -z "$BACKUP" ] || usage; BACKUP="$1"; shift ;;
  esac
done
[ -n "$BACKUP" ] || usage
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
URL="postgresql+psycopg://jigworks:${PGPASS}@${PG}:5432/jigworks"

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
"$ENGINE" run -d --name "$PG" --network "$NET" \
  -e POSTGRES_USER=jigworks -e POSTGRES_DB=jigworks -e POSTGRES_PASSWORD="$PGPASS" \
  postgres:16 >/dev/null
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
"$ENGINE" run --rm -i --network "$NET" -v "$VOL:/var/lib/jigworks" \
  -e JIGWORKS_INDEX_URL="$URL" "$IMAGE" restore --json - \
  < "$WORK/backup.tgz" > "$WORK/restore.json"
RESTORE_RC=$?
set -e
D_RESTORE=$(since "$T")
echo "restore exit $RESTORE_RC"

step "the daemon"
T=$(now)
"$ENGINE" run -d --name "$JW" --network "$NET" -v "$VOL:/var/lib/jigworks" ${INV_ARGS[@]+"${INV_ARGS[@]}"} \
  -e JIGWORKS_INDEX_URL="$URL" -p "127.0.0.1:$PORT:8470" \
  "$IMAGE" daemon --no-poll --listen 0.0.0.0:8470 ${DAEMON_INV[@]+"${DAEMON_INV[@]}"} >/dev/null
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
  TOKEN_STATUS=$(curl -s -o /dev/null -w '%{http_code}' \
    -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/status")
fi
set -e

DATE="$(date -u +%Y-%m-%dT%H%M%SZ)"
REPORT="$OUT/restore-drill-$DATE.json"
python3 - "$WORK" "$REPORT" <<PY
import json, sys
from pathlib import Path

work, report = Path(sys.argv[1]), Path(sys.argv[2])

def load(name):
    try:
        return json.loads((work / name).read_text())
    except (OSError, ValueError):
        return None

manifest = load("manifest.json") or {}
restore = (load("restore.json") or {}).get("data") or {}
stations = (load("stations.json") or {}).get("data")
token = None if "$TOKEN_STATUS" == "null" else int("$TOKEN_STATUS")
checks = {
    "restore": $RESTORE_RC == 0,
    "ready": $READY == 1,
    "counts": not restore.get("mismatches"),
    "audit_verify": $AUDIT_RC == 0,
    "home_restored": bool(restore.get("audit_recorded")),
    "stations": $STATIONS_RC == 0,
    "token": None if token is None else token == 200,
}
out = {
    "backup": {k: manifest.get(k) for k in ("created", "hostname", "version", "runs", "index_backend")},
    "image": "$IMAGE",
    "engine": "$ENGINE",
    "counts": {"expected": manifest.get("counts"), "restored": restore.get("counts")},
    "mismatches": restore.get("mismatches"),
    "settled": restore.get("settled"),
    "stations": stations,
    "checks": checks,
    "ok": all(v is not False for v in checks.values()),
    "seconds": {
        "archive": $D_ARCHIVE,
        "postgres": $D_POSTGRES,
        "restore": $D_RESTORE,
        "ready": $D_READY,
        "total": $(since "$T_ALL"),
    },
}
report.write_text(json.dumps(out, indent=2) + "\n")
print(json.dumps(out["checks"]))
print(f"report: {report}")
sys.exit(0 if out["ok"] else 1)
PY

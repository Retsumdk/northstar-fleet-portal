#!/usr/bin/env bash
# The cold-clone rehearsal's end-to-end step: boot the built app on a fresh database and drive
# the primary flow over HTTP (tests/e2e/primary_flow.py). No browser download, no network.
#
#   bash tests/e2e/run_e2e.sh          # honours $PORT, defaults to 8000
#
# Exits 0 only when every check in primary_flow.py passed.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
cd "$ROOT" || exit 1

PORT="${PORT:-8000}"
WORK="$(mktemp -d)"
export DATABASE_URL="sqlite+pysqlite:///$WORK/e2e.db"
export SAMSARA_WEBHOOK_SECRET="e2e-shared-secret"
export JWT_SECRET="e2e-jwt-secret-long-enough-for-hs256"
export BLOB_DIR="$WORK/blobs"
export ARCHIVE_DIR="$WORK/archive"
export SMS_PROVIDER="recording"
export E2E_BASE="http://127.0.0.1:$PORT"

PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

cleanup() {
  if [ -n "${SERVER_PID:-}" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

"$PY" -m backend.app.cli create-user \
  --email manager@northstar.test --password manager-password-1 \
  --name "Dana Whitfield" --role fleet_manager >/dev/null 2>&1 || {
    echo "RESULT: FAIL: could not seed the manager account"; exit 1; }

"$PY" -m uvicorn backend.app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning \
  >"$WORK/server.log" 2>&1 &
SERVER_PID=$!

"$PY" "$HERE/primary_flow.py"
STATUS=$?
if [ "$STATUS" -ne 0 ] && [ -s "$WORK/server.log" ]; then
  echo "--- server log (tail) ---"
  tail -30 "$WORK/server.log"
fi
exit "$STATUS"

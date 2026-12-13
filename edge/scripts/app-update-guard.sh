#!/bin/bash
# Persistent rollback guard launcher (see timelapse-app-update-guard.service).
# Deliberately tiny and stable: it only locates the trusted guard copy that
# the known-good agent wrote into the recovery directory before installing
# a candidate release, and execs it. It never imports candidate code.
set -euo pipefail

PENDING="${TIMELAPSE_PENDING_UPDATE:-/opt/timelapse/edge/.timelapse-update-pending.json}"
[[ -f "$PENDING" ]] || exit 0

RECOVERY_DIR="$(/usr/bin/python3 - "$PENDING" << 'PY'
import json, sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
    print(payload.get("recovery_dir") or "")
except Exception:
    print("")
PY
)"

# Only the documented recovery layout is trusted.
case "$RECOVERY_DIR" in
    */timelapse_update_recovery/app-*) ;;
    *) echo "app-update-guard: untrusted recovery_dir, refusing" >&2; exit 1 ;;
esac

RUNNER="$RECOVERY_DIR/run_guard.py"
[[ -f "$RUNNER" ]] || { echo "app-update-guard: guard runner missing: $RUNNER" >&2; exit 1; }

PYTHON="/opt/timelapse/venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="/usr/bin/python3"
exec "$PYTHON" "$RUNNER" "$PENDING"

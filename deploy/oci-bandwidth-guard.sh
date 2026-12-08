#!/usr/bin/env bash
set -euo pipefail

MAX_TX_GB="${MAX_TX_GB:-8000}"
CONTAINER_NAME="${CONTAINER_NAME:-gtfs-studio}"
LOG_FILE="${LOG_FILE:-/var/log/gtfs-bandwidth-guard.log}"
DRY_RUN=0

if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=1
fi

if ! command -v vnstat >/dev/null 2>&1; then
    echo "vnstat not found; skipping check." >&2
    exit 1
fi

VNSTAT_JSON="$(vnstat --json m)"

TX_GIB="$(python3 -c '
import json, sys
data = json.loads(sys.stdin.read())
interfaces = data.get("interfaces") or []
if not interfaces:
    print("0.00")
    sys.exit(0)
months = (interfaces[0].get("traffic") or {}).get("month") or []
if not months:
    print("0.00")
    sys.exit(0)
latest = months[-1]
tx_bytes = float(latest.get("tx", 0))
print(f"{tx_bytes / (1024 ** 3):.2f}")
' <<< "$VNSTAT_JSON")"

TIMESTAMP="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
STATUS_LINE="$TIMESTAMP monthly_tx_gib=$TX_GIB limit_gib=$MAX_TX_GB container=$CONTAINER_NAME"

EXCEEDED="$(python3 -c "print(1 if float('$TX_GIB') >= float('$MAX_TX_GB') else 0)")"

if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[DRY-RUN] $STATUS_LINE exceeded=$EXCEEDED"
    exit 0
fi

if [[ "$EXCEEDED" -eq 1 ]]; then
    echo "$STATUS_LINE ACTION=STOPPING_CONTAINER" | tee -a "$LOG_FILE"
    if command -v docker >/dev/null 2>&1; then
        docker stop "$CONTAINER_NAME" || true
    fi
else
    echo "$STATUS_LINE ACTION=OK" >> "$LOG_FILE" 2>/dev/null || true
fi

#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

unset VIRTUAL_ENV
unset PYTHONHOME

export PYTHONPATH="$ROOT"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
export PROMETHEUS_URL="${PROMETHEUS_URL:-http://127.0.0.1:9091}"

# Native carbon mode; do not consume legacy provider snapshots.
unset ELECTRICITY_MAPS_TOKEN CARBONFLOW_ACTUAL_FEED CARBONFLOW_FORECAST_FEED
export CARBONFLOW_CARBON_MODE=native

# Always enforce safe local application mode.
export CARBONFLOW_CONTROLLED_MODE="${CARBONFLOW_CONTROLLED_MODE:-preview}"
export CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS=0

test -x .venv/bin/python

if [[ ! -r "$HOME/.config/carbonflow-edge/admin.json" ]]; then
    echo "STOP: Administrator credentials are not configured."
    exit 1
fi

for PORT in 8002 8004
do
    if [[ -n "$(ss -H -ltn "sport = :$PORT")" ]]; then
        echo "STOP: Port $PORT is already occupied."
        exit 1
    fi
done

curl --noproxy '*' \
    --fail --silent --show-error \
    --max-time 5 \
    "${PROMETHEUS_URL%/}/-/ready"

echo
echo "Starting CarbonFlow-Edge..."
echo "Execution mode: $CARBONFLOW_CONTROLLED_MODE"
echo "Experimental execution: DISABLED"
echo "Dashboard: https://localhost:8004/auth/login"
echo "Press Ctrl+C to stop the server."

exec ./.venv/bin/python -m uvicorn \
    backend.app.secure_entrypoint:app \
    --host 127.0.0.1 \
    --port 8004 \
    --ssl-certfile "$ROOT/.carbonflow-tls/server.crt" \
    --ssl-keyfile "$ROOT/.carbonflow-tls/server.key" \
    --workers 1 \
    --no-proxy-headers \
    --no-server-header \
    --limit-concurrency 32 \
    --timeout-keep-alive 5

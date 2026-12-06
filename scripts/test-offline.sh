#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
if [[ "$PYTHON_BIN" == */* ]]; then
    [[ "$PYTHON_BIN" == /* ]] || PYTHON_BIN="$PWD/$PYTHON_BIN"
else
    PYTHON_BIN="$(command -v "$PYTHON_BIN")"
fi
TEST_HOME="$(mktemp -d)"
trap 'rm -rf "$TEST_HOME"' EXIT
umask 077
mkdir -p "$TEST_HOME/.config/carbonflow-edge"
printf 'offline-test' > "$TEST_HOME/.config/carbonflow-edge/mysql-app-password"
export HOME="$TEST_HOME" CARBONFLOW_RUNTIME_MODE=kubernetes CARBONFLOW_DB_HOST=127.0.0.1 CARBONFLOW_DB_PORT=1
export CARBONFLOW_DB_PASSWORD_FILE="$TEST_HOME/.config/carbonflow-edge/mysql-app-password" CARBONFLOW_DB_CA_FILE=/etc/ssl/certs/ca-certificates.crt
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
unset CARBONFLOW_NATIVE_DB CARBONFLOW_CARBON_MODE KUBECONFIG CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS ELECTRICITY_MAPS_TOKEN CARBONFLOW_ACTUAL_FEED CARBONFLOW_FORECAST_FEED
"$PYTHON_BIN" -m pytest "$@"

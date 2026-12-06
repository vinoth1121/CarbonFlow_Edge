#!/usr/bin/env bash
# Run on actual laptop. No cluster mutation, deployment, workload creation or battery drain.
set -uo pipefail
umask 077
cd "$(dirname "$0")/.."
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
if [[ "$PYTHON_BIN" == */* ]]; then
    [[ "$PYTHON_BIN" == /* ]] || PYTHON_BIN="$PWD/$PYTHON_BIN"
else
    PYTHON_BIN="$(command -v "$PYTHON_BIN")" || exit 1
fi
[[ -x "$PYTHON_BIN" ]] || { echo 'Python environment unavailable'; exit 1; }
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != '--benchmarks' ) ]]; then
    echo 'Usage: scripts/validate-completion.sh [--benchmarks]'; exit 2
fi
OUT=$(mktemp -d "$HOME/CarbonFlow-Commissioning-XXXXXX") || exit 1
export CARBONFLOW_CONTROLLED_MODE=preview CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS=0 CARBONFLOW_CARBON_MODE=native
unset ELECTRICITY_MAPS_TOKEN CARBONFLOW_ACTUAL_FEED CARBONFLOW_FORECAST_FEED
printf 'check\texit_code\n' > "$OUT/status.tsv"
run() {
    local label="$1" rc=0; shift
    "$@" > "$OUT/$label.log" 2>&1 || rc=$?
    printf '%s\t%s\n' "$label" "$rc" >> "$OUT/status.tsv"
    echo "$label: exit $rc"
}
run native_status "$PYTHON_BIN" -m tools.native_carbon status
run native_backtest "$PYTHON_BIN" -m tools.native_carbon backtest --region IN-SO
run offline_tests env PYTHON_BIN="$PYTHON_BIN" bash scripts/test-offline.sh -q
run host_preflight "$PYTHON_BIN" -m tools.edge_preflight
run node_inventory "$PYTHON_BIN" -m tools.edge_node_inventory
run health_check bash scripts/health-check.sh
run synthetic_policy "$PYTHON_BIN" -m tools.edge_simulation --cases 200 --output "$OUT/synthetic-policy.json"
if [[ "${1:-}" == '--benchmarks' ]]; then
    echo 'Running bounded host experiments; no Kubernetes workloads.'
    run cpu_benchmark "$PYTHON_BIN" -m tools.edge_benchmark --samples 100 --repeats 3 --output "$OUT/cpu.json"
    run gpu_benchmark "$PYTHON_BIN" -m tools.edge_gpu_benchmark --samples 20 --size 128 --output "$OUT/gpu.json"
    run cstate_benchmark "$PYTHON_BIN" -m tools.edge_cstate_experiment --seconds 5 --repeats 2 --output "$OUT/cstate.json"
fi
(cd "$OUT" && find . -maxdepth 1 -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS && sha256sum -c SHA256SUMS)
echo "Evidence: $OUT"
echo 'Exit codes alone do not certify physical measurements, live forecasts or production commissioning. Review the recorded scope and results.'

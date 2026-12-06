#!/usr/bin/env bash
# Bounded offline regression and host experiments. No live mutations, installs, or API calls.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
OUT="${1:-$HOME/carbonflow-validation-$(date +%Y%m%d-%H%M%S)}"
mkdir -m 700 "$OUT"
export PYTHON_BIN
sha256sum --quiet -c SHA256SUMS
bash scripts/test-offline.sh -q | tee "$OUT/regression.txt"
"$PYTHON_BIN" -m tools.edge_preflight > "$OUT/preflight.json"
"$PYTHON_BIN" -m tools.edge_simulation --cases 200 --output "$OUT/simulation.json"
"$PYTHON_BIN" -m tools.edge_collect --seconds 5 --interval 1 --output "$OUT/telemetry.json" | tee "$OUT/telemetry-status.jsonl"
"$PYTHON_BIN" -m tools.edge_benchmark --samples 100 --repeats 3 --output "$OUT/cpu-latency.json"
"$PYTHON_BIN" -m tools.edge_cstate_experiment --seconds 5 --repeats 2 --output "$OUT/cstates.json"
"$PYTHON_BIN" -m tools.edge_gpu_benchmark --output "$OUT/inference.json"
"$PYTHON_BIN" -m tools.edge_history_backup --output "$OUT/research-history.sqlite3"
echo "Validation evidence saved to $OUT. Unavailable sensors stay null; this is not live cluster validation."

#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
exec "$PYTHON_BIN" -m uvicorn backend.app.edge_demo:app --host 127.0.0.1 --port 8005 --workers 1 --no-proxy-headers --no-server-header --limit-concurrency 16

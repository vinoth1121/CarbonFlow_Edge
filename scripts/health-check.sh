#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "===== CARBONFLOW-EDGE HEALTH CHECK ====="

if [[ -n "$(ss -H -ltn 'sport = :8002')" ]]; then
    echo "FAIL: Original unprotected API port 8002 is open"
    exit 1
fi

echo "Original API port 8002: CLOSED"

LOGIN_STATUS="$(curl --cacert "$ROOT/.carbonflow-tls/ca.crt" --ipv4 --noproxy '*' \
    --silent --show-error \
    --max-time 5 \
    --output /dev/null \
    --write-out '%{http_code}' \
    https://localhost:8004/auth/login)"

test "$LOGIN_STATUS" = "200"

echo "Application login page: HEALTHY"

AUTH_STATUS="$(curl --cacert "$ROOT/.carbonflow-tls/ca.crt" --ipv4 --noproxy '*' \
    --silent --show-error \
    --max-time 5 \
    --output /dev/null \
    --write-out '%{http_code}' \
    https://localhost:8004/api/v1/workloads)"

test "$AUTH_STATUS" = "401"

echo "Anonymous workload access: BLOCKED"

curl --noproxy '*' \
    --fail --silent --show-error \
    --max-time 5 \
    "${PROMETHEUS_URL:-http://127.0.0.1:9091}/-/ready"

echo

./.venv/bin/python -m pip check

echo "APPLICATION HEALTH CHECK PASSED"

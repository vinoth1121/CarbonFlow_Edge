#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

unset VIRTUAL_ENV
unset PYTHONHOME

MODE="${1:---check}"
PYTHON_BIN="${PYTHON_BIN:-python3.14}"

if [[ "$MODE" != "--check" && "$MODE" != "--install" ]]; then
    echo "Usage: $0 [--check|--install]"
    exit 1
fi

test -s requirements.lock.txt

if [[ ! -x .venv/bin/python ]]; then

    if [[ "$MODE" != "--install" ]]; then
        echo "Python environment missing."
        echo "Run this script with --install to create it."
        exit 1
    fi

    if [[ -e .venv ]]; then
        echo "STOP: Existing incomplete environment requires review."
        exit 1
    fi

    "$PYTHON_BIN" -c \
        'import sys; assert sys.version_info[:3] == (3,14,4)'

    "$PYTHON_BIN" -m venv .venv

    ./.venv/bin/python -m pip install \
        -r requirements.lock.txt

else

    echo "Existing Python environment detected."
    echo "No dependencies will be reinstalled."

fi

./.venv/bin/python - <<'PY'
import subprocess
import sys
from pathlib import Path

assert sys.version_info[:3] == (3, 14, 4)

expected = {
    line.strip().casefold()
    for line in Path("requirements.lock.txt").read_text().splitlines()
    if line.strip() and not line.startswith("#")
}

result = subprocess.run(
    [sys.executable, "-m", "pip", "freeze", "--all"],
    capture_output=True,
    text=True,
    check=True,
)

actual = {
    line.strip().casefold()
    for line in result.stdout.splitlines()
    if line.strip() and not line.startswith("#")
}

assert actual == expected, (
    "Installed dependencies differ from the release snapshot"
)

print("Python version:", sys.version.split()[0])
print("Pinned dependencies verified:", len(expected))
PY

./.venv/bin/python -m pip check

echo "PYTHON ENVIRONMENT READY"

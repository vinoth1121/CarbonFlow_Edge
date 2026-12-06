#!/usr/bin/env bash
# Reuse original local environment without copying/reinstalling dependencies.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -x .venv/bin/python ]]; then
    echo "Existing environment ready: $PWD/.venv"
    exit 0
fi
if [[ -e .venv || -L .venv ]]; then
    echo "STOP: An incomplete .venv already exists. Inspect it before continuing." >&2
    exit 1
fi
if [[ $# -gt 1 ]]; then echo "Usage: $0 [existing-project-directory]" >&2; exit 2; fi
candidates=()
if [[ $# -eq 1 ]]; then candidates=("$1"); else candidates=("$HOME/carbon-aware-orchestrator (2)" "$HOME/carbon-aware-orchestrator"); fi
for root in "${candidates[@]}"; do
    if [[ -x "$root/.venv/bin/python" ]]; then
        env_path="$(cd "$root/.venv" && pwd -P)"
        ln -s -- "$env_path" .venv
        echo "Linked existing environment: $env_path"
        ./.venv/bin/python --version
        exit 0
    fi
done
echo "No original environment found. Supply its project directory or run scripts/setup-python.sh --install on a compatible Python 3.14.4 machine." >&2
exit 1

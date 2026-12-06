#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

./.venv/bin/python - "$ROOT" "$@" <<'PY'
import os
import signal
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
args = sys.argv[2:]

check_only = False

if args and args[0] == "--check":
    check_only = True
    args = args[1:]

if len(args) != 1 or not args[0].isdigit():
    raise SystemExit(
        "Usage: stop-local.sh [--check] PID"
    )

pid = int(args[0])

if pid <= 1:
    raise SystemExit("Invalid process ID")

# Open a process-specific descriptor to protect
# against PID reuse during shutdown.
fd = os.pidfd_open(pid)

try:
    proc = Path("/proc") / str(pid)

    assert proc.stat().st_uid == os.getuid(), (
        "Process belongs to another user"
    )

    cwd = (proc / "cwd").resolve()

    assert cwd == root, "Process belongs to another project"

    argv = [
        os.fsdecode(value)
        for value in (proc / "cmdline").read_bytes().split(b"\0")
        if value
    ]

    assert len(argv) >= 4

    executable = os.path.abspath(
        os.path.join(str(cwd), argv[0])
    )

    assert executable == str(root / ".venv/bin/python")

    assert argv[1:4] == [
        "-m",
        "uvicorn",
        "backend.app.secure_entrypoint:app",
    ], "Not the normal CarbonFlow-Edge server"

    assert argv[argv.index("--host") + 1] == "127.0.0.1"
    assert argv[argv.index("--port") + 1] == "8004"

    print("Verified CarbonFlow-Edge process:", pid)

    if check_only:

        print("Read-only process verification: PASSED")
        print("No signal sent")

    else:

        signal.pidfd_send_signal(fd, signal.SIGTERM)

        print("Graceful shutdown signal sent.")
        print("Run health-check.sh to confirm shutdown.")

finally:

    os.close(fd)
PY

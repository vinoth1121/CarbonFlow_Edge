"""
CarbonFlow-Edge Workload Reconciliation Worker.

Periodically checks Kubernetes execution states
and synchronizes active workloads with MySQL.

Initial implementation:
- Processes queued and running workloads.
- Supports one-time checks.
- Supports bounded automatic monitoring.
- Does not modify terminal workloads.
"""

import argparse
import time
import signal

from sqlalchemy import select

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload
from backend.app.services.workload_sync import sync_workload_status
from sqlalchemy.exc import SQLAlchemyError

from backend.app.services.submission_recovery import (
    recover_pending_reservations,
)

def reconcile_once():
    """
    Check active workloads and synchronize their status.
    """

    # Read active workload IDs from MySQL.
    with SessionLocal() as db:

        statement = (
            select(Workload.id)
            .where(
                Workload.status.in_(
                    ["queued", "running"]
                )
            )
            .order_by(Workload.created_at)
            .limit(25)
        )

        workload_ids = list(db.scalars(statement).all())

    if not workload_ids:
        print("No active workloads to synchronize.")
        return

    # Check each workload against Kubernetes.
    for workload_id in workload_ids:

        try:
            result = sync_workload_status(workload_id)

            print(
                f"Workload: {workload_id} | "
                f"Kubernetes: {result['kubernetes_status']} | "
                f"MySQL: {result['current_status']} | "
                f"Updated: {result['updated']}",
                flush=True,
            )

        except Exception as error:
            # Continue checking other workloads.
            # Do not expose credentials in error output.
            print(
                f"Synchronization failed for {workload_id}: "
                f"{type(error).__name__}",
                flush=True,
            )


def run_cycle(
    recovery_cursor: str | None = None,
) -> str | None:
    """
    Run normal reconciliation and automatic recovery.

    Temporary database errors must not terminate
    the continuous controller.
    """

    try:
        reconcile_once()

    except SQLAlchemyError as error:

        print(
            "Reconciliation database error: "
            f"{type(error).__name__}",
            flush=True,
        )

    try:
        return recover_pending_reservations(
            after_id=recovery_cursor,
            limit=10,
        )

    except SQLAlchemyError as error:

        print(
            "Recovery database error: "
            f"{type(error).__name__}",
            flush=True,
        )

        # Retain the cursor for the next cycle.
        return recovery_cursor


def main():
    parser = argparse.ArgumentParser(
        description="CarbonFlow-Edge workload reconciler"
    )

    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one reconciliation cycle",
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=3,
        help="Seconds between reconciliation cycles",
    )

    parser.add_argument(
        "--duration",
        type=float,
        default=120,
        help="Monitoring duration in seconds; 0 means continuous",
    )

    args = parser.parse_args()

    if args.interval <= 0:
        parser.error("Interval must be positive.")

    if args.duration < 0:
        parser.error("Duration cannot be negative.")

    print(
        "CarbonFlow-Edge Reconciler Started",
        flush=True,
    )

    if args.once:
        run_cycle()
        print(
            "One-time reconciliation completed.",
            flush=True,
        )
        return

    stop_requested = False
    recovery_cursor = None

    def handle_sigterm(signum, frame):
        nonlocal stop_requested
        stop_requested = True
        print(
            "Shutdown requested.",
            flush=True,
        )

    signal.signal(signal.SIGTERM, handle_sigterm)

    deadline = (
        None
        if args.duration == 0
        else time.monotonic() + args.duration
    )

    try:
        while not stop_requested:
            if (
                deadline is not None
                and time.monotonic() >= deadline
            ):
                break

            recovery_cursor = run_cycle(recovery_cursor)

            if stop_requested:
                break

            sleep_seconds = args.interval

            if deadline is not None:
                remaining = deadline - time.monotonic()
                sleep_seconds = min(
                    sleep_seconds,
                    max(0, remaining),
                )

            if sleep_seconds > 0:
                time.sleep(sleep_seconds)

    except KeyboardInterrupt:
        print(
            "\nMonitoring stopped by user.",
            flush=True,
        )

    finally:
        print(
            "CarbonFlow-Edge Reconciler Finished",
            flush=True,
        )


if __name__ == "__main__":
    main()

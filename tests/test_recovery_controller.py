
"""
Tests for automatic recovery controller integration.

No live MySQL or Kubernetes modifications.
"""

from unittest.mock import patch

from sqlalchemy.exc import SQLAlchemyError

from backend.app.services.workload_reconciler import (
    run_cycle,
)

from backend.app.services.submission_recovery import (
    recover_pending_reservations,
)


WORKLOAD_ID = "6700f7a0-8846-4831-9d37-1431c962e2f9"


def test_controller_runs_reconciliation_and_recovery():

    with (
        patch(
            "backend.app.services.workload_reconciler.reconcile_once"
        ) as reconcile,
        patch(
            "backend.app.services.workload_reconciler.recover_pending_reservations"
        ) as recover,
    ):

        recover.return_value = WORKLOAD_ID

        cursor = run_cycle()

        reconcile.assert_called_once()
        recover.assert_called_once_with(
            after_id=None,
            limit=10,
        )

        assert cursor == WORKLOAD_ID


def test_controller_survives_reconciliation_database_error():

    with (
        patch(
            "backend.app.services.workload_reconciler.reconcile_once"
        ) as reconcile,
        patch(
            "backend.app.services.workload_reconciler.recover_pending_reservations"
        ) as recover,
    ):

        reconcile.side_effect = SQLAlchemyError(
            "Temporary database error"
        )

        recover.return_value = None

        assert run_cycle() is None

        recover.assert_called_once()


def test_controller_preserves_cursor_after_recovery_error():

    with (
        patch(
            "backend.app.services.workload_reconciler.reconcile_once"
        ),
        patch(
            "backend.app.services.workload_reconciler.recover_pending_reservations"
        ) as recover,
    ):

        recover.side_effect = SQLAlchemyError(
            "Temporary database error"
        )

        assert run_cycle(WORKLOAD_ID) == WORKLOAD_ID


def test_recovery_scan_without_candidates():

    with (
        patch(
            "backend.app.services.submission_recovery.SessionLocal"
        ) as session,
        patch(
            "backend.app.services.submission_recovery.recover_reserved_workload"
        ) as recover,
    ):

        db = session.return_value.__enter__.return_value

        db.scalars.return_value.all.return_value = []

        assert recover_pending_reservations() is None

        recover.assert_not_called()


def test_recovery_scan_continues_after_workload_error():

    first_id = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
    second_id = WORKLOAD_ID

    with (
        patch(
            "backend.app.services.submission_recovery.SessionLocal"
        ) as session,
        patch(
            "backend.app.services.submission_recovery.recover_reserved_workload"
        ) as recover,
    ):

        db = session.return_value.__enter__.return_value

        db.scalars.return_value.all.return_value = [
            first_id,
            second_id,
        ]

        recover.side_effect = [
            RuntimeError("Simulated recovery failure"),
            {
                "recovered": True,
                "status": "queued",
            },
        ]

        cursor = recover_pending_reservations(
            limit=2
        )

        assert recover.call_count == 2
        assert cursor == second_id

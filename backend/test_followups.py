from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend import main
from backend.followups import FollowUpService
from backend.followup_worker import FollowUpWorker


class FollowUpServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "followups.sqlite3"
        self.service = FollowUpService(self.database_path)
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        self.phone = "+15555550199"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_hot_creates_immediate_counsellor_task_due_within_five_minutes(self) -> None:
        result = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now,
        )

        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["created_count"], 1)
        followup = result["followups"][0]
        self.assertEqual(followup["followup_type"], "counsellor_escalation_call")
        self.assertEqual(followup["scheduled_at"], "2026-12-15T10:00:00Z")
        self.assertEqual(followup["deadline_at"], "2026-12-15T10:05:00Z")
        self.assertEqual(followup["status"], "pending")
        self.assertIsNone(followup["completed_at"])

    def test_warm_creates_three_persisted_tasks_with_expected_timing(self) -> None:
        result = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now,
        )

        followups = result["followups"]
        self.assertEqual(result["created_count"], 3)
        self.assertEqual(
            [item["followup_type"] for item in followups],
            ["brochure_follow_up", "fee_reminder", "counsellor_follow_up"],
        )
        self.assertEqual(
            [item["scheduled_at"] for item in followups],
            [
                "2026-12-15T10:00:00Z",
                "2026-12-16T10:00:00Z",
                "2026-12-17T10:00:00Z",
            ],
        )
        self.assertEqual(
            followups[2]["condition_required_status"],
            "Follow Up Warm",
        )
        self.assertEqual(len(self.service.list_pending(self.phone)), 3)

    def test_cold_creates_only_one_gentle_reminder_after_seven_days(self) -> None:
        result = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now,
        )

        self.assertEqual(result["created_count"], 1)
        followup = result["followups"][0]
        self.assertEqual(
            followup["followup_type"],
            "gentle_admission_information_reminder",
        )
        self.assertEqual(followup["scheduled_at"], "2026-12-22T10:00:00Z")
        self.assertEqual(followup["status"], "pending")

    def test_repeated_generation_is_idempotent_and_records_persist(self) -> None:
        first = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now,
        )
        second = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now + timedelta(minutes=1),
        )

        restored_service = FollowUpService(self.database_path)
        self.assertEqual(first["created_count"], 3)
        self.assertEqual(second["status"], "already_scheduled")
        self.assertEqual(second["created_count"], 0)
        self.assertEqual(
            [item["id"] for item in first["followups"]],
            [item["id"] for item in second["followups"]],
        )
        self.assertEqual(len(restored_service.list_pending(self.phone)), 3)

    def test_progress_cancels_stale_warm_tasks_before_hot_escalation(self) -> None:
        warm = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now,
        )
        hot = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now + timedelta(hours=2),
        )

        self.assertEqual(hot["created_count"], 1)
        pending = self.service.list_pending(self.phone)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["followup_type"], "counsellor_escalation_call")
        connection = sqlite3.connect(self.database_path)
        try:
            cancelled_statuses = connection.execute(
                """
                SELECT DISTINCT status FROM followups
                WHERE normalized_phone = ? AND followup_type != ?
                """,
                ("15555550199", "counsellor_escalation_call"),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(cancelled_statuses, [("cancelled",)])

    def test_opt_out_cancels_pending_and_blocks_future_scheduling(self) -> None:
        self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now,
        )
        opt_out = self.service.set_opt_out(phone=self.phone, now=self.now)
        blocked = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now + timedelta(days=1),
        )

        self.assertEqual(opt_out["status"], "opted_out")
        self.assertEqual(opt_out["cancelled_count"], 1)
        self.assertEqual(blocked["status"], "opted_out")
        self.assertEqual(self.service.list_pending(self.phone), [])

    def test_cancellation_and_opt_out_are_isolated_per_contact(self) -> None:
        other_phone = "+15555550200"
        self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now,
        )
        self.service.generate_for_lead(
            phone=other_phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now,
        )

        self.assertEqual(self.service.cancel_pending(self.phone, self.now), 3)
        self.assertEqual(self.service.list_pending(self.phone), [])
        other_pending = self.service.list_pending(other_phone)
        self.assertEqual(len(other_pending), 1)
        self.assertEqual(
            other_pending[0]["followup_type"],
            "gentle_admission_information_reminder",
        )

        self.service.set_opt_out(phone=self.phone, now=self.now)
        blocked = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=self.now + timedelta(days=1),
        )
        self.assertEqual(blocked["status"], "opted_out")
        self.assertEqual(self.service.list_pending(other_phone), other_pending)

    def test_completed_cancelled_and_status_counts_are_read_only(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        followup_id = scheduled["followups"][0]["id"]
        worker_id = "analytics-worker"

        claimed = self.service.claim_due(
            worker_id=worker_id,
            now=self.now,
        )
        self.assertEqual(len(claimed), 1)
        self.service.mark_completed(
            followup_id,
            worker_id=worker_id,
            now=self.now,
        )

        cold = self.service.generate_for_lead(
            phone="+15555550200",
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now,
        )
        self.service.cancel_pending("+15555550200", now=self.now)
        completed = self.service.list_completed()
        cancelled = self.service.list_cancelled()
        counts = self.service.get_status_counts()

        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["status"], "completed")
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]["id"], cold["followups"][0]["id"])
        self.assertEqual(counts["completed"], 1)
        self.assertEqual(counts["cancelled"], 1)
        self.assertEqual(counts["pending"], 0)

    def test_status_temperature_mismatch_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.service.generate_for_lead(
                phone=self.phone,
                lead_temperature="HOT",
                lead_status="Follow Up Warm",
                now=self.now,
            )

    def test_existing_database_migrates_pending_tasks_for_worker_claims(self) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            connection.executescript(
                """
                CREATE TABLE followups (
                    id TEXT PRIMARY KEY,
                    generation_id TEXT NOT NULL,
                    normalized_phone TEXT NOT NULL,
                    contact_phone TEXT NOT NULL,
                    followup_type TEXT NOT NULL,
                    scheduled_at TEXT NOT NULL,
                    deadline_at TEXT,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'completed', 'cancelled')
                    ),
                    completed_at TEXT,
                    cancelled_at TEXT,
                    condition_required_status TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX one_pending_followup_per_type
                ON followups (normalized_phone, followup_type)
                WHERE status = 'pending';
                INSERT INTO followups (
                    id, generation_id, normalized_phone, contact_phone,
                    followup_type, scheduled_at, status, created_at
                ) VALUES (
                    'legacy-task', 'legacy-generation', '15555550199',
                    '+15555550199', 'counsellor_escalation_call',
                    '2026-12-15T10:00:00Z', 'pending', '2026-12-15T09:00:00Z'
                );
                """
            )
        finally:
            connection.close()

        claimed = self.service.claim_due(
            worker_id="migration-worker",
            now=self.now,
        )

        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], "legacy-task")
        self.assertEqual(claimed[0]["status"], "processing")
        self.assertEqual(claimed[0]["attempt_count"], 1)

    def test_concurrent_workers_claim_a_due_task_only_once(self) -> None:
        self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        barrier = threading.Barrier(2)

        def claim(worker_id: str) -> list[dict[str, object]]:
            barrier.wait()
            return self.service.claim_due(
                worker_id=worker_id,
                now=self.now,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, ("worker-one", "worker-two")))

        claimed = [task for batch in results for task in batch]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["status"], "processing")
        self.assertEqual(claimed[0]["attempt_count"], 1)


class FollowUpWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "followups.sqlite3"
        self.service = FollowUpService(self.database_path)
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        self.phone = "+15555550199"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def _warm_status(self, phone: str) -> dict[str, object]:
        return {"status": "found", "lead_status": "Follow Up Warm"}

    async def test_due_task_creates_internal_action_and_completes_once(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(minutes=1),
        )
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)
        actual_handler = worker.handlers.execute

        def verify_processing_state(task, **kwargs):
            self.assertEqual(task["status"], "processing")
            return actual_handler(task, **kwargs)

        with patch.object(
            worker.handlers,
            "execute",
            side_effect=verify_processing_state,
        ):
            first_run = await worker.run_once(now=self.now)
        second_run = await worker.run_once(now=self.now + timedelta(seconds=1))
        task = self.service.list_pending(self.phone)
        action = self.service.get_action_record(scheduled["followups"][0]["id"])

        self.assertEqual(first_run["completed"], 1)
        self.assertEqual(second_run["claimed"], 0)
        self.assertEqual(task, [])
        self.assertEqual(action["action_type"], "counsellor_escalation_record")

    async def test_future_task_is_not_executed_early(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=self.now,
        )
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)

        result = await worker.run_once(now=self.now + timedelta(days=6))

        self.assertEqual(result["claimed"], 0)
        self.assertIsNone(
            self.service.get_action_record(scheduled["followups"][0]["id"])
        )
        self.assertEqual(len(self.service.list_pending(self.phone)), 1)

    async def test_handler_failure_is_recorded_and_retried_safely(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)
        actual_handler = worker.handlers.execute

        calls = 0

        def fail_once_then_execute(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("temporary test failure")
            return actual_handler(*args, **kwargs)

        with patch.object(worker.handlers, "execute", side_effect=fail_once_then_execute):
            failed = await worker.run_once(now=self.now)
            failed_row = self.service.list_failed()[0]
            too_early = await worker.run_once(now=self.now + timedelta(seconds=29))
            retried = await worker.run_once(now=self.now + timedelta(seconds=30))

        action = self.service.get_action_record(scheduled["followups"][0]["id"])
        self.assertEqual(failed["failed"], 1)
        self.assertEqual(failed_row["last_error"], "RuntimeError")
        self.assertEqual(
            failed_row["retry_at"],
            "2026-12-15T10:00:30Z",
        )
        self.assertEqual(too_early["claimed"], 0)
        self.assertEqual(retried["completed"], 1)
        self.assertEqual(action["action_type"], "counsellor_escalation_record")

    async def test_cancelled_and_opted_out_tasks_are_not_executed(self) -> None:
        cancelled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        self.service.cancel_pending(self.phone, now=self.now)

        opted_out_phone = "+15555550200"
        opted_out = self.service.generate_for_lead(
            phone=opted_out_phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        self.service.set_opt_out(phone=opted_out_phone, now=self.now)
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)

        result = await worker.run_once(now=self.now)

        self.assertEqual(result["claimed"], 0)
        self.assertIsNone(
            self.service.get_action_record(cancelled["followups"][0]["id"])
        )
        self.assertIsNone(
            self.service.get_action_record(opted_out["followups"][0]["id"])
        )

    async def test_opt_out_after_claim_prevents_internal_action(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)
        actual_handler = worker.handlers.execute

        def opt_out_then_execute(task, *, worker_id, now=None):
            self.service.set_opt_out(
                phone=str(task["contact_phone"]),
                now=now,
            )
            return actual_handler(task, worker_id=worker_id, now=now)

        with patch.object(
            worker.handlers,
            "execute",
            side_effect=opt_out_then_execute,
        ):
            result = await worker.run_once(now=self.now)

        self.assertEqual(result["cancelled"], 1)
        self.assertIsNone(
            self.service.get_action_record(scheduled["followups"][0]["id"])
        )

    async def test_warm_counsellor_task_is_cancelled_if_crm_status_changed(self) -> None:
        now = self.now - timedelta(hours=49)
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=now,
        )

        async def progressed_status(phone: str) -> dict[str, object]:
            return {"status": "found", "lead_status": "Qualified"}

        worker = FollowUpWorker(self.service, status_reader=progressed_status)
        result = await worker.run_once(now=self.now)
        counselor_task = next(
            item
            for item in scheduled["followups"]
            if item["followup_type"] == "counsellor_follow_up"
        )

        self.assertEqual(result["cancelled"], 1)
        self.assertIsNone(self.service.get_action_record(counselor_task["id"]))
        self.assertEqual(len(self.service.list_pending(self.phone)), 0)

    async def test_worker_restart_processes_persisted_pending_task(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        restarted_service = FollowUpService(self.database_path)
        restarted_worker = FollowUpWorker(
            restarted_service,
            status_reader=self._warm_status,
        )

        result = await restarted_worker.run_once(now=self.now)

        self.assertEqual(result["completed"], 1)
        self.assertIsNotNone(
            restarted_service.get_action_record(scheduled["followups"][0]["id"])
        )

    async def test_warm_and_cold_tasks_create_only_internal_action_records(self) -> None:
        warm_now = self.now - timedelta(hours=49)
        warm = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="WARM",
            lead_status="Follow Up Warm",
            now=warm_now,
        )
        cold_phone = "+15555550200"
        cold_now = self.now - timedelta(days=8)
        cold = self.service.generate_for_lead(
            phone=cold_phone,
            lead_temperature="COLD",
            lead_status="Low Intent",
            now=cold_now,
        )
        worker = FollowUpWorker(self.service, status_reader=self._warm_status)

        result = await worker.run_once(now=self.now)

        self.assertEqual(result["completed"], 4)
        self.assertEqual(
            {
                self.service.get_action_record(item["id"])["action_type"]
                for item in warm["followups"]
            },
            {
                "brochure_delivery_task",
                "fee_reminder_task",
                "counsellor_follow_up_task",
            },
        )
        self.assertEqual(
            self.service.get_action_record(cold["followups"][0]["id"])["action_type"],
            "gentle_admission_information_task",
        )

    async def test_crash_after_action_record_does_not_duplicate_on_retry(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        task_id = scheduled["followups"][0]["id"]
        claimed = self.service.claim_due(
            worker_id="crashed-worker",
            now=self.now,
            lease_seconds=1,
        )
        self.assertEqual(claimed[0]["status"], "processing")
        initial_action = self.service.create_action_record(
            task_id,
            worker_id="crashed-worker",
            action_type="counsellor_escalation_record",
            now=self.now,
        )

        worker = FollowUpWorker(
            FollowUpService(self.database_path),
            status_reader=self._warm_status,
            lease_seconds=1,
        )
        await worker.run_once(now=self.now + timedelta(seconds=2))
        recovered = await worker.run_once(now=self.now + timedelta(seconds=32))
        final_action = self.service.get_action_record(task_id)

        self.assertEqual(recovered["completed"], 1)
        self.assertEqual(final_action["id"], initial_action["id"])
        self.assertEqual(final_action["action_type"], "counsellor_escalation_record")

    async def test_deadline_reminder_handler_creates_internal_deadline_task(self) -> None:
        scheduled = self.service.generate_for_lead(
            phone=self.phone,
            lead_temperature="HOT",
            lead_status="Qualified",
            now=self.now - timedelta(seconds=1),
        )
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "UPDATE followups SET followup_type = ? WHERE id = ?",
                ("deadline_reminder", scheduled["followups"][0]["id"]),
            )
            connection.commit()
        finally:
            connection.close()

        worker = FollowUpWorker(self.service, status_reader=self._warm_status)
        result = await worker.run_once(now=self.now)

        self.assertEqual(result["completed"], 1)
        action = self.service.get_action_record(scheduled["followups"][0]["id"])
        self.assertEqual(action["action_type"], "admission_deadline_reminder")

    async def test_lifespan_starts_and_stops_worker(self) -> None:
        worker = FollowUpWorker(
            self.service,
            status_reader=self._warm_status,
            poll_interval_seconds=60,
        )
        with patch("backend.main.FollowUpWorker", return_value=worker):
            async with main.lifespan(main.app):
                self.assertIsNotNone(worker._task)
            self.assertIsNone(worker._task)


class FollowUpEndpointTests(unittest.TestCase):
    def test_generate_list_complete_cancel_and_opt_out_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service = FollowUpService(Path(temp_dir) / "followups.sqlite3")
            with patch.object(main, "follow_up_service", service):
                generated = main.generate_lead_followups(
                    main.FollowUpGenerationRequest(
                        phone="+15555550199",
                        lead_temperature="WARM",
                        lead_status="Follow Up Warm",
                    )
                )
                self.assertEqual(generated["created_count"], 3)
                followup_id = generated["followups"][0]["id"]

                pending = main.list_pending_followups("+1 (555) 555-0199")
                self.assertEqual(len(pending["followups"]), 3)

                completed = main.complete_followup(followup_id)
                self.assertEqual(completed["status"], "completed")
                self.assertIsNotNone(completed["completed_at"])

                cancelled = main.cancel_lead_followups(
                    main.FollowUpPhoneRequest(phone="+15555550199")
                )
                self.assertEqual(cancelled["cancelled_count"], 2)

                opted_out = main.update_followup_opt_out(
                    main.FollowUpOptOutRequest(phone="+15555550199")
                )
                self.assertEqual(opted_out["status"], "opted_out")

                paths = main.app.openapi()["paths"]
                self.assertIn("/follow-ups/generate/", paths)
                self.assertIn("/follow-ups/pending/", paths)
                self.assertIn("/follow-ups/completed/", paths)
                self.assertIn("/follow-ups/cancelled/", paths)
                self.assertIn("/follow-ups/failed/", paths)
                self.assertIn("/analytics/contacts", paths)
                self.assertIn("/analytics/summary", paths)
                self.assertIn("/follow-ups/{followup_id}/complete/", paths)
                self.assertIn("/follow-ups/cancel/", paths)
                self.assertIn("/follow-ups/opt-out/", paths)


if __name__ == "__main__":
    unittest.main()

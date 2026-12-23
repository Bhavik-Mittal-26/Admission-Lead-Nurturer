import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import uuid4

from backend.contact_manager import get_contact_lead_status
from backend.followups import FollowUpService


logger = logging.getLogger("uvicorn.error")

StatusReader = Callable[[str], Awaitable[dict[str, object]]]


class FollowUpExecutionError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class InternalFollowUpHandlers:
    ACTION_TYPES = {
        "counsellor_escalation_call": "counsellor_escalation_record",
        "brochure_follow_up": "brochure_delivery_task",
        "fee_reminder": "fee_reminder_task",
        "counsellor_follow_up": "counsellor_follow_up_task",
        "gentle_admission_information_reminder": (
            "gentle_admission_information_task"
        ),
        "deadline_reminder": "admission_deadline_reminder",
        "admission_deadline_reminder": "admission_deadline_reminder",
    }

    def __init__(self, service: FollowUpService) -> None:
        self.service = service

    def execute(
        self,
        task: dict[str, object],
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        followup_type = str(task["followup_type"])
        action_type = self.ACTION_TYPES.get(followup_type)
        if action_type is None:
            raise FollowUpExecutionError("unsupported_followup_type")
        return self.service.create_action_record(
            str(task["id"]),
            worker_id=worker_id,
            action_type=action_type,
            now=now,
        )


class FollowUpWorker:
    def __init__(
        self,
        service: FollowUpService,
        *,
        status_reader: StatusReader = get_contact_lead_status,
        poll_interval_seconds: float = 5,
        batch_size: int = 20,
        lease_seconds: int = 300,
    ) -> None:
        if poll_interval_seconds <= 0 or batch_size <= 0 or lease_seconds <= 0:
            raise ValueError("Worker timing and batch settings must be positive")
        self.service = service
        self.status_reader = status_reader
        self.poll_interval_seconds = poll_interval_seconds
        self.batch_size = batch_size
        self.lease_seconds = lease_seconds
        self.worker_id = uuid4().hex
        self.handlers = InternalFollowUpHandlers(service)
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(),
            name=f"admission-followup-worker-{self.worker_id[:8]}",
        )
        await asyncio.sleep(0)

    async def stop(self) -> None:
        if self._task is None:
            return
        if self._stop_event is not None:
            self._stop_event.set()
        await self._task
        self._task = None
        self._stop_event = None

    async def run_once(self, now: datetime | None = None) -> dict[str, int]:
        claimed = await asyncio.to_thread(
            self.service.claim_due,
            worker_id=self.worker_id,
            now=now,
            limit=self.batch_size,
            lease_seconds=self.lease_seconds,
        )
        completed_count = 0
        failed_count = 0
        cancelled_count = 0

        for task in claimed:
            try:
                if not await self._condition_is_met(task):
                    cancelled = await asyncio.to_thread(
                        self.service.cancel_claimed,
                        str(task["id"]),
                        worker_id=self.worker_id,
                        reason="lead_status_condition_not_met",
                        now=now,
                    )
                    cancelled_count += int(cancelled)
                    continue

                action = await asyncio.to_thread(
                    self.handlers.execute,
                    task,
                    worker_id=self.worker_id,
                    now=now,
                )
                if action is None:
                    cancelled_count += 1
                    continue

                completed = await asyncio.to_thread(
                    self.service.mark_completed,
                    str(task["id"]),
                    worker_id=self.worker_id,
                    now=now,
                )
                completed_count += int(completed is not None)
            except Exception as exc:
                error_detail = (
                    exc.code if isinstance(exc, FollowUpExecutionError)
                    else type(exc).__name__
                )
                try:
                    failed = await asyncio.to_thread(
                        self.service.mark_failed,
                        str(task["id"]),
                        worker_id=self.worker_id,
                        error_detail=error_detail,
                        now=now,
                    )
                    failed_count += int(failed is not None)
                except sqlite3.Error as database_error:
                    logger.error(
                        "Could not persist follow-up failure; worker_id=%s error_type=%s",
                        self.worker_id[:8],
                        type(database_error).__name__,
                    )
                logger.warning(
                    "Follow-up execution failed; worker_id=%s error=%s",
                    self.worker_id[:8],
                    error_detail,
                )

        return {
            "claimed": len(claimed),
            "completed": completed_count,
            "failed": failed_count,
            "cancelled": cancelled_count,
        }

    async def _condition_is_met(self, task: dict[str, object]) -> bool:
        required_status = task.get("condition_required_status")
        if not required_status:
            return True

        result = await self.status_reader(str(task["contact_phone"]))
        lookup_status = result.get("status")
        if lookup_status in {
            "contact_not_found",
            "contact_not_unique",
            "contact_identity_mismatch",
        }:
            return False
        if lookup_status != "found":
            raise FollowUpExecutionError(
                f"crm_status_lookup_{lookup_status or 'unknown'}"
            )
        return result.get("lead_status") == required_status

    async def _run(self) -> None:
        stop_event = self._stop_event
        if stop_event is None:
            return
        while not stop_event.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.error(
                    "Follow-up worker cycle failed; worker_id=%s error_type=%s",
                    self.worker_id[:8],
                    type(exc).__name__,
                )
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                continue

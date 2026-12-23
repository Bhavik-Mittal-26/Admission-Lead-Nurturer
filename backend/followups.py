import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Literal
from uuid import uuid4

from backend.contact_manager import normalize_phone_number


LeadTemperature = Literal["HOT", "WARM", "COLD"]
LeadStatus = Literal["Qualified", "Follow Up Warm", "Low Intent"]
FollowUpStatus = Literal["pending", "processing", "completed", "cancelled", "failed"]
MAX_ATTEMPTS = 5
MAX_RETRY_DELAY_SECONDS = 3600

_STATUS_BY_TEMPERATURE: dict[LeadTemperature, LeadStatus] = {
    "HOT": "Qualified",
    "WARM": "Follow Up Warm",
    "COLD": "Low Intent",
}


def _utc_datetime(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return _utc_datetime(value).isoformat(timespec="seconds").replace("+00:00", "Z")


class FollowUpService:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)

    @contextmanager
    def _connection(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            if immediate:
                connection.execute("BEGIN IMMEDIATE")
            self._ensure_schema(connection)
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _create_followups_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS followups (
                id TEXT PRIMARY KEY,
                generation_id TEXT NOT NULL,
                normalized_phone TEXT NOT NULL,
                contact_phone TEXT NOT NULL,
                followup_type TEXT NOT NULL,
                scheduled_at TEXT NOT NULL,
                deadline_at TEXT,
                status TEXT NOT NULL CHECK (
                    status IN (
                        'pending', 'processing', 'completed',
                        'cancelled', 'failed'
                    )
                ),
                completed_at TEXT,
                cancelled_at TEXT,
                condition_required_status TEXT,
                created_at TEXT NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                retry_at TEXT,
                claimed_at TEXT,
                worker_id TEXT,
                last_error TEXT,
                cancel_reason TEXT
            )
            """
        )

    @classmethod
    def _ensure_schema(cls, connection: sqlite3.Connection) -> None:
        existing_table = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'followups'"
        ).fetchone()
        if existing_table is None:
            cls._create_followups_table(connection)
        else:
            existing_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(followups)")
            }
            schema_sql = (existing_table["sql"] or "").casefold()
            if "processing" not in schema_sql or "attempt_count" not in existing_columns:
                connection.execute("DROP INDEX IF EXISTS one_pending_followup_per_type")
                connection.execute("ALTER TABLE followups RENAME TO followups_legacy_migration")
                cls._create_followups_table(connection)
                connection.execute(
                    """
                    INSERT INTO followups (
                        id, generation_id, normalized_phone, contact_phone,
                        followup_type, scheduled_at, deadline_at, status,
                        completed_at, cancelled_at, condition_required_status,
                        created_at
                    )
                    SELECT
                        id, generation_id, normalized_phone, contact_phone,
                        followup_type, scheduled_at, deadline_at, status,
                        completed_at, cancelled_at, condition_required_status,
                        created_at
                    FROM followups_legacy_migration
                    """
                )
                connection.execute("DROP TABLE followups_legacy_migration")

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS one_pending_followup_per_type
            ON followups (normalized_phone, followup_type)
            WHERE status = 'pending'
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS due_followups_by_status
            ON followups (status, scheduled_at, retry_at)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS followup_preferences (
                normalized_phone TEXT PRIMARY KEY,
                contact_phone TEXT NOT NULL,
                opted_out INTEGER NOT NULL CHECK (opted_out IN (0, 1)),
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS followup_actions (
                id TEXT PRIMARY KEY,
                source_followup_id TEXT NOT NULL UNIQUE,
                action_type TEXT NOT NULL,
                contact_phone TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS followup_lead_state (
                normalized_phone TEXT PRIMARY KEY,
                lead_temperature TEXT NOT NULL,
                lead_status TEXT NOT NULL,
                generation_id TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )

    @staticmethod
    def _phone_values(phone: str) -> tuple[str, str]:
        normalized = normalize_phone_number(phone)
        if not normalized:
            raise ValueError("A valid contact phone number is required")
        return normalized, phone.strip()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, object]:
        return {
            "id": row["id"],
            "contact_phone": row["contact_phone"],
            "followup_type": row["followup_type"],
            "scheduled_at": row["scheduled_at"],
            "deadline_at": row["deadline_at"],
            "status": row["status"],
            "completed_at": row["completed_at"],
            "cancelled_at": row["cancelled_at"],
            "condition_required_status": row["condition_required_status"],
            "created_at": row["created_at"],
            "attempt_count": row["attempt_count"],
            "retry_at": row["retry_at"],
            "last_error": row["last_error"],
            "cancel_reason": row["cancel_reason"],
        }

    @staticmethod
    def _plan(
        temperature: LeadTemperature,
        now: datetime,
    ) -> list[tuple[str, datetime, datetime | None, str | None]]:
        if temperature == "HOT":
            return [
                (
                    "counsellor_escalation_call",
                    now,
                    now + timedelta(minutes=5),
                    None,
                )
            ]
        if temperature == "WARM":
            return [
                ("brochure_follow_up", now, None, None),
                ("fee_reminder", now + timedelta(hours=24), None, None),
                (
                    "counsellor_follow_up",
                    now + timedelta(hours=48),
                    None,
                    "Follow Up Warm",
                ),
            ]
        return [
            (
                "gentle_admission_information_reminder",
                now + timedelta(days=7),
                None,
                None,
            )
        ]

    def generate_for_lead(
        self,
        *,
        phone: str,
        lead_temperature: LeadTemperature,
        lead_status: LeadStatus,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if _STATUS_BY_TEMPERATURE[lead_temperature] != lead_status:
            raise ValueError("Lead status does not match lead temperature")

        normalized_phone, contact_phone = self._phone_values(phone)
        current = _utc_datetime(now)
        current_text = _timestamp(current)

        with self._connection(immediate=True) as connection:
            preference = connection.execute(
                "SELECT opted_out FROM followup_preferences WHERE normalized_phone = ?",
                (normalized_phone,),
            ).fetchone()
            if preference is not None and preference["opted_out"]:
                return {"status": "opted_out", "created_count": 0, "followups": []}

            state = connection.execute(
                """
                SELECT lead_temperature, lead_status, generation_id
                FROM followup_lead_state
                WHERE normalized_phone = ?
                """,
                (normalized_phone,),
            ).fetchone()

            if (
                state is not None
                and state["lead_temperature"] == lead_temperature
                and state["lead_status"] == lead_status
                and state["generation_id"] is not None
            ):
                existing_rows = connection.execute(
                    """
                    SELECT * FROM followups
                    WHERE generation_id = ?
                    ORDER BY scheduled_at, id
                    """,
                    (state["generation_id"],),
                ).fetchall()
                if existing_rows:
                    return {
                        "status": "already_scheduled",
                        "created_count": 0,
                        "followups": [self._row_to_dict(row) for row in existing_rows],
                    }

            if state is not None:
                connection.execute(
                    """
                    UPDATE followups
                    SET status = 'cancelled', cancelled_at = ?,
                        cancel_reason = 'lead_progressed',
                        worker_id = NULL, claimed_at = NULL, retry_at = NULL
                    WHERE normalized_phone = ?
                        AND status IN ('pending', 'processing', 'failed')
                    """,
                    (current_text, normalized_phone),
                )

            generation_id = uuid4().hex
            connection.execute(
                """
                INSERT INTO followup_lead_state (
                    normalized_phone, lead_temperature, lead_status,
                    generation_id, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(normalized_phone) DO UPDATE SET
                    lead_temperature = excluded.lead_temperature,
                    lead_status = excluded.lead_status,
                    generation_id = excluded.generation_id,
                    updated_at = excluded.updated_at
                """,
                (
                    normalized_phone,
                    lead_temperature,
                    lead_status,
                    generation_id,
                    current_text,
                ),
            )

            created_followups: list[dict[str, object]] = []
            for followup_type, scheduled_at, deadline_at, required_status in self._plan(
                lead_temperature,
                current,
            ):
                followup_id = uuid4().hex
                connection.execute(
                    """
                    INSERT INTO followups (
                        id, generation_id, normalized_phone, contact_phone,
                        followup_type, scheduled_at, deadline_at, status,
                        condition_required_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        followup_id,
                        generation_id,
                        normalized_phone,
                        contact_phone,
                        followup_type,
                        _timestamp(scheduled_at),
                        _timestamp(deadline_at) if deadline_at else None,
                        required_status,
                        current_text,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM followups WHERE id = ?",
                    (followup_id,),
                ).fetchone()
                created_followups.append(self._row_to_dict(row))

            return {
                "status": "scheduled",
                "created_count": len(created_followups),
                "followups": created_followups,
            }

    def list_pending(self, phone: str | None = None) -> list[dict[str, object]]:
        with self._connection() as connection:
            if phone is None:
                rows = connection.execute(
                    """
                    SELECT * FROM followups
                    WHERE status = 'pending'
                    ORDER BY scheduled_at, id
                    """
                ).fetchall()
            else:
                normalized_phone, _ = self._phone_values(phone)
                rows = connection.execute(
                    """
                    SELECT * FROM followups
                    WHERE status = 'pending' AND normalized_phone = ?
                    ORDER BY scheduled_at, id
                    """,
                    (normalized_phone,),
                ).fetchall()
            return [self._row_to_dict(row) for row in rows]

    def list_failed(self) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM followups
                WHERE status = 'failed'
                ORDER BY retry_at, scheduled_at, id
                """
            ).fetchall()
            return [self._row_to_dict(row) for row in rows]

    def list_completed(self) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM followups
                WHERE status = 'completed'
                ORDER BY completed_at DESC, scheduled_at DESC, id
                """
            ).fetchall()
            return [self._row_to_dict(row) for row in rows]

    def list_cancelled(self) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM followups
                WHERE status = 'cancelled'
                ORDER BY cancelled_at DESC, scheduled_at DESC, id
                """
            ).fetchall()
            return [self._row_to_dict(row) for row in rows]

    def get_status_counts(self) -> dict[str, int]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT status, COUNT(*) AS count
                FROM followups
                GROUP BY status
                """
            ).fetchall()
        counts = {
            "pending": 0,
            "processing": 0,
            "completed": 0,
            "cancelled": 0,
            "failed": 0,
        }
        for row in rows:
            status = str(row["status"])
            if status in counts:
                counts[status] = int(row["count"])
        return counts

    def claim_due(
        self,
        *,
        worker_id: str,
        now: datetime | None = None,
        limit: int = 20,
        lease_seconds: int = 300,
    ) -> list[dict[str, object]]:
        current = _utc_datetime(now)
        current_text = _timestamp(current)
        lease_cutoff = _timestamp(current - timedelta(seconds=lease_seconds))

        with self._connection(immediate=True) as connection:
            expired = connection.execute(
                """
                SELECT id, attempt_count FROM followups
                WHERE status = 'processing' AND claimed_at <= ?
                """,
                (lease_cutoff,),
            ).fetchall()
            for row in expired:
                attempt_count = row["attempt_count"]
                retry_at = None
                if attempt_count < MAX_ATTEMPTS:
                    delay = min(
                        30 * (2 ** max(0, attempt_count - 1)),
                        MAX_RETRY_DELAY_SECONDS,
                    )
                    retry_at = _timestamp(current + timedelta(seconds=delay))
                connection.execute(
                    """
                    UPDATE followups
                    SET status = 'failed', claimed_at = NULL, worker_id = NULL,
                        retry_at = ?, last_error = COALESCE(last_error, ?)
                    WHERE id = ? AND status = 'processing'
                    """,
                    (retry_at, "worker_lease_expired", row["id"]),
                )

            connection.execute(
                """
                UPDATE followups
                SET status = 'cancelled', cancelled_at = ?,
                    cancel_reason = 'opted_out',
                    claimed_at = NULL, worker_id = NULL, retry_at = NULL
                WHERE status IN ('pending', 'failed')
                    AND normalized_phone IN (
                        SELECT normalized_phone FROM followup_preferences
                        WHERE opted_out = 1
                    )
                """,
                (current_text,),
            )
            due_rows = connection.execute(
                """
                SELECT id, status FROM followups
                WHERE scheduled_at <= ?
                    AND (
                        status = 'pending'
                        OR (
                            status = 'failed'
                            AND retry_at IS NOT NULL
                            AND retry_at <= ?
                            AND attempt_count < ?
                        )
                    )
                ORDER BY scheduled_at, id
                LIMIT ?
                """,
                (current_text, current_text, MAX_ATTEMPTS, limit),
            ).fetchall()

            claimed_rows: list[dict[str, object]] = []
            for row in due_rows:
                cursor = connection.execute(
                    """
                    UPDATE followups
                    SET status = 'processing', worker_id = ?, claimed_at = ?,
                        attempt_count = attempt_count + 1, retry_at = NULL
                    WHERE id = ? AND status = ?
                    """,
                    (worker_id, current_text, row["id"], row["status"]),
                )
                if cursor.rowcount:
                    claimed = connection.execute(
                        "SELECT * FROM followups WHERE id = ?",
                        (row["id"],),
                    ).fetchone()
                    claimed_rows.append(self._row_to_dict(claimed))
            return claimed_rows

    def mark_completed(
        self,
        followup_id: str,
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        current_text = _timestamp(_utc_datetime(now))
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE followups
                SET status = 'completed', completed_at = ?, worker_id = NULL,
                    claimed_at = NULL, last_error = NULL, retry_at = NULL
                WHERE id = ? AND status = 'processing' AND worker_id = ?
                """,
                (current_text, followup_id, worker_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM followups WHERE id = ?",
                (followup_id,),
            ).fetchone()
            return self._row_to_dict(row)

    def mark_failed(
        self,
        followup_id: str,
        *,
        worker_id: str,
        error_detail: str,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        current = _utc_datetime(now)
        current_text = _timestamp(current)
        with self._connection(immediate=True) as connection:
            row = connection.execute(
                """
                SELECT attempt_count FROM followups
                WHERE id = ? AND status = 'processing' AND worker_id = ?
                """,
                (followup_id, worker_id),
            ).fetchone()
            if row is None:
                return None

            attempt_count = row["attempt_count"]
            retry_at = None
            if attempt_count < MAX_ATTEMPTS:
                delay = min(
                    30 * (2 ** max(0, attempt_count - 1)),
                    MAX_RETRY_DELAY_SECONDS,
                )
                retry_at = _timestamp(current + timedelta(seconds=delay))
            connection.execute(
                """
                UPDATE followups
                SET status = 'failed', last_error = ?, retry_at = ?,
                    worker_id = NULL, claimed_at = NULL
                WHERE id = ? AND status = 'processing' AND worker_id = ?
                """,
                (error_detail[:500], retry_at, followup_id, worker_id),
            )
            failed = connection.execute(
                "SELECT * FROM followups WHERE id = ?",
                (followup_id,),
            ).fetchone()
            return self._row_to_dict(failed)

    def cancel_claimed(
        self,
        followup_id: str,
        *,
        worker_id: str,
        reason: str,
        now: datetime | None = None,
    ) -> bool:
        current_text = _timestamp(_utc_datetime(now))
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE followups
                SET status = 'cancelled', cancelled_at = ?, cancel_reason = ?,
                    worker_id = NULL, claimed_at = NULL, retry_at = NULL
                WHERE id = ? AND status = 'processing' AND worker_id = ?
                """,
                (current_text, reason[:100], followup_id, worker_id),
            )
            return cursor.rowcount == 1

    def create_action_record(
        self,
        followup_id: str,
        *,
        worker_id: str,
        action_type: str,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        current_text = _timestamp(_utc_datetime(now))
        with self._connection(immediate=True) as connection:
            task = connection.execute(
                """
                SELECT normalized_phone, contact_phone
                FROM followups
                WHERE id = ? AND status = 'processing' AND worker_id = ?
                """,
                (followup_id, worker_id),
            ).fetchone()
            if task is None:
                return None

            preference = connection.execute(
                """
                SELECT opted_out FROM followup_preferences
                WHERE normalized_phone = ?
                """,
                (task["normalized_phone"],),
            ).fetchone()
            if preference is not None and preference["opted_out"]:
                connection.execute(
                    """
                    UPDATE followups
                    SET status = 'cancelled', cancelled_at = ?,
                        cancel_reason = 'opted_out',
                        worker_id = NULL, claimed_at = NULL
                    WHERE id = ? AND status = 'processing' AND worker_id = ?
                    """,
                    (current_text, followup_id, worker_id),
                )
                return None

            connection.execute(
                """
                INSERT INTO followup_actions (
                    id, source_followup_id, action_type, contact_phone, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_followup_id) DO NOTHING
                """,
                (
                    uuid4().hex,
                    followup_id,
                    action_type,
                    task["contact_phone"],
                    current_text,
                ),
            )
            action = connection.execute(
                "SELECT * FROM followup_actions WHERE source_followup_id = ?",
                (followup_id,),
            ).fetchone()
            return {
                "id": action["id"],
                "source_followup_id": action["source_followup_id"],
                "action_type": action["action_type"],
                "contact_phone": action["contact_phone"],
                "created_at": action["created_at"],
            }

    def get_action_record(self, followup_id: str) -> dict[str, object] | None:
        with self._connection() as connection:
            action = connection.execute(
                "SELECT * FROM followup_actions WHERE source_followup_id = ?",
                (followup_id,),
            ).fetchone()
            if action is None:
                return None
            return {
                "id": action["id"],
                "source_followup_id": action["source_followup_id"],
                "action_type": action["action_type"],
                "contact_phone": action["contact_phone"],
                "created_at": action["created_at"],
            }

    def complete(self, followup_id: str, now: datetime | None = None) -> dict[str, object] | None:
        current_text = _timestamp(_utc_datetime(now))
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE followups
                SET status = 'completed', completed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (current_text, followup_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM followups WHERE id = ?",
                (followup_id,),
            ).fetchone()
            return self._row_to_dict(row)

    def cancel_pending(self, phone: str, now: datetime | None = None) -> int:
        normalized_phone, _ = self._phone_values(phone)
        current_text = _timestamp(_utc_datetime(now))
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE followups
                SET status = 'cancelled', cancelled_at = ?,
                    cancel_reason = 'cancelled_by_request',
                    worker_id = NULL, claimed_at = NULL, retry_at = NULL
                WHERE normalized_phone = ?
                    AND status IN ('pending', 'processing', 'failed')
                """,
                (current_text, normalized_phone),
            )
            return cursor.rowcount

    def set_opt_out(
        self,
        *,
        phone: str,
        opt_out: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_phone, contact_phone = self._phone_values(phone)
        current_text = _timestamp(_utc_datetime(now))
        with self._connection(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO followup_preferences (
                    normalized_phone, contact_phone, opted_out, updated_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(normalized_phone) DO UPDATE SET
                    contact_phone = excluded.contact_phone,
                    opted_out = excluded.opted_out,
                    updated_at = excluded.updated_at
                """,
                (normalized_phone, contact_phone, int(opt_out), current_text),
            )
            cancelled_count = 0
            if opt_out:
                cursor = connection.execute(
                    """
                    UPDATE followups
                    SET status = 'cancelled', cancelled_at = ?,
                        cancel_reason = 'opted_out',
                        worker_id = NULL, claimed_at = NULL, retry_at = NULL
                    WHERE normalized_phone = ?
                        AND status IN ('pending', 'processing', 'failed')
                    """,
                    (current_text, normalized_phone),
                )
                cancelled_count = cursor.rowcount
                connection.execute(
                    """
                    UPDATE followup_lead_state
                    SET generation_id = NULL, updated_at = ?
                    WHERE normalized_phone = ?
                    """,
                    (current_text, normalized_phone),
                )
            return {
                "status": "opted_out" if opt_out else "opted_in",
                "cancelled_count": cancelled_count,
            }
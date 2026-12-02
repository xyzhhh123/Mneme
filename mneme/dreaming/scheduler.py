"""Durable per-scope scheduling and leasing for Dreaming jobs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from uuid import uuid4

from ..domain import InvalidRecordError
from ..index import EvidenceIndex
from ..storage import MemoryStore
from .service import DreamingService
from .scope import ScopeConsolidationPolicy, ScopeConsolidationResult
from .stage_a import CandidateGenerator
from .types import DreamApplyResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dream_lease (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    owner TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS dream_jobs (
    job_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL UNIQUE,
    evidence_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    receipt_job_id TEXT,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS dream_jobs_due
ON dream_jobs(status, next_attempt_at, updated_at);

CREATE TABLE IF NOT EXISTS dream_scope_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    cursor TEXT NOT NULL DEFAULT '',
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    generation INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class DreamJob:
    job_id: str
    session_id: str
    evidence_fingerprint: str
    attempts: int


@dataclass(frozen=True, slots=True)
class DreamRunResult:
    status: str
    job: DreamJob | None = None
    receipt: DreamApplyResult | None = None
    error: str = ""


@dataclass(frozen=True, slots=True)
class DreamDrainResult:
    queued: int
    runs: tuple[DreamRunResult, ...]
    scope: ScopeConsolidationResult | None = None
    scope_error: str = ""
    scope_skipped: bool = False


class DreamingScheduler:
    """Durable, single-writer-per-scope Dreaming queue."""

    def __init__(
        self,
        store: MemoryStore,
        evidence_index: EvidenceIndex,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.evidence_index = evidence_index
        self.clock = clock
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def enqueue_pending_sessions(self) -> int:
        grouped: dict[str, list[str]] = defaultdict(list)
        for document in self.evidence_index.documents():
            grouped[document.session_id].append(
                f"{document.source_id}:{document.content_hash}"
            )
        now = self.clock()
        queued = 0
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                for session_id, identities in sorted(grouped.items()):
                    fingerprint = hashlib.sha256(
                        "\n".join(sorted(identities)).encode("utf-8")
                    ).hexdigest()
                    row = connection.execute(
                        "SELECT * FROM dream_jobs WHERE session_id = ?",
                        (session_id,),
                    ).fetchone()
                    if row is None:
                        self._insert_job(connection, session_id, fingerprint, now)
                        queued += 1
                        continue
                    if (
                        row["evidence_fingerprint"] != fingerprint
                        and row["status"] != "running"
                    ):
                        connection.execute(
                            "UPDATE dream_jobs SET "
                            "evidence_fingerprint = ?, status = 'pending', "
                            "attempts = 0, next_attempt_at = 0, last_error = '', "
                            "receipt_job_id = NULL, updated_at = ? "
                            "WHERE job_id = ?",
                            (fingerprint, now, row["job_id"]),
                        )
                        queued += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return queued

    def claim_next(self, *, owner: str, lease_seconds: float) -> DreamJob | None:
        if lease_seconds <= 0:
            raise InvalidRecordError("lease_seconds must be positive")
        now = self.clock()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                lease = connection.execute(
                    "SELECT * FROM dream_lease WHERE singleton = 1"
                ).fetchone()
                if lease is not None and lease["expires_at"] > now:
                    connection.rollback()
                    return None
                connection.execute(
                    "UPDATE dream_jobs SET status = 'repair', "
                    "next_attempt_at = ?, "
                    "last_error = CASE WHEN last_error = '' "
                    "THEN 'dream lease expired or was released' ELSE last_error END, "
                    "updated_at = ? WHERE status = 'running'",
                    (now, now),
                )
                row = connection.execute(
                    "SELECT * FROM dream_jobs "
                    "WHERE status IN ('pending', 'repair') "
                    "AND next_attempt_at <= ? "
                    "ORDER BY updated_at, job_id LIMIT 1",
                    (now,),
                ).fetchone()
                if row is None:
                    connection.rollback()
                    return None
                connection.execute(
                    "INSERT INTO dream_lease (singleton, owner, expires_at) "
                    "VALUES (1, ?, ?) "
                    "ON CONFLICT(singleton) DO UPDATE SET "
                    "owner = excluded.owner, expires_at = excluded.expires_at",
                    (owner, now + lease_seconds),
                )
                connection.execute(
                    "UPDATE dream_jobs SET status = 'running', "
                    "attempts = attempts + 1, updated_at = ? WHERE job_id = ?",
                    (now, row["job_id"]),
                )
                connection.commit()
                return DreamJob(
                    job_id=row["job_id"],
                    session_id=row["session_id"],
                    evidence_fingerprint=row["evidence_fingerprint"],
                    attempts=int(row["attempts"]) + 1,
                )
            except Exception:
                connection.rollback()
                raise

    async def run_once(
        self,
        service: DreamingService,
        generate: CandidateGenerator,
        *,
        owner: str | None = None,
        lease_seconds: float,
        timeout_seconds: float,
        max_attempts: int,
        repair_delay_seconds: float,
    ) -> DreamRunResult:
        if timeout_seconds <= 0:
            raise InvalidRecordError("timeout_seconds must be positive")
        if max_attempts < 1:
            raise InvalidRecordError("max_attempts must be positive")
        if repair_delay_seconds < 0:
            raise InvalidRecordError("repair_delay_seconds must be non-negative")
        lease_owner = owner or uuid4().hex
        job = self.claim_next(owner=lease_owner, lease_seconds=lease_seconds)
        if job is None:
            return DreamRunResult(status="no_job")

        heartbeat = asyncio.create_task(
            self._heartbeat(
                lease_owner,
                lease_seconds,
            )
        )
        try:
            receipt = await asyncio.wait_for(
                service.dream_session(job.session_id, generate),
                timeout=timeout_seconds,
            )
            self._complete(job, receipt)
            return DreamRunResult(
                status="completed",
                job=job,
                receipt=receipt,
            )
        except Exception as exc:
            status = self._fail(
                job,
                str(exc),
                max_attempts=max_attempts,
                repair_delay_seconds=repair_delay_seconds,
            )
            return DreamRunResult(status=status, job=job, error=str(exc))
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            self._release_lease(lease_owner)

    async def drain_due(
        self,
        service: DreamingService,
        generate: CandidateGenerator,
        *,
        max_jobs: int,
        lease_seconds: float,
        timeout_seconds: float,
        max_attempts: int,
        repair_delay_seconds: float,
        scope_policy: ScopeConsolidationPolicy | None = None,
    ) -> DreamDrainResult:
        """Enqueue changed sessions and process a bounded batch of due jobs."""

        if max_jobs < 1:
            raise InvalidRecordError("max_jobs must be positive")
        queued = self.enqueue_pending_sessions()
        runs: list[DreamRunResult] = []
        for _ in range(max_jobs):
            result = await self.run_once(
                service,
                generate,
                lease_seconds=lease_seconds,
                timeout_seconds=timeout_seconds,
                max_attempts=max_attempts,
                repair_delay_seconds=repair_delay_seconds,
            )
            if result.status == "no_job":
                break
            runs.append(result)
        scope_owner = uuid4().hex
        if not self._claim_scope_lease(
            scope_owner,
            lease_seconds=lease_seconds,
        ):
            return DreamDrainResult(
                queued=queued,
                runs=tuple(runs),
                scope_error="scope consolidation lease is busy",
                scope_skipped=True,
            )
        heartbeat = asyncio.create_task(
            self._heartbeat(scope_owner, lease_seconds)
        )
        try:
            cursor, _conflicts, _generation = self._scope_state_values()
            scope = await asyncio.to_thread(
                service.consolidate_scope,
                cursor=cursor,
                policy=scope_policy,
            )
            self._record_scope(scope)
            scope_error = ""
        except Exception as exc:
            scope = None
            scope_error = str(exc)
            self._record_scope_error(scope_error)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            self._release_lease(scope_owner)
        return DreamDrainResult(
            queued=queued,
            runs=tuple(runs),
            scope=scope,
            scope_error=scope_error,
        )

    def scope_state(self) -> dict[str, object]:
        cursor, conflicts, generation = self._scope_state_values()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT last_error, updated_at FROM dream_scope_state "
                "WHERE singleton = 1"
            ).fetchone()
        return {
            "cursor": cursor,
            "conflicts": conflicts,
            "generation": generation,
            "last_error": "" if row is None else row["last_error"],
            "updated_at": None if row is None else row["updated_at"],
        }

    def jobs(self, *, status: str | None = None) -> tuple[dict[str, object], ...]:
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM dream_jobs ORDER BY updated_at, job_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM dream_jobs WHERE status = ? "
                    "ORDER BY updated_at, job_id",
                    (status,),
                ).fetchall()
        return tuple(dict(row) for row in rows)

    async def _heartbeat(self, owner: str, lease_seconds: float) -> None:
        interval = max(0.01, lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            with self._connect() as connection:
                updated = connection.execute(
                    "UPDATE dream_lease SET expires_at = ? "
                    "WHERE singleton = 1 AND owner = ?",
                    (self.clock() + lease_seconds, owner),
                ).rowcount
                connection.commit()
            if not updated:
                return

    def _complete(
        self,
        job: DreamJob,
        receipt: DreamApplyResult,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE dream_jobs SET status = 'completed', "
                "last_error = '', receipt_job_id = ?, updated_at = ? "
                "WHERE job_id = ?",
                (receipt.job_id, self.clock(), job.job_id),
            )
            connection.commit()

    def _fail(
        self,
        job: DreamJob,
        error: str,
        *,
        max_attempts: int,
        repair_delay_seconds: float,
    ) -> str:
        status = "failed" if job.attempts >= max_attempts else "repair"
        next_attempt = (
            self.clock() + repair_delay_seconds if status == "repair" else 0
        )
        with self._connect() as connection:
            connection.execute(
                "UPDATE dream_jobs SET status = ?, next_attempt_at = ?, "
                "last_error = ?, updated_at = ? WHERE job_id = ?",
                (status, next_attempt, error, self.clock(), job.job_id),
            )
            connection.commit()
        return status

    def _release_lease(self, owner: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM dream_lease WHERE singleton = 1 AND owner = ?",
                (owner,),
            )
            connection.commit()

    def _claim_scope_lease(
        self,
        owner: str,
        *,
        lease_seconds: float,
    ) -> bool:
        if lease_seconds <= 0:
            raise InvalidRecordError("lease_seconds must be positive")
        now = self.clock()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                lease = connection.execute(
                    "SELECT * FROM dream_lease WHERE singleton = 1"
                ).fetchone()
                if lease is not None and lease["expires_at"] > now:
                    connection.rollback()
                    return False
                connection.execute(
                    "INSERT INTO dream_lease (singleton, owner, expires_at) "
                    "VALUES (1, ?, ?) "
                    "ON CONFLICT(singleton) DO UPDATE SET "
                    "owner = excluded.owner, expires_at = excluded.expires_at",
                    (owner, now + lease_seconds),
                )
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                raise

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.store.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _scope_state_values(
        self,
    ) -> tuple[str, list[dict[str, object]], int]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT cursor, conflicts_json, generation "
                "FROM dream_scope_state WHERE singleton = 1"
            ).fetchone()
        if row is None:
            return "", [], 0
        conflicts = json.loads(row["conflicts_json"])
        if not isinstance(conflicts, list):
            raise InvalidRecordError("dream scope conflicts are invalid")
        return str(row["cursor"]), conflicts, int(row["generation"])

    def _record_scope(self, scope: ScopeConsolidationResult) -> None:
        payload = json.dumps(
            [asdict(candidate) for candidate in scope.conflicts],
            ensure_ascii=False,
        )
        now = self.clock()
        generation = self.store.generation().generation
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO dream_scope_state "
                "(singleton, cursor, conflicts_json, generation, last_error, "
                "updated_at) VALUES (1, ?, ?, ?, '', ?) "
                "ON CONFLICT(singleton) DO UPDATE SET "
                "cursor = excluded.cursor, "
                "conflicts_json = excluded.conflicts_json, "
                "generation = excluded.generation, "
                "last_error = '', updated_at = excluded.updated_at",
                (scope.next_cursor, payload, generation, now),
            )
            connection.commit()

    def _record_scope_error(self, error: str) -> None:
        now = self.clock()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO dream_scope_state "
                "(singleton, cursor, conflicts_json, generation, last_error, "
                "updated_at) VALUES (1, '', '[]', ?, ?, ?) "
                "ON CONFLICT(singleton) DO UPDATE SET "
                "last_error = excluded.last_error, updated_at = excluded.updated_at",
                (self.store.generation().generation, error[:500], now),
            )
            connection.commit()

    def _insert_job(
        self,
        connection: sqlite3.Connection,
        session_id: str,
        fingerprint: str,
        now: float,
    ) -> None:
        connection.execute(
            "INSERT INTO dream_jobs "
            "(job_id, session_id, evidence_fingerprint, status, attempts, "
            "next_attempt_at, last_error, receipt_job_id, updated_at) "
            "VALUES (?, ?, ?, 'pending', 0, 0, '', NULL, ?)",
            (uuid4().hex, session_id, fingerprint, now),
        )

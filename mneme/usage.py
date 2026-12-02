"""Citation parsing and usage accounting for durable memory notes."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from xml.etree import ElementTree

from .domain import InvalidRecordError
from .storage import ScopeWorkspace

_CITATION_BLOCKS = (
    re.compile(
        r"<mneme-memory-citation>.*?</mneme-memory-citation>",
        re.DOTALL,
    ),
    # Keep reading older Gradus citations during migration.
    re.compile(
        r"<gradus-memory-citation>.*?</gradus-memory-citation>",
        re.DOTALL,
    ),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_usage (
    note_id TEXT PRIMARY KEY,
    retrieval_count INTEGER NOT NULL DEFAULT 0,
    read_count INTEGER NOT NULL DEFAULT 0,
    citation_count INTEGER NOT NULL DEFAULT 0,
    last_retrieved_at TEXT,
    last_read_at TEXT,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS memory_usage_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    line_start INTEGER,
    line_end INTEGER,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS memory_usage_events_note
ON memory_usage_events(note_id, created_at);
"""


@dataclass(frozen=True, slots=True)
class MemoryCitation:
    note_id: str
    line_start: int
    line_end: int
    detail: str


@dataclass(frozen=True, slots=True)
class UsageRecord:
    note_id: str
    retrieval_count: int
    read_count: int
    citation_count: int
    last_retrieved_at: datetime | None
    last_read_at: datetime | None
    last_used_at: datetime | None


class UsageStore:
    """Durable usage ledger stored beside note metadata."""

    def __init__(self, workspace: ScopeWorkspace) -> None:
        self.workspace = workspace
        self.workspace.prepare()
        connection = self._connect()
        try:
            connection.executescript(_SCHEMA)
        finally:
            connection.close()

    def record_retrieval(
        self,
        note_ids: tuple[str, ...],
        *,
        source_id: str,
        now: datetime | None = None,
    ) -> None:
        moment = _moment(now)
        self._record(
            tuple(note_ids),
            kind="retrieval",
            source_id=source_id,
            line_start=None,
            line_end=None,
            detail="",
            now=moment,
        )

    def record_read(
        self,
        note_id: str,
        *,
        source_id: str,
        line_start: int,
        line_end: int,
        now: datetime | None = None,
    ) -> None:
        self._record(
            (note_id,),
            kind="read",
            source_id=source_id,
            line_start=line_start,
            line_end=line_end,
            detail="",
            now=_moment(now),
        )

    def record_citations(
        self,
        citations: tuple[MemoryCitation, ...],
        *,
        source_id: str,
        now: datetime | None = None,
    ) -> None:
        moment = _moment(now)
        for citation in citations:
            self._record(
                (citation.note_id,),
                kind="citation",
                source_id=source_id,
                line_start=citation.line_start,
                line_end=citation.line_end,
                detail=citation.detail,
                now=moment,
            )

    def get(self, note_id: str) -> UsageRecord:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM memory_usage WHERE note_id = ?",
                (note_id,),
            ).fetchone()
            if row is None:
                return UsageRecord(note_id, 0, 0, 0, None, None, None)
            return _record_from_row(row)
        finally:
            connection.close()

    def all(self) -> dict[str, UsageRecord]:
        connection = self._connect()
        try:
            return {
                row["note_id"]: _record_from_row(row)
                for row in connection.execute("SELECT * FROM memory_usage")
            }
        finally:
            connection.close()

    def _record(
        self,
        note_ids: tuple[str, ...],
        *,
        kind: str,
        source_id: str,
        line_start: int | None,
        line_end: int | None,
        detail: str,
        now: datetime,
    ) -> None:
        if not note_ids:
            return
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            for note_id in dict.fromkeys(note_ids):
                if not note_id:
                    continue
                connection.execute(
                    "INSERT INTO memory_usage (note_id) VALUES (?) "
                    "ON CONFLICT(note_id) DO NOTHING",
                    (note_id,),
                )
                if kind == "retrieval":
                    connection.execute(
                        "UPDATE memory_usage SET "
                        "retrieval_count = retrieval_count + 1, "
                        "last_retrieved_at = ? WHERE note_id = ?",
                        (now.isoformat(), note_id),
                    )
                elif kind == "read":
                    connection.execute(
                        "UPDATE memory_usage SET "
                        "read_count = read_count + 1, last_read_at = ? "
                        "WHERE note_id = ?",
                        (now.isoformat(), note_id),
                    )
                elif kind == "citation":
                    connection.execute(
                        "UPDATE memory_usage SET "
                        "citation_count = citation_count + 1, last_used_at = ? "
                        "WHERE note_id = ?",
                        (now.isoformat(), note_id),
                    )
                else:
                    raise InvalidRecordError("unknown usage event kind")
                connection.execute(
                    "INSERT INTO memory_usage_events "
                    "(note_id, kind, source_id, line_start, line_end, detail, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        note_id,
                        kind,
                        source_id,
                        line_start,
                        line_end,
                        detail,
                        now.isoformat(),
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def parse_memory_citations(text: str) -> tuple[MemoryCitation, ...]:
    citations: list[MemoryCitation] = []
    blocks = (
        block
        for pattern in _CITATION_BLOCKS
        for block in pattern.findall(text)
    )
    for block in blocks:
        try:
            root = ElementTree.fromstring(block)
        except ElementTree.ParseError:
            continue
        for node in root.findall("citation"):
            note_id = node.attrib.get("note_id", "").strip()
            try:
                line_start = int(node.attrib.get("start", "0"))
                line_end = int(node.attrib.get("end", "0"))
            except ValueError:
                continue
            detail = " ".join((node.text or "").split())
            if not note_id or line_start < 1 or line_end < line_start:
                continue
            citations.append(
                MemoryCitation(note_id, line_start, line_end, detail)
            )
    return tuple(citations)


def strip_memory_citations(text: str) -> str:
    for pattern in _CITATION_BLOCKS:
        text = pattern.sub("", text)
    return text.strip()


def _record_from_row(row: sqlite3.Row) -> UsageRecord:
    return UsageRecord(
        note_id=row["note_id"],
        retrieval_count=row["retrieval_count"],
        read_count=row["read_count"],
        citation_count=row["citation_count"],
        last_retrieved_at=_dt(row["last_retrieved_at"]),
        last_read_at=_dt(row["last_read_at"]),
        last_used_at=_dt(row["last_used_at"]),
    )


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _moment(value: datetime | None) -> datetime:
    moment = value or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidRecordError("now must be timezone-aware")
    return moment.astimezone(timezone.utc)

"""Structural FTS index over append-only evidence JSONL events."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..domain import InvalidRecordError
from ..storage import ScopeWorkspace
from ..storage.hashing import sha256_text
from ..storage.locking import exclusive_lock
from .accessibility import AccessibilityElement, parse_accessibility_elements

_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_generations (
    key TEXT PRIMARY KEY,
    generation INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_documents (
    source_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    event_index INTEGER NOT NULL,
    line_number INTEGER NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS evidence_documents_session
ON evidence_documents(session_id, event_index);

CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5(
    source_id UNINDEXED,
    session_id UNINDEXED,
    kind UNINDEXED,
    content,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts_cjk USING fts5(
    source_id UNINDEXED,
    session_id UNINDEXED,
    kind UNINDEXED,
    content,
    tokenize = 'trigram'
);

CREATE TABLE IF NOT EXISTS evidence_elements (
    element_id TEXT PRIMARY KEY,
    parent_source_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_index INTEGER NOT NULL,
    evidence_line_number INTEGER NOT NULL,
    state_index INTEGER,
    page_title TEXT NOT NULL,
    region TEXT NOT NULL,
    role TEXT NOT NULL,
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    attributes_json TEXT NOT NULL,
    required INTEGER NOT NULL,
    readonly INTEGER NOT NULL,
    disabled INTEGER NOT NULL,
    element_order INTEGER NOT NULL,
    content TEXT NOT NULL,
    context TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS evidence_elements_session
ON evidence_elements(session_id, event_index, element_order);

CREATE INDEX IF NOT EXISTS evidence_elements_parent
ON evidence_elements(parent_source_id, element_order);

CREATE VIRTUAL TABLE IF NOT EXISTS evidence_elements_fts USING fts5(
    element_id UNINDEXED,
    parent_source_id UNINDEXED,
    session_id UNINDEXED,
    kind UNINDEXED,
    page_title,
    region,
    role,
    name,
    value,
    content,
    attributes_json,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS evidence_elements_fts_cjk USING fts5(
    element_id UNINDEXED,
    parent_source_id UNINDEXED,
    session_id UNINDEXED,
    kind UNINDEXED,
    page_title,
    region,
    role,
    name,
    value,
    content,
    attributes_json,
    tokenize = 'trigram'
);
"""


@dataclass(frozen=True, slots=True)
class EvidenceDocument:
    source_id: str
    session_id: str
    event_index: int
    line_number: int
    kind: str
    content: str
    content_hash: str
    created_at: datetime
    metadata_json: str


@dataclass(frozen=True, slots=True)
class EvidenceIndexStats:
    sessions: int
    documents: int
    indexed_at: datetime
    elements: int = 0


class EvidenceIndex:
    """Concrete FTS5 index over one event per evidence line."""

    def __init__(self, workspace: ScopeWorkspace) -> None:
        self.workspace = workspace
        self.workspace.prepare()
        self.ensure_schema()

    def ensure_schema(self) -> None:
        """Apply idempotent evidence-index schema migrations."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.executescript(_SCHEMA)
            finally:
                connection.close()

    def rebuild(self) -> EvidenceIndexStats:
        documents: list[EvidenceDocument] = []
        files = sorted(self.workspace.evidence_dir.glob("*.jsonl"))
        for path in files:
            documents.extend(self._read_file(path))
        elements = [
            element
            for document in documents
            for element in _elements_for_document(document)
        ]
        moment = datetime.now(timezone.utc)

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM evidence_fts")
                connection.execute("DELETE FROM evidence_fts_cjk")
                connection.execute("DELETE FROM evidence_documents")
                connection.execute("DELETE FROM evidence_elements")
                connection.execute("DELETE FROM evidence_elements_fts")
                connection.execute("DELETE FROM evidence_elements_fts_cjk")
                for document in documents:
                    self._insert_document(connection, document)
                for element in elements:
                    self._insert_element(connection, element)
                self._bump_evidence_generation(connection)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        return EvidenceIndexStats(
            sessions=len(files),
            documents=len(documents),
            indexed_at=moment,
            elements=len(elements),
        )

    def rebuild_session(self, session_id: str) -> int:
        if not isinstance(session_id, str) or not session_id.strip():
            raise InvalidRecordError("session_id must be a non-empty string")
        path = self.workspace.evidence_dir / f"{session_id}.jsonl"
        documents = self._read_file(path) if path.exists() else []
        elements = [
            element
            for document in documents
            for element in _elements_for_document(document)
        ]

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "DELETE FROM evidence_fts WHERE session_id = ?",
                    (session_id,),
                )
                connection.execute(
                    "DELETE FROM evidence_fts_cjk WHERE session_id = ?",
                    (session_id,),
                )
                connection.execute(
                    "DELETE FROM evidence_documents WHERE session_id = ?",
                    (session_id,),
                )
                connection.execute(
                    "DELETE FROM evidence_elements WHERE session_id = ?",
                    (session_id,),
                )
                connection.execute(
                    "DELETE FROM evidence_elements_fts WHERE session_id = ?",
                    (session_id,),
                )
                connection.execute(
                    "DELETE FROM evidence_elements_fts_cjk WHERE session_id = ?",
                    (session_id,),
                )
                for document in documents:
                    self._insert_document(connection, document)
                for element in elements:
                    self._insert_element(connection, element)
                self._bump_evidence_generation(connection)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        return len(documents)

    def elements(
        self,
        session_id: str | None = None,
    ) -> tuple[AccessibilityElement, ...]:
        connection = self._connect()
        try:
            if session_id is None:
                rows = connection.execute(
                    "SELECT * FROM evidence_elements "
                    "ORDER BY session_id, event_index, element_order"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM evidence_elements WHERE session_id = ? "
                    "ORDER BY event_index, element_order",
                    (session_id,),
                ).fetchall()
            return tuple(_element_from_row(row) for row in rows)
        finally:
            connection.close()

    def elements_for_parent(
        self,
        parent_source_id: str,
    ) -> tuple[AccessibilityElement, ...]:
        if not isinstance(parent_source_id, str) or not parent_source_id.strip():
            raise InvalidRecordError(
                "parent_source_id must be a non-empty string"
            )
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM evidence_elements WHERE parent_source_id = ? "
                "ORDER BY element_order",
                (parent_source_id,),
            ).fetchall()
            return tuple(_element_from_row(row) for row in rows)
        finally:
            connection.close()

    def element(self, element_id: str) -> AccessibilityElement | None:
        if not isinstance(element_id, str) or not element_id.strip():
            raise InvalidRecordError("element_id must be a non-empty string")
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM evidence_elements WHERE element_id = ?",
                (element_id,),
            ).fetchone()
            return _element_from_row(row) if row is not None else None
        finally:
            connection.close()

    def documents(
        self,
        session_id: str | None = None,
    ) -> tuple[EvidenceDocument, ...]:
        connection = self._connect()
        try:
            if session_id is None:
                rows = connection.execute(
                    "SELECT * FROM evidence_documents "
                    "ORDER BY session_id, event_index"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM evidence_documents WHERE session_id = ? "
                    "ORDER BY event_index",
                    (session_id,),
                ).fetchall()
            return tuple(_document_from_row(row) for row in rows)
        finally:
            connection.close()

    def document(self, source_id: str) -> EvidenceDocument | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM evidence_documents WHERE source_id = ?",
                (source_id,),
            ).fetchone()
            return _document_from_row(row) if row is not None else None
        finally:
            connection.close()

    def evidence_generation(self) -> int:
        connection = self._connect()
        try:
            return self._evidence_generation(connection)
        finally:
            connection.close()

    @staticmethod
    def _evidence_generation(connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT generation FROM index_generations "
            "WHERE key = 'semantic:documents:evidence'"
        ).fetchone()
        return int(row["generation"]) if row is not None else 0

    @classmethod
    def _bump_evidence_generation(
        cls,
        connection: sqlite3.Connection,
    ) -> None:
        generation = cls._evidence_generation(connection) + 1
        connection.execute(
            "INSERT INTO index_generations (key, generation) "
            "VALUES ('semantic:documents:evidence', ?) "
            "ON CONFLICT(key) DO UPDATE SET generation = excluded.generation",
            (generation,),
        )

    def _read_file(self, path: Path) -> tuple[EvidenceDocument, ...]:
        session_id = path.stem
        documents: list[EvidenceDocument] = []
        with path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                payload = json.loads(line)
                event_index = payload.get("event_index")
                content = payload.get("content")
                content_hash = payload.get("content_hash")
                created_at = payload.get("created_at")
                kind = payload.get("kind")
                metadata = payload.get("metadata", {})
                if (
                    not isinstance(event_index, int)
                    or event_index < 0
                    or not isinstance(content, str)
                    or not isinstance(content_hash, str)
                    or not isinstance(created_at, str)
                    or not isinstance(kind, str)
                    or not isinstance(metadata, dict)
                ):
                    raise InvalidRecordError(
                        f"invalid evidence event at {path.name}:{line_number}"
                    )
                if sha256_text(content) != content_hash:
                    raise InvalidRecordError(
                        f"evidence hash mismatch at {path.name}:{line_number}"
                    )
                documents.append(
                    EvidenceDocument(
                        source_id=f"session:{session_id}#event-{event_index}",
                        session_id=session_id,
                        event_index=event_index,
                        line_number=line_number,
                        kind=kind,
                        content=content,
                        content_hash=content_hash,
                        created_at=datetime.fromisoformat(created_at),
                        metadata_json=json.dumps(
                            metadata,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    )
                )
        return tuple(documents)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @staticmethod
    def _insert_document(
        connection: sqlite3.Connection,
        document: EvidenceDocument,
    ) -> None:
        connection.execute(
            "INSERT INTO evidence_documents "
            "(source_id, session_id, event_index, line_number, kind, "
            "content, content_hash, created_at, metadata_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                document.source_id,
                document.session_id,
                document.event_index,
                document.line_number,
                document.kind,
                document.content,
                document.content_hash,
                document.created_at.isoformat(),
                document.metadata_json,
            ),
        )
        connection.execute(
            "INSERT INTO evidence_fts "
            "(source_id, session_id, kind, content) VALUES (?, ?, ?, ?)",
            (
                document.source_id,
                document.session_id,
                document.kind,
                document.content,
            ),
        )
        if _CJK.search(document.content):
            connection.execute(
                "INSERT INTO evidence_fts_cjk "
                "(source_id, session_id, kind, content) VALUES (?, ?, ?, ?)",
                (
                    document.source_id,
                    document.session_id,
                    document.kind,
                    document.content,
                ),
            )

    @staticmethod
    def _insert_element(
        connection: sqlite3.Connection,
        element: AccessibilityElement,
    ) -> None:
        connection.execute(
            "INSERT INTO evidence_elements "
            "(element_id, parent_source_id, session_id, event_index, "
            "evidence_line_number, state_index, page_title, region, role, "
            "name, value, attributes_json, required, readonly, disabled, "
            "element_order, content, context) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                element.element_id,
                element.parent_source_id,
                element.session_id,
                element.event_index,
                element.evidence_line_number,
                element.state_index,
                element.page_title,
                element.region,
                element.role,
                element.name,
                element.value,
                element.attributes_json,
                int(element.required),
                int(element.readonly),
                int(element.disabled),
                element.element_order,
                element.content,
                element.context,
            ),
        )
        values = (
            element.element_id,
            element.parent_source_id,
            element.session_id,
            "ui_element",
            element.page_title,
            element.region,
            element.role,
            element.name,
            element.value,
            element.content,
            element.attributes_json,
        )
        connection.execute(
            "INSERT INTO evidence_elements_fts "
            "(element_id, parent_source_id, session_id, kind, page_title, "
            "region, role, name, value, content, attributes_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        if _CJK.search(" ".join(values)):
            connection.execute(
                "INSERT INTO evidence_elements_fts_cjk "
                "(element_id, parent_source_id, session_id, kind, page_title, "
                "region, role, name, value, content, attributes_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )


def _elements_for_document(
    document: EvidenceDocument,
) -> tuple[AccessibilityElement, ...]:
    if document.kind == "ui_element":
        return ()
    return parse_accessibility_elements(
        parent_source_id=document.source_id,
        session_id=document.session_id,
        event_index=document.event_index,
        evidence_line_number=document.line_number,
        content=document.content,
    )


def _document_from_row(row: sqlite3.Row) -> EvidenceDocument:
    return EvidenceDocument(
        source_id=row["source_id"],
        session_id=row["session_id"],
        event_index=row["event_index"],
        line_number=row["line_number"],
        kind=row["kind"],
        content=row["content"],
        content_hash=row["content_hash"],
        created_at=datetime.fromisoformat(row["created_at"]),
        metadata_json=row["metadata_json"],
    )


def _element_from_row(row: sqlite3.Row) -> AccessibilityElement:
    return AccessibilityElement(
        element_id=row["element_id"],
        parent_source_id=row["parent_source_id"],
        session_id=row["session_id"],
        event_index=row["event_index"],
        evidence_line_number=row["evidence_line_number"],
        state_index=row["state_index"],
        page_title=row["page_title"],
        region=row["region"],
        role=row["role"],
        name=row["name"],
        value=row["value"],
        attributes_json=row["attributes_json"],
        required=bool(row["required"]),
        readonly=bool(row["readonly"]),
        disabled=bool(row["disabled"]),
        element_order=row["element_order"],
        content=row["content"],
        context=row["context"],
    )

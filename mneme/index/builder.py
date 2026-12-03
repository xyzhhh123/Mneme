"""Build structural units and SQLite FTS5 documents for one scope."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath

from ..calibration import HeadingSection, scan_markdown
from ..domain import InvalidRecordError, MemoryRecord, MemoryState
from ..storage import MemoryStore, ScopeWorkspace
from ..storage.hashing import sha256_text
from ..storage.locking import exclusive_lock

_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_units (
    unit_id TEXT PRIMARY KEY,
    note_id TEXT NOT NULL,
    path TEXT NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    kind TEXT NOT NULL,
    representation TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS index_units_note
ON index_units(note_id);

CREATE VIRTUAL TABLE IF NOT EXISTS index_units_fts USING fts5(
    unit_id UNINDEXED,
    note_id UNINDEXED,
    path UNINDEXED,
    heading,
    content,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS index_units_fts_cjk USING fts5(
    unit_id UNINDEXED,
    note_id UNINDEXED,
    path UNINDEXED,
    heading,
    content,
    tokenize = 'trigram'
);

CREATE TABLE IF NOT EXISTS indexed_notes (
    note_id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS index_generations (
    key TEXT PRIMARY KEY,
    generation INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS note_links (
    source_note_id TEXT NOT NULL,
    target_path TEXT NOT NULL,
    target_note_id TEXT,
    label TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (source_note_id, target_path, label)
);

CREATE INDEX IF NOT EXISTS note_links_target
ON note_links(target_note_id, source_note_id);
"""

_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)(?:\s+['\"][^'\"]*['\"])?\)")


@dataclass(frozen=True, slots=True)
class IndexedUnit:
    unit_id: str
    note_id: str
    path: str
    line_start: int
    line_end: int
    kind: str
    representation: str
    heading_path: tuple[str, ...]
    content: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class IndexStats:
    notes: int
    units: int
    indexed_at: datetime


@dataclass(frozen=True, slots=True)
class MemoryRelation:
    source_note_id: str
    target_note_id: str
    kind: str
    label: str = ""
    generation: int = 0
    weight: float = 1.0


class MemoryIndex:
    """Concrete structural index stored beside the scope metadata."""

    def __init__(self, workspace: ScopeWorkspace) -> None:
        self.workspace = workspace
        self.workspace.prepare()
        self.ensure_schema()

    def ensure_schema(self) -> None:
        """Apply idempotent structural-index schema migrations."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.executescript(_SCHEMA)
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(index_units)")
                }
                if "representation" not in columns:
                    connection.execute(
                        "ALTER TABLE index_units "
                        "ADD COLUMN representation TEXT NOT NULL DEFAULT 'note'"
                    )
                    connection.execute(
                        "UPDATE index_units SET representation = CASE "
                        "WHEN path LIKE 'topics/%' THEN 'topic' "
                        "WHEN path LIKE 'wiki/%' THEN 'wiki' "
                        "WHEN path LIKE 'playbooks/%' THEN 'playbook' "
                        "WHEN path LIKE 'inbox/%' THEN 'inbox' "
                        "ELSE 'note' END"
                    )
                link_columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(note_links)")
                }
                if "generation" not in link_columns:
                    connection.execute(
                        "ALTER TABLE note_links "
                        "ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
                    )
                if "weight" not in link_columns:
                    connection.execute(
                        "ALTER TABLE note_links "
                        "ADD COLUMN weight REAL NOT NULL DEFAULT 1.0"
                    )
            finally:
                connection.close()

    def rebuild(self, store: MemoryStore) -> IndexStats:
        records = store.list_records(states=(MemoryState.ACTIVE,))
        all_units: list[IndexedUnit] = []
        for record in records:
            all_units.extend(self._units_for(record, store.read_note(record.id)))
        moment = datetime.now(timezone.utc)

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM index_units_fts")
                connection.execute("DELETE FROM index_units_fts_cjk")
                connection.execute("DELETE FROM index_units")
                connection.execute("DELETE FROM indexed_notes")
                connection.execute("DELETE FROM note_links")
                for unit in all_units:
                    self._insert_unit(connection, unit)
                connection.executemany(
                    "INSERT INTO indexed_notes (note_id, content_hash, indexed_at) "
                    "VALUES (?, ?, ?)",
                    (
                        (record.id, record.content_hash, moment.isoformat())
                        for record in records
                    ),
                )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._refresh_memory_index(store)
        self._refresh_links()
        return IndexStats(
            notes=len(records),
            units=len(all_units),
            indexed_at=moment,
        )

    def rebuild_note(self, store: MemoryStore, note_id: str) -> int:
        record = store.get(note_id)
        units: tuple[IndexedUnit, ...] = ()
        if record is not None and record.state is MemoryState.ACTIVE:
            units = self._units_for(record, store.read_note(note_id))
        moment = datetime.now(timezone.utc)

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._delete_note_units(connection, note_id)
                connection.execute("DELETE FROM indexed_notes WHERE note_id = ?", (note_id,))
                for unit in units:
                    self._insert_unit(connection, unit)
                if record is not None and record.state is MemoryState.ACTIVE:
                    connection.execute(
                        "INSERT INTO indexed_notes "
                        "(note_id, content_hash, indexed_at) VALUES (?, ?, ?)",
                        (record.id, record.content_hash, moment.isoformat()),
                    )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._refresh_memory_index(store)
        self._refresh_links()
        return len(units)

    def units(self, note_id: str | None = None) -> tuple[IndexedUnit, ...]:
        connection = self._connect()
        try:
            if note_id is None:
                rows = connection.execute(
                    "SELECT * FROM index_units "
                    "ORDER BY path, line_start, line_end, unit_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM index_units WHERE note_id = ? "
                    "ORDER BY line_start, line_end, unit_id",
                    (note_id,),
                ).fetchall()
            return tuple(_unit_from_row(row) for row in rows)
        finally:
            connection.close()

    def unit(self, unit_id: str) -> IndexedUnit | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM index_units WHERE unit_id = ?",
                (unit_id,),
            ).fetchone()
            return _unit_from_row(row) if row is not None else None
        finally:
            connection.close()

    def scope_candidate_seeds(
        self,
        *,
        now: datetime,
        cursor: str,
        max_groups: int,
        member_limit: int,
    ) -> tuple[tuple[dict[str, object], ...], str]:
        """Page candidate groups from index metadata without full materialization."""

        if now.tzinfo is None or now.utcoffset() is None:
            raise InvalidRecordError("now must be timezone-aware")
        if not isinstance(cursor, str):
            raise InvalidRecordError("cursor must be a string")
        if (
            isinstance(member_limit, bool)
            or not isinstance(member_limit, int)
            or member_limit < 2
        ):
            raise InvalidRecordError("member_limit must be at least 2")
        if (
            isinstance(max_groups, bool)
            or not isinstance(max_groups, int)
            or max_groups < 1
        ):
            raise InvalidRecordError("max_groups must be a positive integer")
        visibility = (
            "records.state = 'active' "
            "AND (records.valid_until IS NULL "
            "OR datetime(records.valid_until) > datetime(?)) "
            "AND (records.verified_content_hash = records.content_hash "
            "OR (records.verified_content_hash IS NULL "
            "AND records.last_verified_at IS NULL))"
        )
        candidate_sql = f"""
        WITH visible AS (
            SELECT records.id, records.path, records.content_hash
            FROM records
            WHERE {visibility}
        ),
        duplicate_ranked AS (
            SELECT id, path, content_hash,
                   ROW_NUMBER() OVER (
                       PARTITION BY content_hash ORDER BY path, id
                   ) AS position
            FROM visible
        ),
        duplicate_chunks AS (
            SELECT content_hash,
                   CAST((position - 1) / ? AS INTEGER) AS chunk_index
            FROM duplicate_ranked
        ),
        duplicate_keys AS (
            SELECT 'duplicate' AS kind,
                   content_hash AS key_a,
                   CAST(chunk_index AS TEXT) AS key_b,
                   'duplicate' || char(31) || content_hash || char(31)
                       || CAST(chunk_index AS TEXT) AS token,
                   NULL AS distinct_hashes
            FROM duplicate_chunks
            GROUP BY content_hash, chunk_index
            HAVING COUNT(*) >= 2
        ),
        first_units AS (
            SELECT note_id, representation, heading_path, content_hash,
                   ROW_NUMBER() OVER (
                       PARTITION BY note_id
                       ORDER BY line_start, line_end, unit_id
                   ) AS position
            FROM (
                SELECT index_units.note_id,
                       index_units.representation,
                       index_units.heading_path,
                       records.content_hash,
                       index_units.line_start,
                       index_units.line_end,
                       index_units.unit_id
                FROM index_units
                JOIN records ON records.id = index_units.note_id
                WHERE {visibility}
            )
        ),
        conflict_keys AS (
            SELECT 'conflict' AS kind,
                   representation AS key_a,
                   heading_path AS key_b,
                   'conflict' || char(31) || representation || char(31)
                       || heading_path AS token,
                   COUNT(DISTINCT content_hash) AS distinct_hashes
            FROM first_units
            WHERE position = 1 AND heading_path != '[]'
            GROUP BY representation, heading_path
            HAVING COUNT(DISTINCT content_hash) >= 2
        ),
        all_keys AS (
            SELECT * FROM duplicate_keys
            UNION ALL
            SELECT * FROM conflict_keys
        )
        SELECT kind, key_a, key_b, token, distinct_hashes
        FROM all_keys
        WHERE token > ?
        ORDER BY token
        LIMIT ?
        """
        connection = self._connect()
        try:
            def key_rows(value: str) -> list[sqlite3.Row]:
                return connection.execute(
                    candidate_sql,
                    (
                        now.isoformat(),
                        member_limit,
                        now.isoformat(),
                        value,
                        max_groups,
                    ),
                ).fetchall()

            rows = key_rows(cursor) if cursor == "" else key_rows(cursor)
            if not rows and cursor:
                rows = key_rows("")

            seeds: list[dict[str, object]] = []
            for row in rows:
                if row["kind"] == "duplicate":
                    offset = int(row["key_b"]) * member_limit
                    members = connection.execute(
                        "SELECT id, path FROM records "
                        f"WHERE records.content_hash = ? AND {visibility} "
                        "ORDER BY records.path, records.id LIMIT ? OFFSET ?",
                        (
                            row["key_a"],
                            now.isoformat(),
                            member_limit,
                            offset,
                        ),
                    ).fetchall()
                    if len(members) < 2:
                        continue
                    seeds.append(
                        {
                            "kind": "duplicate",
                            "note_ids": [item["id"] for item in members],
                            "paths": [item["path"] for item in members],
                            "reason": (
                                "identical-content:"
                                f"{str(row['key_a'])[:12]}"
                            ),
                            "cursor_token": row["token"],
                        }
                    )
                    continue

                members = connection.execute(
                    "WITH ranked AS ("
                    "SELECT index_units.note_id, index_units.representation, "
                    "index_units.heading_path, records.path, records.content_hash, "
                    "ROW_NUMBER() OVER ("
                    "PARTITION BY index_units.note_id "
                    "ORDER BY index_units.line_start, index_units.line_end, "
                    "index_units.unit_id"
                    ") AS position "
                    "FROM index_units JOIN records "
                    "ON records.id = index_units.note_id "
                    f"WHERE {visibility}"
                    "), members AS ("
                    "SELECT note_id, path, content_hash, "
                    "ROW_NUMBER() OVER ("
                    "PARTITION BY content_hash ORDER BY path, note_id"
                    ") AS hash_position, "
                    "DENSE_RANK() OVER (ORDER BY content_hash) AS hash_group "
                    "FROM ranked WHERE position = 1 "
                    "AND representation = ? AND heading_path = ?"
                    "), picked AS ("
                    "SELECT note_id, path, ROW_NUMBER() OVER ("
                    "ORDER BY CASE WHEN hash_position = 1 THEN 0 ELSE 1 END, "
                    "hash_group, hash_position, path, note_id"
                    ") AS pick FROM members"
                    ") "
                    "SELECT note_id, path FROM picked "
                    "WHERE pick <= ? ORDER BY pick",
                    (
                        now.isoformat(),
                        row["key_a"],
                        row["key_b"],
                        member_limit,
                    ),
                ).fetchall()
                hashes = int(row["distinct_hashes"])
                if len(members) < 2 or hashes < 2:
                    continue
                heading = json.loads(row["key_b"])
                label = " > ".join(
                    item for item in heading if isinstance(item, str)
                )
                seeds.append(
                    {
                        "kind": "conflict",
                        "note_ids": [item["note_id"] for item in members],
                        "paths": [item["path"] for item in members],
                        "reason": (
                            f"{row['key_a']}-heading-conflict:"
                            f"{label.casefold()}:hashes={hashes}"
                        ),
                        "cursor_token": row["token"],
                    }
                )
            next_cursor = "" if not rows else str(rows[-1]["token"])
            return tuple(seeds), next_cursor
        finally:
            connection.close()

    def indexed_content_hashes(self) -> dict[str, str]:
        connection = self._connect()
        try:
            return {
                row["note_id"]: row["content_hash"]
                for row in connection.execute(
                    "SELECT note_id, content_hash FROM indexed_notes"
                )
            }
        finally:
            connection.close()

    def outgoing_links(self, note_id: str) -> tuple[tuple[str, str], ...]:
        connection = self._connect()
        try:
            return tuple(
                (row["target_path"], row["label"])
                for row in connection.execute(
                    "SELECT target_path, label FROM note_links "
                    "WHERE source_note_id = ? "
                    "AND generation = COALESCE(("
                    "SELECT generation FROM index_generations "
                    "WHERE key = 'link_graph_generation'"
                    "), 0) "
                    "ORDER BY target_path, label",
                    (note_id,),
                )
            )
        finally:
            connection.close()

    def backlinks(self, note_id: str) -> tuple[tuple[str, str], ...]:
        connection = self._connect()
        try:
            return tuple(
                (row["source_note_id"], row["label"])
                for row in connection.execute(
                    "SELECT source_note_id, label FROM note_links "
                    "WHERE target_note_id = ? "
                    "AND generation = COALESCE(("
                    "SELECT generation FROM index_generations "
                    "WHERE key = 'link_graph_generation'"
                    "), 0) "
                    "ORDER BY source_note_id, label",
                    (note_id,),
                )
            )
        finally:
            connection.close()

    def link_graph_generation(self) -> int:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT generation FROM index_generations "
                "WHERE key = 'link_graph_generation'"
            ).fetchone()
            return int(row["generation"]) if row is not None else 0
        finally:
            connection.close()

    def graph_relations(
        self,
        note_ids: tuple[str, ...],
        *,
        limit: int,
    ) -> tuple[MemoryRelation, ...]:
        if not note_ids:
            return ()
        if any(not isinstance(note_id, str) or not note_id for note_id in note_ids):
            raise InvalidRecordError("graph note ids must be non-empty strings")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise InvalidRecordError("graph relation limit must be positive")
        placeholders = ",".join("?" for _ in note_ids)
        connection = self._connect()
        try:
            generation_row = connection.execute(
                "SELECT generation FROM index_generations "
                "WHERE key = 'link_graph_generation'"
            ).fetchone()
            generation = (
                int(generation_row["generation"])
                if generation_row is not None
                else 0
            )
            rows = connection.execute(
                "SELECT source_note_id, target_note_id, "
                "'link' AS kind, label, generation, weight "
                "FROM note_links "
                f"WHERE source_note_id IN ({placeholders}) "
                "AND target_note_id IS NOT NULL "
                "AND generation = ? "
                "UNION ALL "
                "SELECT target_note_id AS source_note_id, "
                "source_note_id AS target_note_id, "
                "'backlink' AS kind, label, generation, weight * 0.85 AS weight "
                "FROM note_links "
                f"WHERE target_note_id IN ({placeholders}) "
                "AND generation = ? "
                "UNION ALL "
                "SELECT id AS source_note_id, superseded_by AS target_note_id, "
                "'superseded_by' AS kind, '' AS label, ? AS generation, "
                "1.1 AS weight "
                "FROM records "
                f"WHERE id IN ({placeholders}) "
                "AND superseded_by IS NOT NULL "
                "ORDER BY source_note_id, kind, target_note_id, label LIMIT ?",
                (
                    *note_ids,
                    generation,
                    *note_ids,
                    generation,
                    generation,
                    *note_ids,
                    limit,
                ),
            ).fetchall()
            return tuple(
                MemoryRelation(
                    source_note_id=row["source_note_id"],
                    target_note_id=row["target_note_id"],
                    kind=row["kind"],
                    label=row["label"],
                    generation=int(row["generation"]),
                    weight=float(row["weight"]),
                )
                for row in rows
            )
        finally:
            connection.close()

    def _refresh_memory_index(self, store: MemoryStore) -> None:
        records = store.list_records(states=(MemoryState.ACTIVE,))
        units = self.units()
        by_note: dict[str, list[IndexedUnit]] = {}
        for unit in units:
            by_note.setdefault(unit.note_id, []).append(unit)
        lines = [
            "# Memory Index",
            "",
            "<!-- mneme:generated-memory-index -->",
            "",
        ]
        for record in sorted(records, key=lambda item: (item.path, item.id)):
            lines.append(f"## `{record.path}`")
            lines.append("")
            note_units = by_note.get(record.id, [])
            if not note_units:
                lines.append("- active note")
            for unit in note_units:
                heading = " > ".join(unit.heading_path) or unit.path
                lines.append(
                    f"- {heading} (lines {unit.line_start}-{unit.line_end})"
                )
            lines.append("")
        target = self.workspace.memory_index_path
        if target.exists():
            return
        temp = target.with_suffix(".md.tmp")
        temp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        temp.replace(target)

    def _refresh_links(self) -> None:
        units = self.units()
        paths = {
            unit.path: unit.note_id
            for unit in units
        }
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            generation_row = connection.execute(
                "SELECT generation FROM index_generations "
                "WHERE key = 'link_graph_generation'"
            ).fetchone()
            generation = (
                int(generation_row["generation"]) + 1
                if generation_row is not None
                else 1
            )
            connection.execute(
                "INSERT INTO index_generations (key, generation) "
                "VALUES ('link_graph_generation', ?) "
                "ON CONFLICT(key) DO UPDATE SET generation = excluded.generation",
                (generation,),
            )
            connection.execute("DELETE FROM note_links")
            for unit in units:
                base = PurePosixPath(unit.path).parent
                for match in _MARKDOWN_LINK.finditer(unit.content):
                    label, raw_target = match.groups()
                    if "://" in raw_target or raw_target.startswith("#"):
                        continue
                    target = posixpath.normpath(
                        (base / raw_target.split("#", 1)[0]).as_posix()
                    )
                    if target == ".." or target.startswith("../"):
                        continue
                    connection.execute(
                        "INSERT OR REPLACE INTO note_links "
                        "(source_note_id, target_path, target_note_id, label, "
                        "generation, weight) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            unit.note_id,
                            target,
                            paths.get(target),
                            label.strip(),
                            generation,
                            1.0,
                        ),
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _units_for(
        self,
        record: MemoryRecord,
        content: str,
    ) -> tuple[IndexedUnit, ...]:
        document = scan_markdown(content)
        units: list[IndexedUnit] = []
        for unit in document.candidate_units:
            text = unit.text.strip()
            if not text:
                continue
            kind = "section" if isinstance(unit, HeadingSection) else unit.kind
            content_hash = sha256_text(text)
            identity = (
                f"{record.id}:{unit.line_start}:{unit.line_end}:"
                f"{kind}:{content_hash}"
            ).encode("utf-8")
            units.append(
                IndexedUnit(
                    unit_id=hashlib.sha256(identity).hexdigest()[:24],
                    note_id=record.id,
                    path=record.path,
                    line_start=unit.line_start,
                    line_end=unit.line_end,
                    kind=kind,
                    representation=record.representation.value,
                    heading_path=unit.heading_path,
                    content=text,
                    content_hash=content_hash,
                )
            )
        return tuple(units)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @staticmethod
    def _insert_unit(
        connection: sqlite3.Connection,
        unit: IndexedUnit,
    ) -> None:
        heading_path = json.dumps(unit.heading_path, ensure_ascii=False)
        connection.execute(
            "INSERT INTO index_units "
            "(unit_id, note_id, path, line_start, line_end, kind, representation, "
            "heading_path, content, content_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                unit.unit_id,
                unit.note_id,
                unit.path,
                unit.line_start,
                unit.line_end,
                unit.kind,
                unit.representation,
                heading_path,
                unit.content,
                unit.content_hash,
            ),
        )
        connection.execute(
            "INSERT INTO index_units_fts "
            "(unit_id, note_id, path, heading, content) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                unit.unit_id,
                unit.note_id,
                unit.path,
                " > ".join(unit.heading_path),
                unit.content,
            ),
        )
        connection.execute(
            "INSERT INTO index_units_fts_cjk "
            "(unit_id, note_id, path, heading, content) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                unit.unit_id,
                unit.note_id,
                unit.path,
                " > ".join(unit.heading_path),
                unit.content,
            ),
        )

    @staticmethod
    def _delete_note_units(
        connection: sqlite3.Connection,
        note_id: str,
    ) -> None:
        connection.execute(
            "DELETE FROM index_units_fts WHERE note_id = ?",
            (note_id,),
        )
        connection.execute(
            "DELETE FROM index_units_fts_cjk WHERE note_id = ?",
            (note_id,),
        )
        connection.execute(
            "DELETE FROM index_units WHERE note_id = ?",
            (note_id,),
        )


def _unit_from_row(row: sqlite3.Row) -> IndexedUnit:
    heading_path = json.loads(row["heading_path"])
    if not isinstance(heading_path, list) or any(
        not isinstance(item, str) for item in heading_path
    ):
        raise ValueError("indexed heading path is invalid")
    return IndexedUnit(
        unit_id=row["unit_id"],
        note_id=row["note_id"],
        path=row["path"],
        line_start=row["line_start"],
        line_end=row["line_end"],
        kind=row["kind"],
        representation=row["representation"],
        heading_path=tuple(heading_path),
        content=row["content"],
        content_hash=row["content_hash"],
    )

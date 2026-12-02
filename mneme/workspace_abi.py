"""Mounted-style file operations over one Mneme scope workspace."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .domain import (
    InvalidRecordError,
    MemoryRecord,
    MemoryState,
    RecordNotFound,
    is_default_visible,
)
from .index import MemoryIndex
from .security import safety_error, scan_memory_text
from .storage import MemoryStore
from .storage.locking import exclusive_lock

_EDITABLE_ROOTS = {"notes", "topics", "wiki", "playbooks", "inbox"}


@dataclass(frozen=True, slots=True)
class WorkspaceEntry:
    path: str
    kind: str
    size: int


class MemoryWorkspaceABI:
    def __init__(
        self,
        store: MemoryStore,
        index: MemoryIndex,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.index = index
        self.workspace = store.workspace
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def list(self, path: str = "") -> tuple[WorkspaceEntry, ...]:
        with exclusive_lock(self.workspace.lock_path):
            now = self._now()
            target = self._resolve(path or "notes")
            if not target.exists():
                return ()
            visible_paths = {
                record.path
                for record in self._visible_records(now=now)
            }
            candidates = [target] if target.is_file() else sorted(target.rglob("*"))
            entries: list[WorkspaceEntry] = []
            for candidate in candidates:
                if candidate.name.startswith(".") or candidate.is_symlink():
                    continue
                relative = candidate.relative_to(self.workspace.root).as_posix()
                if candidate.is_file() and relative not in visible_paths:
                    continue
                if candidate.is_dir() and not self._directory_has_visible_file(
                    relative,
                    visible_paths,
                ):
                    continue
                entries.append(
                    WorkspaceEntry(
                        relative,
                        "file" if candidate.is_file() else "dir",
                        candidate.stat().st_size if candidate.is_file() else 0,
                    )
                )
            return tuple(entries)

    def read(self, path: str) -> str:
        with exclusive_lock(self.workspace.lock_path):
            if path == "MEMORY.md":
                target = self.workspace.memory_index_path
                if not target.is_file():
                    raise RecordNotFound("MEMORY.md was not found")
                return target.read_text(encoding="utf-8")
            target = self._resolve(path)
            records = {
                record.path: record
                for record in self._visible_records(now=self._now())
            }
            if path not in records:
                raise RecordNotFound(
                    f"visible memory workspace path {path!r} was not found"
                )
            if not target.is_file():
                raise RecordNotFound(
                    f"memory workspace path {path!r} is not a file"
                )
            return target.read_text(encoding="utf-8")

    def write(
        self,
        path: str,
        content: str,
        *,
        expected_revision: int | None = None,
    ) -> int | None:
        with exclusive_lock(self.workspace.lock_path):
            findings = scan_memory_text(content)
            if findings:
                raise InvalidRecordError(safety_error(findings))
            if path == "MEMORY.md":
                target = self.workspace.memory_index_path
                temp = target.with_suffix(".md.tmp")
                temp.write_text(content, encoding="utf-8")
                temp.replace(target)
                return None
            self._resolve(path)
            existing = next(
                (
                    record
                    for record in self.store.list_records()
                    if record.path == path and record.state is not MemoryState.DELETED
                ),
                None,
            )
            if existing is None:
                note_id = hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]
                record = self.store.create_note(path, content, note_id=note_id)
            else:
                record = self.store.update_note(
                    existing.id,
                    content,
                    expected_revision=(
                        existing.revision
                        if expected_revision is None
                        else expected_revision
                    ),
                )
            self.index.rebuild_note(self.store, record.id)
            return record.revision

    def _resolve(self, path: str) -> Path:
        normalized = Path(path)
        if normalized.is_absolute() or ".." in normalized.parts:
            raise InvalidRecordError("workspace path must stay inside the memory scope")
        first = normalized.parts[0] if normalized.parts else ""
        if first not in _EDITABLE_ROOTS:
            raise InvalidRecordError("workspace path is outside editable memory roots")
        return self.workspace.ensure_safe_path(self.workspace.root / normalized)

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise InvalidRecordError(
                "workspace clock must return timezone-aware time"
            )
        return moment.astimezone(timezone.utc)

    def _visible_records(self, *, now: datetime) -> tuple[MemoryRecord, ...]:
        return tuple(
            record
            for record in self.store.list_records(states=(MemoryState.ACTIVE,))
            if is_default_visible(record, now=now)
        )

    @staticmethod
    def _directory_has_visible_file(
        directory: str,
        visible_paths: set[str],
    ) -> bool:
        prefix = directory.rstrip("/") + "/"
        return any(path.startswith(prefix) for path in visible_paths)

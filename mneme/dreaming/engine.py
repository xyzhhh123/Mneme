"""Stage B: validate and apply staged memory patches."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..domain import InvalidRecordError, MemoryRecord, MemoryState
from ..index import MemoryIndex
from ..storage import MemoryStore
from ..storage.dream_snapshot import (
    begin_dream_transaction,
    capture_scope_snapshot,
    discard_scope_snapshot,
    finish_dream_transaction,
    restore_scope_snapshot,
)
from ..storage.locking import exclusive_lock
from .types import (
    DreamApplyResult,
    DreamOperation,
    DreamOperationKind,
    DreamPatch,
)


class DreamingEngine:
    """Apply one generation-bound patch and record its staging receipt."""

    def __init__(self, store: MemoryStore, index: MemoryIndex) -> None:
        self.store = store
        self.index = index
        self.jobs_dir = store.workspace.dream_jobs_dir
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    def preview(self, patch: DreamPatch) -> tuple[DreamOperation, ...]:
        current = self.store.generation().generation
        if patch.base_generation != current:
            raise InvalidRecordError(
                f"dream patch generation {patch.base_generation} "
                f"does not match current generation {current}"
            )
        return patch.operations

    def apply(self, patch: DreamPatch) -> DreamApplyResult:
        with exclusive_lock(self.store.workspace.lock_path):
            self.preview(patch)
            job_id = uuid4().hex
            patch_path = self.jobs_dir / f"{job_id}.json"
            snapshot = self.jobs_dir / job_id / "snapshot"
            self._snapshot(snapshot)
            self._write_json(
                patch_path,
                {
                    "status": "staged",
                    "patch": _patch_payload(patch),
                },
            )
            begin_dream_transaction(
                self.store.workspace,
                job_id=job_id,
                snapshot=snapshot,
            )
            generation_before = self.store.generation().generation
            backups: list[tuple[DreamOperation, MemoryRecord | None, str | None]] = []
            created_ids: list[str] = []
            touched_ids: list[str] = []

            try:
                for operation in patch.operations:
                    backup = self._backup(operation)
                    backups.append(backup)
                    record = self._apply_operation(operation)
                    if operation.kind is DreamOperationKind.CREATE:
                        created_ids.append(record.id)
                    touched_ids.append(record.id)
                    self.index.rebuild_note(self.store, record.id)
            except Exception as exc:
                self._restore(snapshot)
                self._write_json(
                    patch_path,
                    {
                        "status": "failed",
                        "error": str(exc),
                        "patch": _patch_payload(patch),
                    },
                )
                finish_dream_transaction(self.store.workspace)
                discard_scope_snapshot(snapshot)
                raise

            generation_after = self.store.generation().generation
            result = DreamApplyResult(
                job_id=job_id,
                generation_before=generation_before,
                generation_after=generation_after,
                note_ids=tuple(dict.fromkeys(touched_ids)),
            )
            self._write_json(
                patch_path,
                {
                    "status": "applied",
                    "result": asdict(result),
                    "patch": _patch_payload(patch),
                },
            )
            finish_dream_transaction(self.store.workspace)
            discard_scope_snapshot(snapshot)
            return result

    def _snapshot(self, target: Path) -> None:
        capture_scope_snapshot(self.store.workspace, target)

    def _restore(self, snapshot: Path) -> None:
        restore_scope_snapshot(self.store.workspace, snapshot)

    def _apply_operation(self, operation: DreamOperation) -> MemoryRecord:
        if operation.kind is DreamOperationKind.CREATE:
            assert operation.path is not None
            assert operation.content is not None
            return self.store.create_note(
                operation.path,
                operation.content,
                note_id=operation.note_id,
                evidence_refs=operation.evidence_refs,
            )
        assert operation.note_id is not None
        assert operation.expected_revision is not None
        generation = self.store.generation().generation
        if operation.kind is DreamOperationKind.UPDATE:
            assert operation.content is not None
            return self.store.update_note(
                operation.note_id,
                operation.content,
                expected_revision=operation.expected_revision,
                evidence_refs=operation.evidence_refs or None,
            )
        if operation.kind is DreamOperationKind.RENAME:
            assert operation.new_path is not None
            return self.store.rename_note(
                operation.note_id,
                operation.new_path,
                expected_revision=operation.expected_revision,
            )
        if operation.kind is DreamOperationKind.RESTORE:
            return self.store.transition_state(
                operation.note_id,
                MemoryState.ACTIVE,
                expected_revision=operation.expected_revision,
                reason=operation.reason or "dreaming-restore",
            )
        if operation.kind is DreamOperationKind.SUPERSEDE:
            assert operation.superseded_by is not None
            return self.store.supersede_note(
                operation.note_id,
                operation.superseded_by,
                expected_revision=operation.expected_revision,
                expected_generation=generation,
                actor="mneme:dreaming",
                reason=operation.reason or "dreaming-supersede",
                evidence_refs=operation.evidence_refs,
            )
        if operation.kind is DreamOperationKind.ARCHIVE:
            return self.store.transition_state(
                operation.note_id,
                MemoryState.ARCHIVED,
                expected_revision=operation.expected_revision,
                expected_generation=generation,
                actor="mneme:dreaming",
                reason=operation.reason or "dreaming-archive",
                evidence_refs=operation.evidence_refs,
            )
        if operation.kind is DreamOperationKind.DELETE:
            self.store.delete_note(
                operation.note_id,
                expected_revision=operation.expected_revision,
                expected_generation=generation,
                actor="mneme:dreaming",
                hard=operation.hard_delete,
                reason=operation.reason,
                evidence_refs=operation.evidence_refs,
            )
            record = self.store.get(operation.note_id)
            if record is not None:
                return record
            return MemoryRecord(
                id=operation.note_id,
                scope=self.store.scope,
                scope_id=self.store.scope_id,
                state=MemoryState.DELETED,
                path="notes/deleted.md",
                revision=operation.expected_revision,
                content_hash="0" * 64,
                evidence_refs=(),
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        raise InvalidRecordError(f"unsupported dream operation {operation.kind}")

    def _backup(
        self,
        operation: DreamOperation,
    ) -> tuple[DreamOperation, MemoryRecord | None, str | None]:
        reference = operation.note_id
        if operation.kind is DreamOperationKind.CREATE:
            return operation, None, None
        if not reference:
            return operation, None, None
        record = self.store.get(reference)
        content = (
            self.store.read_note(reference)
            if record is not None and record.state is not MemoryState.DELETED
            else None
        )
        return operation, record, content

    def _rollback(
        self,
        backups: list[tuple[DreamOperation, MemoryRecord | None, str | None]],
        created_ids: list[str],
    ) -> None:
        for note_id in reversed(created_ids):
            try:
                record = self.store.get(note_id)
                if record is not None:
                    self.store.delete_note(
                        note_id,
                        expected_revision=record.revision,
                        expected_generation=self.store.generation().generation,
                        actor="mneme:dreaming-rollback",
                        hard=True,
                        reason="dreaming-rollback",
                        evidence_refs=record.evidence_refs,
                    )
                    self.index.rebuild_note(self.store, note_id)
            except Exception:
                continue
        for operation, before, content in reversed(backups):
            if before is None or operation.kind is DreamOperationKind.CREATE:
                continue
            try:
                current = self.store.get(before.id)
                if current is None:
                    continue
                if operation.kind is DreamOperationKind.UPDATE and content is not None:
                    self.store.update_note(
                        before.id,
                        content,
                        expected_revision=current.revision,
                    )
                elif operation.kind is DreamOperationKind.RENAME:
                    if current.path != before.path:
                        self.store.rename_note(
                            before.id,
                            before.path,
                            expected_revision=current.revision,
                        )
                elif operation.kind is DreamOperationKind.RESTORE:
                    if current.state is MemoryState.ACTIVE:
                        self.store.transition_state(
                            before.id,
                            before.state,
                            expected_revision=current.revision,
                            expected_generation=self.store.generation().generation,
                            actor="mneme:dreaming-rollback",
                            reason="dreaming-rollback",
                            evidence_refs=before.evidence_refs,
                        )
                elif (
                    operation.kind is DreamOperationKind.ARCHIVE
                    and current.state is MemoryState.ARCHIVED
                ):
                    self.store.transition_state(
                        before.id,
                        MemoryState.ACTIVE,
                        expected_revision=current.revision,
                        reason="dreaming-rollback",
                    )
                self.index.rebuild_note(self.store, before.id)
            except Exception:
                continue

    @staticmethod
    def _write_json(path: Path, payload: object) -> None:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        temp.replace(path)


def _patch_payload(patch: DreamPatch) -> dict[str, object]:
    return {
        "base_generation": patch.base_generation,
        "operations": [
            {
                "kind": operation.kind.value,
                "note_id": operation.note_id,
                "path": operation.path,
                "new_path": operation.new_path,
                "superseded_by": operation.superseded_by,
                "content": operation.content,
                "expected_revision": operation.expected_revision,
                "evidence_refs": [
                    {
                        "source_id": ref.source_id,
                        "session_id": ref.session_id,
                        "event_index": ref.event_index,
                        "content_hash": ref.content_hash,
                    }
                    for ref in operation.evidence_refs
                ],
                "reason": operation.reason,
                "hard_delete": operation.hard_delete,
            }
            for operation in patch.operations
        ],
    }

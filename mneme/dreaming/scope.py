"""Bounded, evidence-preserving scope consolidation on top of Dreaming."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath

from ..domain import (
    EvidenceRef,
    InvalidRecordError,
    MemoryError,
    MemoryRecord,
    MemoryState,
)
from ..index import MemoryIndex
from ..storage import MemoryStore
from ..usage import UsageStore
from .engine import DreamingEngine
from .types import DreamApplyResult, DreamOperation, DreamOperationKind, DreamPatch

_MARKDOWN_LINK = re.compile(
    r"\[([^\]]*)\]\(([^)\s]+)(\s+['\"][^'\"]*['\"])?\)"
)


@dataclass(frozen=True, slots=True)
class ScopeConsolidationPolicy:
    max_notes: int = 64
    max_groups: int = 8
    max_group_size: int = 8

    def __post_init__(self) -> None:
        for name in ("max_notes", "max_groups", "max_group_size"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise InvalidRecordError(f"{name} must be a positive integer")
        if self.max_notes < 2:
            raise InvalidRecordError("max_notes must be at least 2")
        if self.max_group_size < 2:
            raise InvalidRecordError("max_group_size must be at least 2")


@dataclass(frozen=True, slots=True)
class ConsolidationCandidate:
    kind: str
    note_ids: tuple[str, ...]
    paths: tuple[str, ...]
    canonical_note_id: str | None
    reason: str

    def __post_init__(self) -> None:
        if self.kind not in {"duplicate", "conflict"}:
            raise InvalidRecordError("candidate kind must be duplicate or conflict")
        if not self.note_ids or len(self.note_ids) != len(self.paths):
            raise InvalidRecordError("candidate note IDs and paths must align")
        if self.kind == "duplicate" and not self.canonical_note_id:
            raise InvalidRecordError("duplicate candidate requires canonical note")


@dataclass(frozen=True, slots=True)
class ScopeConsolidationResult:
    candidates: tuple[ConsolidationCandidate, ...]
    applied: tuple[DreamApplyResult, ...]
    conflicts: tuple[ConsolidationCandidate, ...]
    skipped: tuple[ConsolidationCandidate, ...]
    next_cursor: str = ""


class ScopeConsolidator:
    """Select bounded duplicate/conflict candidates and apply grouped patches."""

    def __init__(
        self,
        store: MemoryStore,
        index: MemoryIndex,
        engine: DreamingEngine,
        usage: UsageStore | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.index = index
        self.engine = engine
        self.usage = usage
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def collect(
        self,
        *,
        cursor: str = "",
        policy: ScopeConsolidationPolicy | None = None,
    ) -> tuple[ConsolidationCandidate, ...]:
        candidates, _next_cursor = self.collect_page(
            cursor=cursor,
            policy=policy,
        )
        return candidates

    def collect_page(
        self,
        *,
        cursor: str = "",
        policy: ScopeConsolidationPolicy | None = None,
    ) -> tuple[tuple[ConsolidationCandidate, ...], str]:
        settings = policy or ScopeConsolidationPolicy()
        if not isinstance(cursor, str):
            raise InvalidRecordError("cursor must be a string")
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise InvalidRecordError("scope clock must return timezone-aware time")
        member_limit = min(settings.max_notes, settings.max_group_size)
        seed_page, next_cursor = self.index.scope_candidate_seeds(
            now=now,
            cursor=cursor,
            max_groups=settings.max_groups,
            member_limit=member_limit,
        )
        candidates: list[ConsolidationCandidate] = []
        for seed in seed_page:
            note_ids = tuple(str(item) for item in seed["note_ids"])
            paths = tuple(str(item) for item in seed["paths"])
            kind = str(seed["kind"])
            canonical_note_id = None
            if kind == "duplicate":
                records = tuple(
                    record
                    for record in (self.store.get(note_id) for note_id in note_ids)
                    if record is not None
                )
                if len(records) != len(note_ids):
                    continue
                canonical_note_id = self._canonical(records).id
            candidates.append(
                ConsolidationCandidate(
                    kind=kind,
                    note_ids=note_ids,
                    paths=paths,
                    canonical_note_id=canonical_note_id,
                    reason=str(seed["reason"]),
                )
            )

        return tuple(candidates), next_cursor

    def consolidate(
        self,
        *,
        cursor: str = "",
        policy: ScopeConsolidationPolicy | None = None,
    ) -> ScopeConsolidationResult:
        candidates, next_cursor = self.collect_page(
            cursor=cursor,
            policy=policy,
        )
        applied: list[DreamApplyResult] = []
        conflicts: list[ConsolidationCandidate] = []
        skipped: list[ConsolidationCandidate] = []
        for candidate in candidates:
            if candidate.kind == "conflict":
                conflicts.append(candidate)
                continue
            try:
                patch = self.patch_for_candidate(candidate)
                if patch is None:
                    skipped.append(candidate)
                    continue
                applied.append(self.engine.apply(patch))
            except (MemoryError, ValueError):
                skipped.append(candidate)
        return ScopeConsolidationResult(
            candidates=candidates,
            applied=tuple(applied),
            conflicts=tuple(conflicts),
            skipped=tuple(skipped),
            next_cursor=next_cursor,
        )

    def patch_for_candidate(
        self,
        candidate: ConsolidationCandidate,
    ) -> DreamPatch | None:
        if candidate.kind != "duplicate" or not candidate.canonical_note_id:
            return None
        records = {
            record.id: record
            for record in (
                self.store.get(note_id) for note_id in candidate.note_ids
            )
            if record is not None
        }
        if set(records) != set(candidate.note_ids):
            return None
        canonical = records[candidate.canonical_note_id]
        duplicates = tuple(
            records[note_id]
            for note_id in candidate.note_ids
            if note_id != canonical.id
        )
        if any(not record.evidence_refs for record in (canonical, *duplicates)):
            return None

        duplicate_paths = {
            record.path: canonical.path
            for record in duplicates
        }
        contents: dict[str, str] = {
            canonical.id: _rewrite_links(
                self.store.read_note(canonical.id),
                source_path=canonical.path,
                replacements=duplicate_paths,
            )
        }
        affected_ids = {
            source_id
            for duplicate in duplicates
            for source_id, _label in self.index.backlinks(duplicate.id)
            if source_id not in {record.id for record in duplicates}
        }
        for source_id in sorted(affected_ids):
            source = self.store.get(source_id)
            if source is None or source.state is not MemoryState.ACTIVE:
                continue
            rewritten = _rewrite_links(
                self.store.read_note(source_id),
                source_path=source.path,
                replacements=duplicate_paths,
            )
            if rewritten != self.store.read_note(source_id):
                contents[source_id] = rewritten

        merged_refs = _merge_refs(
            *(record.evidence_refs for record in (canonical, *duplicates))
        )
        operations: list[DreamOperation] = []
        for note_id in sorted(contents):
            record = records.get(note_id) or self.store.get(note_id)
            if record is None:
                continue
            content = contents[note_id]
            existing = self.store.read_note(note_id)
            if content == existing and note_id != canonical.id:
                continue
            operations.append(
                DreamOperation(
                    kind=DreamOperationKind.UPDATE,
                    note_id=note_id,
                    content=content,
                    expected_revision=record.revision,
                    evidence_refs=(
                        merged_refs if note_id == canonical.id else record.evidence_refs
                    ),
                )
            )
        for duplicate in duplicates:
            operations.append(
                DreamOperation(
                    kind=DreamOperationKind.SUPERSEDE,
                    note_id=duplicate.id,
                    superseded_by=canonical.id,
                    expected_revision=duplicate.revision,
                    evidence_refs=duplicate.evidence_refs,
                    reason=f"scope-consolidation: duplicate of {canonical.path}",
                )
            )
        if len(operations) < 2:
            return None
        return DreamPatch(
            base_generation=self.store.generation().generation,
            operations=tuple(operations),
        )

    def _canonical(self, records: tuple[MemoryRecord, ...]) -> MemoryRecord:
        usage = self.usage.all() if self.usage is not None else {}
        return min(
            records,
            key=lambda record: (
                -_usage_counts(usage, record.id),
                -(
                    record.last_verified_at.timestamp()
                    if record.last_verified_at is not None
                    else 0.0
                ),
                record.created_at.timestamp(),
                record.id,
            ),
        )


def _usage_counts(usage: dict[str, object], note_id: str) -> int:
    record = usage.get(note_id)
    if record is None:
        return 0
    return (
        int(getattr(record, "citation_count", 0)) * 3
        + int(getattr(record, "read_count", 0)) * 2
        + int(getattr(record, "retrieval_count", 0))
    )


def _merge_refs(*groups: tuple[EvidenceRef, ...]) -> tuple[EvidenceRef, ...]:
    return tuple(
        {
            (ref.source_id, ref.content_hash): ref
            for ref in (item for group in groups for item in group)
        }.values()
    )


def _rewrite_links(
    content: str,
    *,
    source_path: str,
    replacements: dict[str, str],
) -> str:
    base = PurePosixPath(source_path).parent

    def replace(match: re.Match[str]) -> str:
        label, raw_target, suffix = match.groups()
        path_part, marker, fragment = raw_target.partition("#")
        if "://" in path_part or path_part.startswith("#"):
            return match.group(0)
        target = posixpath.normpath((base / path_part).as_posix())
        if target == ".." or target.startswith("../"):
            return match.group(0)
        replacement = replacements.get(target)
        if replacement is None:
            return match.group(0)
        relative = posixpath.relpath(replacement, start=str(base))
        rewritten = relative
        if marker:
            rewritten += f"#{fragment}"
        return f"[{label}]({rewritten}{suffix or ''})"

    return _MARKDOWN_LINK.sub(replace, content)

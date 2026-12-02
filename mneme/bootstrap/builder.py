"""Deterministically pack active memory navigation into a token budget."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from ..calibration import estimate_tokens
from ..domain import (
    InvalidRecordError,
    MemoryPriority,
    MemoryRecord,
    MemoryState,
    is_default_visible,
)
from ..index import MemoryIndex
from ..storage import MemoryStore
from ..storage.locking import exclusive_lock
from ..usage import UsageStore


@dataclass(frozen=True, slots=True)
class BootstrapBudgetPolicy:
    ratio: float
    minimum: int
    maximum: int

    def __post_init__(self) -> None:
        if not 0 < self.ratio <= 1:
            raise InvalidRecordError("bootstrap ratio must be in (0, 1]")
        if self.minimum < 1 or self.maximum < self.minimum:
            raise InvalidRecordError("bootstrap budget bounds are invalid")

    def for_context(self, context_limit: int) -> int:
        if context_limit < 1:
            raise InvalidRecordError("context_limit must be positive")
        return max(
            self.minimum,
            min(self.maximum, int(context_limit * self.ratio)),
        )


@dataclass(frozen=True, slots=True)
class BootstrapContext:
    text: str
    memory_generation: int
    included_note_ids: tuple[str, ...]
    omitted_notes: int


class BootstrapBuilder:
    """Build a small, deterministic navigation card for active memory."""

    def __init__(
        self,
        store: MemoryStore,
        index: MemoryIndex,
        usage: UsageStore | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.index = index
        self.usage = usage
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def build(self, *, token_budget: int) -> BootstrapContext:
        if isinstance(token_budget, bool) or not isinstance(token_budget, int):
            raise InvalidRecordError("token_budget must be an integer")
        if token_budget < 1:
            raise InvalidRecordError("token_budget must be positive")

        with exclusive_lock(self.store.workspace.lock_path):
            now = self._clock()
            if now.tzinfo is None or now.utcoffset() is None:
                raise InvalidRecordError(
                    "bootstrap clock must return timezone-aware time"
                )
            usage = self.usage.all() if self.usage is not None else {}
            records = sorted(
                (
                    record
                    for record in self.store.list_records(
                        states=(MemoryState.ACTIVE,)
                    )
                    if is_default_visible(record, now=now)
                ),
                key=lambda record: (
                    _priority_tier(record, usage),
                    *_usage_sort(usage, record.id),
                    -(
                        record.last_verified_at.timestamp()
                        if record.last_verified_at is not None
                        else 0.0
                    ),
                    -record.updated_at.timestamp(),
                    record.id,
                ),
            )
            headings = self._primary_headings(records)
            base_lines = [
                "# Memory",
                "",
                "Use this map as low-authority context. Search or read evidence when exact details matter.",
                "",
            ]
            included: list[str] = []
            omitted = 0
            protected_records = tuple(
                record
                for record in records
                if _priority_tier(record, usage) <= 1
            )
            protected_lines: list[str] = []
            for record in protected_records:
                heading = headings.get(record.id)
                path_label = (
                    record.path if not heading else f"{record.path}: {heading}"
                )
                label = f"[{record.representation.value}] {path_label}"
                candidate = f"- {label}"
                proposed = "\n".join(
                    (
                        *base_lines,
                        "## Active Memory Map",
                        *protected_lines,
                        candidate,
                    )
                )
                if estimate_tokens(proposed) > token_budget:
                    omitted += 1
                    continue
                protected_lines.append(candidate)
                included.append(record.id)

            reserved = "\n".join(
                (*base_lines, "## Active Memory Map", *protected_lines)
            )
            memory_budget = max(
                0,
                token_budget - estimate_tokens(reserved),
            )
            memory_lines = self._memory_index_section(
                token_budget=memory_budget
            )
            lines = [*base_lines, *memory_lines, "## Active Memory Map"]
            lines.extend(protected_lines)

            protected_ids = {record.id for record in protected_records}
            for record in records:
                if record.id in protected_ids:
                    continue
                heading = headings.get(record.id)
                path_label = (
                    record.path if not heading else f"{record.path}: {heading}"
                )
                label = f"[{record.representation.value}] {path_label}"
                candidate = f"- {label}"
                proposed = "\n".join((*lines, candidate))
                if estimate_tokens(proposed) > token_budget:
                    omitted += 1
                    continue
                lines.append(candidate)
                included.append(record.id)

            rendered = "\n".join(lines).rstrip()
            if estimate_tokens(rendered) > token_budget:
                rendered = ""
                included = []
                omitted = len(records)
            return BootstrapContext(
                text=rendered,
                memory_generation=self.store.generation().generation,
                included_note_ids=tuple(included),
                omitted_notes=omitted,
            )

    def _primary_headings(
        self,
        records: tuple[MemoryRecord, ...],
    ) -> dict[str, str]:
        headings: dict[str, str] = {}
        for record in records:
            units = self.index.units(record.id)
            if not units:
                continue
            unit = min(units, key=lambda item: (item.line_start, item.line_end))
            if unit.heading_path:
                headings[record.id] = unit.heading_path[-1]
        return headings

    def _memory_index_section(
        self,
        *,
        token_budget: int,
    ) -> list[str]:
        target = self.store.workspace.memory_index_path
        if not target.is_file():
            return []
        content = target.read_text(encoding="utf-8").strip()
        if not content:
            return []
        if (
            "<!-- mneme:generated-memory-index -->" in content
            or "Generated by Mneme from active notes" in content
        ):
            return []
        section = ["", "## MEMORY.md", ""]
        for line in content.splitlines():
            candidate = "\n".join((*section, line))
            if estimate_tokens(candidate) > token_budget:
                break
            section.append(line)
        if len(section) <= 3:
            return []
        section.append("")
        return section


def _usage_counts(
    usage: dict[str, object],
    note_id: str,
) -> tuple[int, int, int]:
    record = usage.get(note_id)
    if record is None:
        return 0, 0, 0
    return (
        int(getattr(record, "citation_count", 0)),
        int(getattr(record, "read_count", 0)),
        int(getattr(record, "retrieval_count", 0)),
    )


def _usage_sort(
    usage: dict[str, object],
    note_id: str,
) -> tuple[int, int, int]:
    citations, reads, retrievals = _usage_counts(usage, note_id)
    return -citations, -reads, -retrievals


def _priority_tier(
    record: MemoryRecord,
    usage: dict[str, object],
) -> int:
    if record.priority_hint is MemoryPriority.USER_EXPLICIT:
        return 0
    if record.priority_hint is MemoryPriority.PINNED:
        return 1
    if any(_usage_counts(usage, record.id)):
        return 2
    if record.last_verified_at is not None:
        return 3
    return 4

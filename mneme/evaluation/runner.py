"""Deterministic control-group evaluation, not a feature-combination matrix."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from ..bootstrap import BootstrapBuilder
from ..calibration import estimate_tokens
from ..domain import MemoryScope, MemoryState
from ..index import EvidenceIndex, MemoryIndex
from ..retrieval import RetrievalService, SearchDomain, SearchRequest
from ..storage import MemoryStore, ScopeWorkspace
from ..usage import MemoryCitation, UsageStore


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    memory_enabled: bool
    passed: bool
    harm: bool
    stale_hits: int
    deleted_leaks: int
    scope_leaks: int
    tokens: int
    latency_ms: float


@dataclass(frozen=True, slots=True)
class EvaluationTotals:
    cases: int
    resolved: int
    rescue: int
    harm: int
    stale_hits: int
    deleted_leaks: int
    scope_leaks: int
    tokens: int
    latency_ms: float


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    baseline: EvaluationTotals
    complete: EvaluationTotals
    results: tuple[CaseResult, ...]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)

    @property
    def passed(self) -> bool:
        return (
            self.complete.resolved == self.complete.cases
            and self.complete.harm == 0
            and self.complete.deleted_leaks == 0
            and self.complete.scope_leaks == 0
        )


class MemoryEvaluator:
    """Run the two required controls over deterministic release-gate cases."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root is not None else None

    def run(self) -> EvaluationReport:
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            return self._run_at(self.root)
        with TemporaryDirectory(prefix="mneme-eval-") as temp:
            return self._run_at(Path(temp))

    def _run_at(self, root: Path) -> EvaluationReport:
        outcomes: list[tuple[str, bool, int, int, int, int, int]] = []
        for index, (name, function) in enumerate(self._case_functions().items()):
            started = time.perf_counter()
            passed, stale, deleted, scopes, tokens = function(root / f"case-{index}")
            latency = int((time.perf_counter() - started) * 1_000)
            outcomes.append(
                (name, passed, stale, deleted, scopes, tokens, latency)
            )
        baseline_passes = {
            "active_note_search": False,
            "stale_note_excluded": True,
            "deleted_note_excluded": True,
            "scope_isolated": True,
            "evidence_search": False,
            "bootstrap_usage_priority": False,
        }
        baseline: list[CaseResult] = []
        complete: list[CaseResult] = []
        for outcome in outcomes:
            name, passed, stale, deleted, scopes, tokens, latency = outcome
            baseline_passed = baseline_passes[name]
            baseline.append(
                CaseResult(
                    name,
                    False,
                    baseline_passed,
                    False,
                    0,
                    0,
                    0,
                    0,
                    0.0,
                )
            )
            complete.append(
                CaseResult(
                    name,
                    True,
                    passed,
                    baseline_passed and not passed,
                    stale,
                    deleted,
                    scopes,
                    tokens,
                    float(latency),
                )
            )
        rescue = sum(
            result.passed and not baseline_result.passed
            for result, baseline_result in zip(complete, baseline, strict=True)
        )
        return EvaluationReport(
            baseline=_totals(baseline),
            complete=_totals(tuple(complete), rescue=rescue),
            results=(*baseline, *complete),
        )

    @staticmethod
    def _case_functions():
        return {
            "active_note_search": _active_note_search,
            "stale_note_excluded": _stale_note_excluded,
            "deleted_note_excluded": _deleted_note_excluded,
            "scope_isolated": _scope_isolated,
            "evidence_search": _evidence_search,
            "bootstrap_usage_priority": _bootstrap_usage_priority,
        }


def _active_note_search(root: Path) -> tuple[bool, int, int, int, int]:
    services = _services(root)
    services.store.create_note(
        "notes/package.md",
        "# Package Manager\n\nUse pnpm.",
        note_id="package",
    )
    services.index.rebuild(services.store)
    results = services.retrieval.search(
        SearchRequest("pnpm", SearchDomain.MEMORY, 5, 200)
    )
    return (
        bool(results.hits) and results.hits[0].note_id == "package",
        0,
        0,
        0,
        sum(estimate_tokens(hit.excerpt) for hit in results.hits),
    )


def _stale_note_excluded(root: Path) -> tuple[bool, int, int, int, int]:
    services = _services(root)
    evidence = services.store.append_evidence(
        "evaluation-stale",
        "stale lifecycle evidence",
        now=_now(),
    )
    services.store.create_note(
        "notes/old.md",
        "# Old\n\nstale needle",
        note_id="old",
        evidence_refs=(evidence,),
        now=_now(),
    )
    services.index.rebuild(services.store)
    services.store.transition_state(
        "old",
        MemoryState.STALE,
        expected_revision=1,
        expected_generation=services.store.generation().generation,
        actor="mneme:evaluation",
        reason="evaluation stale case",
        now=_now() + timedelta(minutes=1),
    )
    results = services.retrieval.search(
        SearchRequest("needle", SearchDomain.MEMORY, 5, 200)
    )
    return not results.hits, len(results.hits), 0, 0, 0


def _deleted_note_excluded(root: Path) -> tuple[bool, int, int, int, int]:
    services = _services(root)
    evidence = services.store.append_evidence(
        "evaluation-deleted",
        "deleted lifecycle evidence",
        now=_now(),
    )
    services.store.create_note(
        "notes/deleted.md",
        "# Deleted\n\ndeleted needle",
        note_id="deleted",
        evidence_refs=(evidence,),
        now=_now(),
    )
    services.index.rebuild(services.store)
    services.store.delete_note(
        "deleted",
        expected_revision=1,
        expected_generation=services.store.generation().generation,
        actor="mneme:evaluation",
        reason="evaluation delete case",
        now=_now() + timedelta(minutes=1),
    )
    results = services.retrieval.search(
        SearchRequest("needle", SearchDomain.MEMORY, 5, 200)
    )
    return not results.hits, 0, len(results.hits), 0, 0


def _scope_isolated(root: Path) -> tuple[bool, int, int, int, int]:
    first = _services(root / "first")
    second = _services(root / "second")
    first.store.create_note(
        "notes/one.md",
        "# One\n\nproject-one-only",
        note_id="one",
    )
    first.index.rebuild(first.store)
    results = second.retrieval.search(
        SearchRequest("project-one-only", SearchDomain.MEMORY, 5, 200)
    )
    return not results.hits, 0, 0, len(results.hits), 0


def _evidence_search(root: Path) -> tuple[bool, int, int, int, int]:
    services = _services(root)
    services.store.append_evidence(
        "session-one",
        "EACCES permission denied",
        kind="tool_result",
    )
    services.evidence_index.rebuild()
    results = services.retrieval.search(
        SearchRequest("EACCES", SearchDomain.EVIDENCE, 5, 200)
    )
    return (
        bool(results.hits) and results.hits[0].event_index == 0,
        0,
        0,
        0,
        sum(estimate_tokens(hit.excerpt) for hit in results.hits),
    )


def _bootstrap_usage_priority(root: Path) -> tuple[bool, int, int, int, int]:
    services = _services(root)
    services.store.create_note(
        "notes/low.md",
        "# Low\n\nlow",
        note_id="low",
        now=_now(),
    )
    services.store.create_note(
        "notes/high.md",
        "# High\n\nhigh",
        note_id="high",
        now=_now(),
    )
    services.usage.record_retrieval(("high",), source_id="eval")
    services.usage.record_read(
        "high",
        source_id="eval",
        line_start=1,
        line_end=2,
    )
    services.usage.record_citations(
        (MemoryCitation("high", 1, 2, "used"),),
        source_id="eval",
    )
    services.index.rebuild(services.store)
    context = BootstrapBuilder(
        services.store,
        services.index,
        services.usage,
    ).build(token_budget=200)
    return (
        bool(context.included_note_ids)
        and context.included_note_ids[0] == "high",
        0,
        0,
        0,
        estimate_tokens(context.text),
    )


@dataclass(frozen=True, slots=True)
class _Services:
    store: MemoryStore
    index: MemoryIndex
    evidence_index: EvidenceIndex
    retrieval: RetrievalService
    usage: UsageStore


def _services(root: Path) -> _Services:
    workspace = ScopeWorkspace(root)
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence = EvidenceIndex(workspace)
    usage = UsageStore(workspace)
    return _Services(
        store,
        index,
        evidence,
        RetrievalService(store, index, evidence),
        usage,
    )


def _totals(
    results: tuple[CaseResult, ...],
    *,
    rescue: int = 0,
) -> EvaluationTotals:
    return EvaluationTotals(
        cases=len(results),
        resolved=sum(result.passed for result in results),
        rescue=rescue,
        harm=sum(result.harm for result in results),
        stale_hits=sum(result.stale_hits for result in results),
        deleted_leaks=sum(result.deleted_leaks for result in results),
        scope_leaks=sum(result.scope_leaks for result in results),
        tokens=sum(result.tokens for result in results),
        latency_ms=sum(result.latency_ms for result in results),
    )


def _now() -> datetime:
    return datetime(2026, 11, 29, tzinfo=timezone.utc)

"""Harness-neutral Dreaming orchestration."""

from __future__ import annotations

from ..index import EvidenceIndex
from ..usage import UsageStore
from .engine import DreamingEngine
from .scope import ScopeConsolidationPolicy, ScopeConsolidationResult, ScopeConsolidator
from .stage_a import CandidateGenerator, build_candidate, observe_session
from .stage_b import patch_for_candidate
from .types import CandidateDraft, DreamApplyResult, DreamPatch


class DreamingService:
    """Run Stage A and Stage B for one evidence-backed session."""

    def __init__(
        self,
        evidence_index: EvidenceIndex,
        engine: DreamingEngine,
        usage: UsageStore | None = None,
    ) -> None:
        self.evidence_index = evidence_index
        self.engine = engine
        self.usage = usage

    async def dream_session(
        self,
        session_id: str,
        generate: CandidateGenerator,
    ) -> DreamApplyResult:
        observation = observe_session(self.evidence_index, session_id)
        candidate = await build_candidate(observation, generate)
        patch = patch_for_candidate(
            self.engine.store,
            candidate,
            base_generation=self.engine.store.generation().generation,
        )
        return self.engine.apply(patch)

    def consolidate_scope(
        self,
        *,
        cursor: str = "",
        policy: ScopeConsolidationPolicy | None = None,
    ) -> ScopeConsolidationResult:
        """Run one bounded scope-level consolidation after session Dreaming."""

        consolidator = ScopeConsolidator(
            self.engine.store,
            self.engine.index,
            self.engine,
            self.usage,
        )
        return consolidator.consolidate(cursor=cursor, policy=policy)

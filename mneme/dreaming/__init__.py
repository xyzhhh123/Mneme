"""Evidence-driven memory consolidation."""

from .engine import DreamingEngine
from .provider import ProviderCandidateGenerator, candidate_from_text
from .scheduler import (
    DreamDrainResult,
    DreamJob,
    DreamingScheduler,
    DreamRunResult,
)
from .scope import (
    ConsolidationCandidate,
    ScopeConsolidationPolicy,
    ScopeConsolidationResult,
    ScopeConsolidator,
)
from .service import DreamingService
from .stage_a import build_candidate, observe_session
from .stage_b import patch_for_candidate
from .types import (
    CandidateDraft,
    DreamApplyResult,
    DreamOperation,
    DreamOperationKind,
    DreamPatch,
    SessionObservation,
)

__all__ = [
    "CandidateDraft",
    "ConsolidationCandidate",
    "DreamApplyResult",
    "DreamOperation",
    "DreamOperationKind",
    "DreamPatch",
    "DreamingEngine",
    "DreamingScheduler",
    "DreamDrainResult",
    "DreamJob",
    "DreamRunResult",
    "DreamingService",
    "ProviderCandidateGenerator",
    "ScopeConsolidationPolicy",
    "ScopeConsolidationResult",
    "ScopeConsolidator",
    "SessionObservation",
    "build_candidate",
    "candidate_from_text",
    "observe_session",
    "patch_for_candidate",
]

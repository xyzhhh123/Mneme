"""Lexical retrieval and bounded reads over memory and evidence."""

from .service import RetrievalService
from .policy import RetrievalPolicy, RouteBudget
from .types import (
    ReadResult,
    RouteDiagnostic,
    RouteContribution,
    SearchDomain,
    SearchHit,
    SearchRequest,
    SearchResults,
)

__all__ = [
    "ReadResult",
    "RetrievalPolicy",
    "RouteBudget",
    "RouteDiagnostic",
    "RouteContribution",
    "RetrievalService",
    "SearchDomain",
    "SearchHit",
    "SearchRequest",
    "SearchResults",
]

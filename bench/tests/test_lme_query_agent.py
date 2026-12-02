import asyncio

import pytest

from bench.lme_query_agent import LmeQueryAgent
from mneme import (
    ReadResult,
    RecordNotFound,
    RouteDiagnostic,
    RouteContribution,
    SearchDomain,
    SearchHit,
    SearchRequest,
    SearchResults,
)
from mneme.ai import AssistantMessage, ModelSpec, StreamDone, Usage
from mneme.ai.types import ToolCallBlock


def _spec() -> ModelSpec:
    return ModelSpec(
        provider="fake",
        model="fake",
        base_url="",
        context_window=32_000,
        max_output_tokens=4_096,
    )


class ScriptedProvider:
    def __init__(self, messages: list[AssistantMessage]) -> None:
        self.spec = _spec()
        self.messages = messages
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        message = self.messages[min(len(self.requests) - 1, len(self.messages) - 1)]
        yield StreamDone(
            stop_reason=message.stop_reason or "stop",
            message=message,
            usage=Usage(input_tokens=10, output_tokens=5),
        )


class FakeRetrieval:
    def __init__(
        self,
        hits_by_query: dict[str, tuple[SearchHit, ...]],
        diagnostics: tuple[RouteDiagnostic, ...] = (),
        *,
        evidence_read_error: str | None = None,
    ) -> None:
        self.hits_by_query = hits_by_query
        self.diagnostics = diagnostics
        self.evidence_read_error = evidence_read_error
        self.searches: list[SearchRequest] = []
        self.evidence_reads: list[
            tuple[str, int, str, int, int | None, int | None]
        ] = []
        self.element_reads: list[tuple[str, int]] = []

    def search(self, request: SearchRequest) -> SearchResults:
        self.searches.append(request)
        return SearchResults(
            request=request,
            hits=self.hits_by_query.get(request.query, ()),
            route_diagnostics=self.diagnostics,
        )

    def read_evidence(
        self,
        session_id: str,
        event_index: int,
        content_hash: str,
        *,
        max_chars: int,
        content_start: int | None = None,
        content_end: int | None = None,
    ) -> ReadResult:
        self.evidence_reads.append(
            (
                session_id,
                event_index,
                content_hash,
                max_chars,
                content_start,
                content_end,
            )
        )
        if self.evidence_read_error is not None:
            raise RecordNotFound(self.evidence_read_error)
        content = f"exact evidence for {session_id}#{event_index}"
        if content_start is not None:
            content = content[content_start : content_end]
        truncated = len(content) > max_chars
        return ReadResult(
            domain=SearchDomain.EVIDENCE,
            source_id=f"session:{session_id}#event-{event_index}",
            content=content[:max_chars],
            line_start=event_index + 1,
            line_end=event_index + 1,
            content_hash=content_hash,
            truncated=truncated,
        )

    def read_evidence_element(self, element_id: str, *, max_chars: int) -> ReadResult:
        self.element_reads.append((element_id, max_chars))
        content = {
            "element-short-description": "Required field: Short description",
            "element-configuration-item": "Optional field: Configuration item",
            "element-duplicate-a": "Repeated body",
            "element-duplicate-b": "Repeated body",
        }.get(element_id, f"exact element for {element_id}")
        return ReadResult(
            domain=SearchDomain.EVIDENCE,
            source_id=element_id,
            content=content[:max_chars],
            line_start=1,
            line_end=1,
            content_hash=f"element-hash-{element_id}",
            truncated=len(content) > max_chars,
        )

    def read_memory(self, *args, **kwargs) -> ReadResult:
        raise AssertionError("memory reads were not expected")


def _evidence_hit(
    *,
    session_id: str,
    event_index: int,
    excerpt: str,
    element_id: str | None = None,
) -> SearchHit:
    source_id = element_id or f"element-{session_id}-{event_index}"
    return SearchHit(
        domain=SearchDomain.EVIDENCE,
        source_id=source_id,
        session_id=session_id,
        event_index=event_index,
        kind="benchmark_trajectory",
        excerpt=excerpt,
        score=1.0,
        content_hash=f"hash-{session_id}",
        document_type="element",
        parent_source_id=f"session:{session_id}#event-{event_index}",
        element_id=element_id,
        page_title="Alpha form",
        role="textbox",
        name="Configuration item",
        routes=(
            RouteContribution(
                route="evidence_element_fts",
                rank=1,
                score=2.0,
            ),
        ),
    )


def _call(call_id: str, name: str, arguments: dict) -> AssistantMessage:
    return AssistantMessage(
        [ToolCallBlock(id=call_id, name=name, arguments=arguments)],
        stop_reason="tool_use",
    )


def test_query_agent_searches_reads_and_rehydrates_submission() -> None:
    hit = _evidence_hit(session_id="s1", event_index=2, excerpt="Alpha excerpt")
    retrieval = FakeRetrieval({"alpha": (hit,)})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {
                    "query": "alpha",
                    "domain": "evidence",
                    "limit": 6,
                    "excerpt_chars": 300,
                },
            ),
            _call(
                "c2",
                "memory_read",
                {"result_id": "result-1", "max_chars": 2000},
            ),
            _call(
                "c3",
                "submit_context",
                {"result_ids": ["result-1"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Where is Alpha?"))

    assert result.termination == "submitted"
    assert result.submitted_ids == ("result-1",)
    assert "Evidence: session:s1#event-2" in result.context
    assert "exact evidence for s1#2" in result.context
    assert [call["name"] for call in result.trace if call["event"] == "tool"] == [
        "memory_search",
        "memory_read",
        "submit_context",
    ]
    assert retrieval.searches[0].limit == 6
    assert retrieval.searches[0].excerpt_chars == 300
    assert retrieval.searches[0].match_mode == "all"
    assert len(provider.requests) == 3
    assert provider.requests[0].tools
    assert "Do not answer" in provider.requests[0].system
    assert "short\nexact-label" in provider.requests[0].system
    route_trace = next(
        item for item in result.trace if item["event"] == "retrieval_routes"
    )
    assert route_trace["hits"][0]["routes"][0]["route"] == "evidence_element_fts"
    assert route_trace["route_combinations"]["lexical_only"] == 1


def test_query_agent_reads_element_hits_as_elements() -> None:
    hit = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Required field: Short description",
        element_id="element-short-description",
    )
    retrieval = FakeRetrieval({"field": (hit,)})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "field", "domain": "evidence"},
            ),
            _call(
                "c2",
                "memory_read",
                {"result_id": "result-1", "max_chars": 2000},
            ),
            _call(
                "c3",
                "submit_context",
                {"result_ids": ["result-1"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Which field is required?"))

    read_trace = next(
        call
        for call in result.trace
        if call["event"] == "tool" and call["name"] == "memory_read"
    )
    assert read_trace["is_error"] is False
    assert retrieval.element_reads == [("element-short-description", 2000)]
    assert retrieval.evidence_reads == []
    assert "Required field: Short description" in result.context


def test_query_agent_turns_stale_evidence_into_tool_error() -> None:
    hit = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Stale excerpt",
    )
    retrieval = FakeRetrieval(
        {"stale": (hit,)},
        evidence_read_error="evidence hash does not match the stored event",
    )
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "stale", "domain": "evidence"},
            ),
            _call(
                "c2",
                "memory_read",
                {"result_id": "result-1", "max_chars": 2000},
            ),
            _call("c3", "submit_context", {"result_ids": []}),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Read stale evidence."))

    read_trace = next(
        call
        for call in result.trace
        if call["event"] == "tool" and call["name"] == "memory_read"
    )
    assert read_trace["is_error"] is True
    assert "evidence hash does not match" in read_trace["result"]["raw"]
    assert result.termination == "submitted"


def test_query_agent_submits_empty_context_when_nothing_is_found() -> None:
    retrieval = FakeRetrieval({})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {
                    "query": "missing",
                    "domain": "evidence",
                },
            ),
            _call("c2", "submit_context", {"result_ids": []}),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Find the missing value."))

    assert result.termination == "submitted"
    assert result.submitted_ids == ()
    assert result.context == ""
    assert retrieval.searches[0].domain is SearchDomain.EVIDENCE
    assert retrieval.searches[0].limit == 6
    assert retrieval.searches[0].excerpt_chars == 300


def test_query_agent_traces_semantic_route_failures() -> None:
    diagnostic = RouteDiagnostic(
        route="semantic_evidence",
        status="unavailable",
        message="provider timeout",
    )
    retrieval = FakeRetrieval({}, diagnostics=(diagnostic,))
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "missing", "domain": "evidence"},
            ),
            _call("c2", "submit_context", {"result_ids": []}),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Find the missing value."))

    route_event = next(
        item for item in result.trace if item["event"] == "retrieval_routes"
    )
    assert route_event["diagnostics"] == [
        {
            "route": "semantic_evidence",
            "status": "unavailable",
            "message": "provider timeout",
            "candidate_count": 0,
            "latency_ms": None,
                "query_embedding_ms": None,
                "backfill_missing": 0,
                "backfill_attempted": 0,
                "backfill_succeeded": 0,
                "backfill_deferred": 0,
            "top_gap": None,
            "pending_count": 0,
        }
    ]


def test_query_agent_rejects_oversized_search_parameters() -> None:
    agent = LmeQueryAgent(
        ScriptedProvider([]),
        FakeRetrieval({}),
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    with pytest.raises(ValueError, match="limit exceeds"):
        agent._search({"query": "x", "domain": "evidence", "limit": 999})
    with pytest.raises(ValueError, match="excerpt_chars exceeds"):
        agent._search(
            {
                "query": "x",
                "domain": "evidence",
                "excerpt_chars": 5000,
            }
        )


def test_query_agent_uses_multiple_searches_for_comparison() -> None:
    alpha = _evidence_hit(session_id="alpha", event_index=0, excerpt="Alpha")
    beta = _evidence_hit(session_id="beta", event_index=0, excerpt="Beta")
    retrieval = FakeRetrieval({"Alpha": (alpha,), "Beta": (beta,)})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {
                    "query": "Alpha",
                    "domain": "evidence",
                    "limit": 6,
                    "excerpt_chars": 300,
                },
            ),
            _call(
                "c2",
                "memory_search",
                {
                    "query": "Beta",
                    "domain": "evidence",
                    "limit": 6,
                    "excerpt_chars": 300,
                    "match_mode": "any",
                },
            ),
            _call(
                "c3",
                "submit_context",
                {"result_ids": ["result-1", "result-2"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Compare Alpha and Beta."))

    assert [call.query for call in retrieval.searches] == ["Alpha", "Beta"]
    assert retrieval.searches[1].match_mode == "any"
    assert result.submitted_ids == ("result-1", "result-2")
    assert result.context.index("session:alpha#event-0") < result.context.index(
        "session:beta#event-0"
    )


def test_query_agent_rejects_unreturned_result_ids() -> None:
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "submit_context",
                {"result_ids": ["invented-result"]},
            ),
            _call("c2", "submit_context", {"result_ids": []}),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        FakeRetrieval({}),
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Question"))

    first_tool = next(call for call in result.trace if call["event"] == "tool")
    assert first_tool["is_error"] is True
    assert result.context == ""




def test_query_agent_keeps_distinct_elements_from_one_parent_state() -> None:
    first = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Required field: Short description",
        element_id="element-short-description",
    )
    second = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Optional field: Configuration item",
        element_id="element-configuration-item",
    )
    retrieval = FakeRetrieval({"fields": (first, second)})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "fields", "domain": "evidence"},
            ),
            _call(
                "c2",
                "submit_context",
                {"result_ids": ["result-1", "result-2"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Which fields exist?"))

    assert result.submitted_ids == ("result-1", "result-2")
    assert "Short description" in result.context
    assert "Configuration item" in result.context


def test_query_agent_deduplicates_repeated_atomic_bodies() -> None:
    first = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Repeated body",
        element_id="element-duplicate-a",
    )
    second = _evidence_hit(
        session_id="s1",
        event_index=2,
        excerpt="Repeated body",
        element_id="element-duplicate-b",
    )
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "repeated", "domain": "evidence"},
            ),
            _call(
                "c2",
                "submit_context",
                {"result_ids": ["result-1", "result-2"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        FakeRetrieval({"repeated": (first, second)}),
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Show repeated evidence."))

    assert result.context.count("Repeated body") == 1
    assembly = next(
        item for item in result.trace if item["event"] == "assembly"
    )
    assert assembly["submitted_result_count"] == 2
    assert assembly["rendered_result_count"] == 1
    assert assembly["duplicate_body_result_count"] == 1
    assert assembly["incomplete_result_count"] == 0
    assert assembly["assembly_loss"] is False


def test_query_agent_returns_compact_response_for_duplicate_query() -> None:
    hit = _evidence_hit(
        session_id="s1",
        event_index=1,
        excerpt="Exact control",
    )
    retrieval = FakeRetrieval({"control": (hit,)})
    provider = ScriptedProvider(
        [
            _call(
                "c1",
                "memory_search",
                {"query": "control", "domain": "evidence"},
            ),
            _call(
                "c2",
                "memory_search",
                {"query": "  CONTROL  ", "domain": "evidence"},
            ),
            _call(
                "c3",
                "submit_context",
                {"result_ids": ["result-1"]},
            ),
        ]
    )
    agent = LmeQueryAgent(
        provider,
        retrieval,
        context_window=32_000,
        max_context_chars=8_000,
        max_output_tokens=1_024,
        default_search_limit=6,
        default_search_excerpt_chars=300,
    )

    result = asyncio.run(agent.run("Find the control"))

    second_search = [
        call
        for call in result.trace
        if call["event"] == "tool" and call["name"] == "memory_search"
    ][1]
    assert second_search["result"]["duplicate_query"] is True
    assert second_search["result"]["new_result_ids"] == []

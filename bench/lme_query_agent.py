"""Tool-driven evidence retrieval for the LongMemEval memory adapter.

The official benchmark calls ``Memory.query`` once. This adapter-local agent
emulates a bounded host-agent loop inside that boundary: search, inspect,
read, and submit source references. It never answers the benchmark question.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mneme import (
    InvalidRecordError,
    RecordNotFound,
    RetrievalService,
    SearchDomain,
    SearchHit,
    SearchRequest,
)
from mneme.ai import Provider, Request, ToolSpec, UserMessage
from mneme.ai.types import (
    AssistantMessage,
    StreamDone,
    StreamError,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    Usage,
)


class QueryAgentError(RuntimeError):
    """A provider or tool-loop failure that must be visible in diagnostics."""


@dataclass(frozen=True, slots=True)
class QueryAgentResult:
    context: str
    submitted_ids: tuple[str, ...]
    termination: str
    trace: tuple[dict[str, Any], ...]
    usage: Usage


@dataclass(frozen=True, slots=True)
class _ResultHandle:
    result_id: str
    hit: SearchHit


@dataclass(frozen=True, slots=True)
class _ReadSnapshot:
    source: str
    content: str
    offset: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class _AssemblyStats:
    submitted_result_count: int
    rendered_result_count: int
    rendered_source_count: int
    duplicate_body_result_count: int
    missing_handle_count: int
    missing_anchor_count: int
    context_budget_skipped_count: int
    truncated_result_count: int
    context_chars: int

    @property
    def incomplete_result_count(self) -> int:
        return (
            self.missing_handle_count
            + self.missing_anchor_count
            + self.context_budget_skipped_count
            + self.truncated_result_count
        )

    @property
    def assembly_loss(self) -> bool:
        if self.missing_handle_count or self.missing_anchor_count:
            return True
        return (
            self.submitted_result_count > 0
            and self.rendered_result_count == 0
            and self.duplicate_body_result_count == 0
        )

    def trace_payload(self) -> dict[str, int | bool]:
        return {
            "submitted_result_count": self.submitted_result_count,
            "rendered_result_count": self.rendered_result_count,
            "rendered_source_count": self.rendered_source_count,
            "duplicate_body_result_count": self.duplicate_body_result_count,
            "missing_handle_count": self.missing_handle_count,
            "missing_anchor_count": self.missing_anchor_count,
            "context_budget_skipped_count": self.context_budget_skipped_count,
            "truncated_result_count": self.truncated_result_count,
            "incomplete_result_count": self.incomplete_result_count,
            "assembly_loss": self.assembly_loss,
            "context_chars": self.context_chars,
        }


_SYSTEM = """You are a memory evidence retrieval controller.

Your only job is to find exact source evidence for the question and submit its
result IDs. Do not answer the question. Do not infer a missing value. Do not
write evidence from memory or from your own reasoning.

Use memory_search to discover candidate notes and evidence. Search again when a
query is too broad or when the question needs another page, entity, or
comparison item. Use memory_read when the short excerpt is not enough or exact
ordering, counts, labels, values, absence, or contradiction matters.

Submit as soon as one or more exact source IDs are relevant. Reading every hit
or exhaustively verifying every synonym is not required. Search results are
compact discovery pages; use another query only when the current page does not
cover a missing entity, page, or relation.

Submit every exact source that is relevant to the question, even when it is
partial, ambiguous, or contradicts another source. The downstream reader, not
you, decides whether the evidence is sufficient to answer. Preserve the most
useful sources first.

A source is relevant only when its page, entity, control, field, or record
matches what the question asks for. A similar page or neighboring record is not
a substitute. For comparisons, submit exact sources covering every compared
side that you found. Use memory_read when metadata and the excerpt are not
enough to distinguish those sides.

Call submit_context with an empty list only when the searches found no relevant
source at all. Do not discard a hit merely because it does not by itself answer
the whole question. Never call submit_context with an ID that was not returned
by memory_search.

If a result is marked already_known or new_result_ids is empty, do not repeat
synonyms. Submit the relevant IDs you already have or change the page, entity,
field, or relation being searched.

Use remaining_context_bytes to avoid exhausting the context. Submit relevant IDs
you already found before the remaining budget reaches zero.

memory_search defaults to match_mode=all, where every query term must match.
When an over-specific query returns no results, first retry as a short
exact-label or exact-phrase query in strict mode. Use match_mode=any only after
the short strict query fails, because relaxing a long natural-language query
often retrieves pages that merely contain a few generic words. When the
question names a page, entity, field, action, label, or option, search that
short label in strict mode before combining generic descriptive words. Do not
use any for a long list of generic terms.

limit and excerpt_chars are optional. Omit them to use compact retrieval policy
defaults, or override either one when the current page is insufficient. Keep
overrides small enough for the remaining context. If a tool result says it
exceeded the remaining budget, retry with fewer results or a shorter excerpt.
"""


SEARCH_SPEC = ToolSpec(
    name="memory_search",
    description=(
        "Search durable memory notes or immutable evidence. Returns a compact "
        "discovery page with opaque result_id values. Submit relevant IDs "
        "promptly; use next_cursor only when that page misses a required "
        "entity or relation."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "domain": {
                "type": "string",
                "enum": ["memory", "evidence"],
                "description": "Memory notes or immutable source evidence.",
            },
            "match_mode": {
                "type": "string",
                "enum": ["all", "any"],
                "description": (
                    "Use all for strict matching, or any to relax an "
                    "over-specific query. This affects lexical FTS only; "
                    "it does not change semantic vector recall."
                ),
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "Optional number of discovery results. Omit to use the "
                    "retrieval policy default."
                ),
            },
            "excerpt_chars": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "Optional excerpt size. Omit to use the retrieval policy "
                    "default."
                ),
            },
            "cursor": {
                "type": "integer",
                "minimum": 0,
            },
            "path_prefix": {
                "type": "string",
                "description": "Optional workspace-relative path prefix.",
            },
            "after": {
                "type": "string",
                "description": "Optional timezone-aware ISO-8601 lower bound.",
            },
            "before": {
                "type": "string",
                "description": "Optional timezone-aware ISO-8601 upper bound.",
            },
            "session_ids": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 16,
            },
        },
        "required": ["query", "domain"],
        "additionalProperties": False,
    },
)

READ_SPEC = ToolSpec(
    name="memory_read",
    description=(
        "Read a bounded exact source region for a result_id returned by "
        "memory_search."
    ),
    parameters={
        "type": "object",
        "properties": {
            "result_id": {"type": "string"},
            "offset": {
                "type": "integer",
                "minimum": 0,
            },
            "max_chars": {
                "type": "integer",
                "minimum": 1,
            },
        },
        "required": ["result_id", "max_chars"],
        "additionalProperties": False,
    },
)

SUBMIT_SPEC = ToolSpec(
    name="submit_context",
    description=(
        "Submit ordered result_id values as the complete evidence context. "
        "Pass an empty list when no evidence supports the question."
    ),
    parameters={
        "type": "object",
        "properties": {
            "result_ids": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["result_ids"],
        "additionalProperties": False,
    },
)

TOOL_SPECS = (SEARCH_SPEC, READ_SPEC, SUBMIT_SPEC)


class LmeQueryAgent:
    """Bounded query-time tool loop over Mneme retrieval."""

    def __init__(
        self,
        provider: Provider,
        retrieval: RetrievalService,
        *,
        context_window: int,
        max_context_chars: int,
        max_output_tokens: int,
        default_search_limit: int,
        default_search_excerpt_chars: int,
    ) -> None:
        if context_window < 1:
            raise InvalidRecordError("context_window must be positive")
        if max_context_chars < 1:
            raise InvalidRecordError("max_context_chars must be positive")
        if max_output_tokens < 1:
            raise InvalidRecordError("max_output_tokens must be positive")
        if default_search_limit < 1:
            raise InvalidRecordError("default_search_limit must be positive")
        if default_search_excerpt_chars < 1:
            raise InvalidRecordError(
                "default_search_excerpt_chars must be positive"
            )
        self.provider = provider
        self.retrieval = retrieval
        self.context_window = context_window
        self.max_context_chars = max_context_chars
        self.max_output_tokens = min(
            max_output_tokens,
            getattr(provider.spec, "max_output_tokens", max_output_tokens),
        )
        self.default_search_limit = default_search_limit
        self.default_search_excerpt_chars = default_search_excerpt_chars
        self._handles: dict[str, _ResultHandle] = {}
        self._handle_ids: dict[tuple[object, ...], str] = {}
        self._search_cache: dict[tuple[object, ...], dict[str, Any]] = {}
        self._reads: dict[str, list[_ReadSnapshot]] = {}
        self._next_handle = 1
        self._submitted: tuple[str, ...] | None = None
        self._trace: list[dict[str, Any]] = []
        self._usage = Usage()
        self._tool_remaining_bytes = context_window

    async def run(self, question: str) -> QueryAgentResult:
        if not isinstance(question, str) or not question.strip():
            raise InvalidRecordError("question must be a non-empty string")
        self._reset()
        messages = [
            UserMessage(
                "Retrieve evidence for this question. Do not answer it:\n"
                + question.strip()
            )
        ]
        termination = "context_budget"
        round_index = 0

        while True:
            round_index += 1
            remaining_bytes = self._remaining_history_bytes(messages)
            if remaining_bytes <= 0:
                termination = "context_budget"
                break
            try:
                started = time.perf_counter()
                message, turn_usage = await self._complete(messages)
            except QueryAgentError:
                raise
            calls = [
                block
                for block in message.content
                if isinstance(block, ToolCallBlock)
            ]
            text = "".join(
                block.text
                for block in message.content
                if isinstance(block, TextBlock)
            )
            self._trace.append(
                {
                    "event": "provider_turn",
                    "round": round_index,
                    "stop_reason": message.stop_reason,
                    "text": text,
                    "tools": [call.name for call in calls],
                    "elapsed_seconds": round(time.perf_counter() - started, 4),
                    "usage": {
                        "input_tokens": turn_usage.input_tokens,
                        "output_tokens": turn_usage.output_tokens,
                        "cache_read_tokens": turn_usage.cache_read_tokens,
                        "cache_write_tokens": turn_usage.cache_write_tokens,
                    },
                }
            )
            if not calls:
                messages.append(message)
                messages.append(
                    UserMessage(
                        "Use the tools. Do not answer. Call submit_context "
                        "with every relevant evidence result ID, including "
                        "partial evidence. Use an empty list only when no "
                        "returned result is relevant.",
                        origin="harness",
                    )
                )
                termination = "no_tool_call"
                continue

            messages.append(message)
            for call in calls:
                tool_started = time.perf_counter()
                self._tool_remaining_bytes = remaining_bytes
                content, is_error = self._execute_tool(call)
                result_bytes = len(content.encode("utf-8"))
                if result_bytes > remaining_bytes:
                    content = json.dumps(
                        {
                            "error": (
                                "tool result exceeded the remaining context "
                                f"budget ({result_bytes} > {remaining_bytes}); "
                                "retry with a smaller limit or excerpt_chars"
                            )
                        },
                        ensure_ascii=False,
                    )
                    is_error = True
                    result_bytes = len(content.encode("utf-8"))
                content = _with_remaining_budget(
                    content,
                    is_error=is_error,
                    remaining_bytes=max(0, remaining_bytes - result_bytes),
                )
                result_bytes = len(content.encode("utf-8"))
                remaining_bytes = max(0, remaining_bytes - result_bytes)
                self._trace.append(
                    {
                        "event": "tool",
                        "round": round_index,
                        "name": call.name,
                        "arguments": call.arguments,
                        "is_error": is_error,
                        "result": _trace_result(content),
                        "elapsed_seconds": round(
                            time.perf_counter() - tool_started,
                            4,
                        ),
                    }
                )
                messages.append(
                    ToolResultMessage(
                        tool_call_id=call.id,
                        content=content,
                        is_error=is_error,
                    )
                )
            if self._submitted is not None:
                termination = "submitted"
                break

        self._trace.append(
            {
                "event": "submission",
                "result_ids": list(self._submitted or ()),
                "termination": termination,
            }
        )
        context, assembly = self._rehydrate(self._submitted or ())
        self._trace.append(
            {
                "event": "assembly",
                **assembly.trace_payload(),
            }
        )
        return QueryAgentResult(
            context=context,
            submitted_ids=self._submitted or (),
            termination=termination,
            trace=tuple(self._trace),
            usage=self._usage,
        )

    def _remaining_history_bytes(self, messages: list[Any]) -> int:
        return self.context_window - self.max_output_tokens - _history_bytes(messages)

    def _max_search_limit(self) -> int:
        return min(64, max(1, self.context_window // 4096))

    async def _complete(
        self,
        messages: list[Any],
    ) -> tuple[AssistantMessage, Usage]:
        budget = self.max_output_tokens
        turn_usage = Usage()
        for attempt in range(2):
            done: StreamDone | None = None
            async for event in self.provider.stream(
                Request(
                    system=_SYSTEM,
                    messages=list(messages),
                    tools=list(TOOL_SPECS),
                    max_output_tokens=budget,
                    temperature=0,
                )
            ):
                if isinstance(event, StreamError):
                    raise QueryAgentError(
                        f"query agent provider failed: {event.error_message}"
                    )
                if isinstance(event, StreamDone):
                    done = event
            if done is None:
                raise QueryAgentError("query agent provider returned no completion")
            turn_usage = turn_usage + done.usage
            self._usage = self._usage + done.usage
            if done.stop_reason != "length":
                if done.stop_reason == "filtered":
                    raise QueryAgentError("query agent provider filtered the turn")
                return done.message, turn_usage
            next_budget = min(
                getattr(self.provider.spec, "max_output_tokens", budget * 2),
                max(budget + 512, budget * 2),
            )
            if attempt == 0 and next_budget > budget:
                budget = next_budget
                continue
            self._trace.append(
                {
                    "event": "error",
                    "error": "query agent output was truncated",
                    "round": len(self._trace) + 1,
                }
            )
            return AssistantMessage(stop_reason="length"), turn_usage
        raise QueryAgentError("query agent output remained truncated")

    def _execute_tool(self, call: ToolCallBlock) -> tuple[str, bool]:
        try:
            if call.name == "memory_search":
                payload = self._search(call.arguments)
            elif call.name == "memory_read":
                payload = self._read(call.arguments)
            elif call.name == "submit_context":
                payload = self._submit(call.arguments)
            else:
                raise ValueError(f"unknown tool {call.name!r}")
            return (
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                False,
            )
        except (
            InvalidRecordError,
            RecordNotFound,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            return str(exc), True

    def _search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = _text(arguments, "query")
        domain = _domain(arguments.get("domain"))
        match_mode = _match_mode(arguments.get("match_mode"))
        limit = _optional_positive_int(
            arguments.get("limit"),
            default=self.default_search_limit,
            name="limit",
        )
        if limit > self._max_search_limit():
            raise ValueError(
                "limit exceeds the search policy maximum of "
                f"{self._max_search_limit()}"
            )
        excerpt_chars = _optional_positive_int(
            arguments.get("excerpt_chars"),
            default=self.default_search_excerpt_chars,
            name="excerpt_chars",
        )
        if excerpt_chars > 4000:
            raise ValueError(
                "excerpt_chars exceeds the search policy maximum of 4000"
            )
        cursor = _non_negative_int(arguments.get("cursor"), default=0)
        path_prefix = _optional_text(arguments.get("path_prefix"), "path_prefix")
        after = _optional_time(arguments.get("after"), "after")
        before = _optional_time(arguments.get("before"), "before")
        session_ids = _optional_string_list(
            arguments.get("session_ids"),
            "session_ids",
        )
        if cursor > 1000:
            raise ValueError("cursor exceeds the search policy maximum of 1000")
        estimated_chars = limit * (excerpt_chars + 1024) + 512
        available_chars = self._tool_remaining_bytes - 1024
        if available_chars <= 0 or estimated_chars > available_chars:
            raise ValueError(
                "requested discovery page exceeds the remaining context budget"
            )
        cache_key = (
            query.casefold().strip(),
            domain.value,
            cursor,
            match_mode,
            limit,
            excerpt_chars,
            path_prefix,
            after.isoformat() if after else None,
            before.isoformat() if before else None,
            session_ids,
        )
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            return {
                "query": query,
                "domain": domain.value,
                "duplicate_query": True,
                "effective_limit": limit,
                "effective_excerpt_chars": excerpt_chars,
                "match_mode": match_mode,
                "new_result_ids": [],
                "total_unique_results": len(self._handles),
                "results": [
                    {
                        "result_id": result_id,
                        "source": source,
                        "already_known": True,
                    }
                    for result_id, source in zip(
                        cached["result_ids"],
                        cached["sources"],
                    )
                ],
                "next_cursor": cached["next_cursor"],
            }
        request = SearchRequest(
            query=query,
            domain=domain,
            limit=limit,
            excerpt_chars=excerpt_chars,
            cursor=cursor,
            match_mode=match_mode,
            path_prefix=path_prefix,
            after=after,
            before=before,
            session_ids=session_ids,
        )
        results = self.retrieval.search(request)
        route_hit_counts: dict[str, int] = {}
        route_combinations = {
            "lexical_only": 0,
            "semantic_only": 0,
            "dual_route": 0,
            "unattributed": 0,
        }
        lexical_routes = {
            "memory_fts",
            "evidence_event_fts",
            "evidence_element_fts",
        }
        semantic_routes = {
            "semantic_memory",
            "semantic_evidence",
            "semantic_element",
        }
        for hit in results.hits:
            routes = {contribution.route for contribution in hit.routes}
            for contribution in hit.routes:
                route_hit_counts[contribution.route] = (
                    route_hit_counts.get(contribution.route, 0) + 1
                )
            if routes & lexical_routes and routes & semantic_routes:
                route_combinations["dual_route"] += 1
            elif routes & lexical_routes:
                route_combinations["lexical_only"] += 1
            elif routes & semantic_routes:
                route_combinations["semantic_only"] += 1
            else:
                route_combinations["unattributed"] += 1
        self._trace.append(
            {
                "event": "retrieval_routes",
                "query": query,
                "domain": domain.value,
                "match_mode": match_mode,
                "cursor": cursor,
                "path_prefix": path_prefix,
                "after": after.isoformat() if after else None,
                "before": before.isoformat() if before else None,
                "session_ids": list(session_ids),
                "diagnostics": [
                    {
                        "route": diagnostic.route,
                        "status": diagnostic.status,
                        "message": diagnostic.message,
                        "candidate_count": diagnostic.candidate_count,
                        "latency_ms": diagnostic.latency_ms,
                        "query_embedding_ms": diagnostic.query_embedding_ms,
                        "backfill_missing": diagnostic.backfill_missing,
                        "backfill_attempted": diagnostic.backfill_attempted,
                        "backfill_succeeded": diagnostic.backfill_succeeded,
                        "backfill_deferred": diagnostic.backfill_deferred,
                        "top_gap": diagnostic.top_gap,
                        "pending_count": diagnostic.pending_count,
                    }
                    for diagnostic in results.route_diagnostics
                ],
                "route_hit_counts": dict(sorted(route_hit_counts.items())),
                "route_combinations": route_combinations,
                "hits": [
                    {
                        "source": _source_identity(hit),
                        "document_type": hit.document_type,
                        "content_start": hit.content_start,
                        "content_end": hit.content_end,
                        "routes": [
                            {
                                "route": contribution.route,
                                "rank": contribution.rank,
                                "score": contribution.score,
                            }
                            for contribution in hit.routes
                        ],
                    }
                    for hit in results.hits
                ],
            }
        )
        rendered = []
        result_ids: list[str] = []
        sources: list[str] = []
        new_result_ids: list[str] = []
        for hit in results.hits:
            result_id, is_new = self._handle_for(hit)
            source = _source_label(hit)
            result_ids.append(result_id)
            sources.append(source)
            if is_new:
                new_result_ids.append(result_id)
            rendered.append(
                _render_hit(
                    result_id,
                    hit,
                    already_known=not is_new,
                )
            )
        self._search_cache[cache_key] = {
            "result_ids": tuple(result_ids),
            "sources": tuple(sources),
            "next_cursor": results.next_cursor,
        }
        return {
            "query": query,
            "domain": domain.value,
            "duplicate_query": False,
            "effective_limit": limit,
            "effective_excerpt_chars": excerpt_chars,
            "match_mode": match_mode,
            "new_result_ids": new_result_ids,
            "total_unique_results": len(self._handles),
            "results": rendered,
            "next_cursor": results.next_cursor,
        }

    def _read(self, arguments: dict[str, Any]) -> dict[str, Any]:
        result_id = _text(arguments, "result_id")
        handle = self._handles.get(result_id)
        if handle is None:
            raise ValueError(f"unknown result_id {result_id!r}")
        offset = _bounded_int(arguments.get("offset"), default=0, low=0, high=None)
        max_chars = _positive_int(
            arguments.get("max_chars"),
            name="max_chars",
        )
        limit = offset + max_chars
        hit = handle.hit
        if hit.domain is SearchDomain.MEMORY:
            if (
                hit.note_id is None
                or hit.line_start is None
                or hit.line_end is None
            ):
                raise ValueError("memory result is missing its line anchor")
            read = self.retrieval.read_memory(
                hit.note_id,
                line_start=hit.line_start,
                line_end=hit.line_end,
                max_chars=limit,
            )
            source = f"{hit.path}:{hit.line_start}-{hit.line_end}"
        else:
            if hit.session_id is None or hit.event_index is None:
                raise ValueError("evidence result is missing its event anchor")
            if hit.document_type == "element" and hit.element_id is not None:
                read = self.retrieval.read_evidence_element(
                    hit.element_id,
                    max_chars=limit,
                )
                source = f"element:{hit.element_id}"
            else:
                read = self.retrieval.read_evidence(
                    hit.session_id,
                    hit.event_index,
                    hit.content_hash,
                    max_chars=limit,
                    content_start=hit.content_start,
                    content_end=hit.content_end,
                )
                source = f"session:{hit.session_id}#event-{hit.event_index}"
        content = read.content[offset:]
        truncated = read.truncated or len(read.content) > offset + max_chars
        snapshots = self._reads.setdefault(result_id, [])
        snapshot = _ReadSnapshot(
            source=source,
            content=content,
            offset=offset,
            truncated=truncated,
        )
        if snapshot not in snapshots:
            snapshots.append(snapshot)
        return {
            "result_id": result_id,
            "domain": read.domain.value,
            "source": source,
            "offset": offset,
            "content": content,
            "truncated": truncated,
        }

    def _submit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raw_ids = arguments.get("result_ids")
        if not isinstance(raw_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in raw_ids
        ):
            raise ValueError("result_ids must be a string list")
        unknown = [item for item in raw_ids if item not in self._handles]
        if unknown:
            raise ValueError(
                "unknown result_id values: " + ", ".join(repr(item) for item in unknown)
            )
        self._submitted = tuple(dict.fromkeys(item.strip() for item in raw_ids))
        return {
            "submitted": list(self._submitted),
            "count": len(self._submitted),
        }

    def _handle_for(self, hit: SearchHit) -> tuple[str, bool]:
        if hit.domain is SearchDomain.MEMORY:
            key: tuple[object, ...] = (
                "memory",
                hit.note_id,
                hit.line_start,
                hit.line_end,
            )
        else:
            key = (
                ("element", hit.element_id or hit.source_id)
                if hit.document_type == "element"
                else ("evidence", hit.session_id, hit.event_index)
            )
        existing = self._handle_ids.get(key)
        if existing is not None:
            current = self._handles[existing]
            if hit.document_type == "element" and current.hit.document_type != "element":
                self._handles[existing] = _ResultHandle(existing, hit)
            return existing, False
        result_id = f"result-{self._next_handle}"
        self._next_handle += 1
        self._handle_ids[key] = result_id
        self._handles[result_id] = _ResultHandle(result_id, hit)
        return result_id, True

    def _rehydrate(
        self,
        result_ids: tuple[str, ...],
    ) -> tuple[str, _AssemblyStats]:
        blocks: list[str] = []
        seen_bodies: set[str] = set()
        rendered_sources: set[str] = set()
        used = 0
        rendered_result_count = 0
        duplicate_body_result_count = 0
        missing_handle_count = 0
        missing_anchor_count = 0
        context_budget_skipped_count = 0
        truncated_result_count = 0
        submitted_result_count = len(result_ids)
        for index, result_id in enumerate(result_ids):
            handle = self._handles.get(result_id)
            if handle is None:
                missing_handle_count += 1
                continue
            hit = handle.hit
            remaining = self.max_context_chars - used
            if remaining <= 0:
                context_budget_skipped_count += submitted_result_count - index
                break
            if hit.domain is SearchDomain.MEMORY:
                if (
                    hit.note_id is None
                    or hit.line_start is None
                    or hit.line_end is None
                ):
                    missing_anchor_count += 1
                    continue
                read = self.retrieval.read_memory(
                    hit.note_id,
                    line_start=hit.line_start,
                    line_end=hit.line_end,
                    max_chars=remaining,
                )
                header = (
                    f"Memory: {hit.path}:{read.line_start}-{read.line_end}"
                )
                body = read.content
                truncated = read.truncated
            else:
                snapshots = self._reads.get(result_id, [])
                if snapshots:
                    body = "\n".join(
                        snapshot.content
                        for snapshot in sorted(snapshots, key=lambda item: item.offset)
                    )
                    truncated = any(snapshot.truncated for snapshot in snapshots)
                else:
                    if hit.element_id is not None:
                        read = self.retrieval.read_evidence_element(
                            hit.element_id,
                            max_chars=remaining,
                        )
                        body = read.content
                        truncated = read.truncated
                    else:
                        if (
                            hit.session_id is not None
                            and hit.event_index is not None
                            and hit.content_start is not None
                        ):
                            read = self.retrieval.read_evidence(
                                hit.session_id,
                                hit.event_index,
                                hit.content_hash,
                                max_chars=remaining,
                                content_start=hit.content_start,
                                content_end=hit.content_end,
                            )
                            body = read.content
                            truncated = read.truncated
                        else:
                            body = hit.excerpt
                            truncated = False
                header = _evidence_header(hit)
            suffix = "\n[truncated]" if truncated else ""
            block = f"{header}\n{body}{suffix}"
            if body in seen_bodies:
                duplicate_body_result_count += 1
                continue
            seen_bodies.add(body)
            block = _fit_block(block, remaining)
            blocks.append(block)
            used += len(block)
            rendered_result_count += 1
            rendered_sources.add(_source_identity(hit))
            if truncated:
                truncated_result_count += 1
        context = "\n\n".join(blocks).strip()
        return context, _AssemblyStats(
            submitted_result_count=submitted_result_count,
            rendered_result_count=rendered_result_count,
            rendered_source_count=len(rendered_sources),
            duplicate_body_result_count=duplicate_body_result_count,
            missing_handle_count=missing_handle_count,
            missing_anchor_count=missing_anchor_count,
            context_budget_skipped_count=context_budget_skipped_count,
            truncated_result_count=truncated_result_count,
            context_chars=len(context),
        )

    def _reset(self) -> None:
        self._handles = {}
        self._handle_ids = {}
        self._search_cache = {}
        self._reads = {}
        self._next_handle = 1
        self._submitted = None
        self._trace = []
        self._usage = Usage()
        self._tool_remaining_bytes = self.context_window


def _with_remaining_budget(
    content: str,
    *,
    is_error: bool,
    remaining_bytes: int,
) -> str:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict):
        payload = (
            {"error": content}
            if is_error
            else {"result": content}
        )
    payload["remaining_context_bytes"] = remaining_bytes
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _history_bytes(messages: list[Any]) -> int:
    total = 0
    for message in messages:
        if isinstance(message, UserMessage):
            total += len(message.content.encode("utf-8"))
        elif isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    total += len(block.text.encode("utf-8"))
                elif isinstance(block, ToolCallBlock):
                    total += len(block.name.encode("utf-8"))
                    total += len(
                        json.dumps(
                            block.arguments,
                            ensure_ascii=False,
                        ).encode("utf-8")
                    )
        elif isinstance(message, ToolResultMessage):
            total += len(message.content.encode("utf-8"))
    return total


def _source_label(hit: SearchHit) -> str:
    if hit.domain is SearchDomain.MEMORY:
        return f"{hit.path}:{hit.line_start}-{hit.line_end}"
    return f"session:{hit.session_id}#event-{hit.event_index}"


def _source_identity(hit: SearchHit) -> str:
    if hit.domain is SearchDomain.MEMORY:
        return f"{hit.note_id}:{hit.line_start}-{hit.line_end}"
    if hit.document_type == "element" and hit.element_id:
        return hit.element_id
    return f"session:{hit.session_id}#event-{hit.event_index}"


def _evidence_header(hit: SearchHit) -> str:
    fields = [f"Evidence: {_source_label(hit)}"]
    for label, value in (
        ("page", hit.page_title),
        ("state", hit.state_index),
        ("region", hit.region),
        ("role", hit.role),
        ("name", hit.name),
        ("value", hit.value),
    ):
        if value is not None and value != "":
            fields.append(f"{label}={value}")
    return " | ".join(fields)


def _render_hit(
    result_id: str,
    hit: SearchHit,
    *,
    already_known: bool,
) -> dict[str, Any]:
    metadata = {
        "kind": hit.kind,
        "document_type": hit.document_type,
        "representation": hit.representation,
        "priority_hint": hit.priority_hint,
        "state": None if hit.state is None else hit.state.value,
        "updated_at": (
            None if hit.updated_at is None else hit.updated_at.isoformat()
        ),
        "valid_until": (
            None if hit.valid_until is None else hit.valid_until.isoformat()
        ),
        "last_verified_at": (
            None
            if hit.last_verified_at is None
            else hit.last_verified_at.isoformat()
        ),
        "page_title": hit.page_title,
        "region": hit.region,
        "role": hit.role,
        "name": hit.name,
        "value": hit.value,
        "element_order": hit.element_order,
        "state_index": hit.state_index,
        "required": hit.required,
        "readonly": hit.readonly,
        "disabled": hit.disabled,
    }
    return {
        "result_id": result_id,
        "domain": hit.domain.value,
        "source": _source_label(hit),
        "already_known": already_known,
        "excerpt": hit.excerpt,
        "metadata": {
            key: value
            for key, value in metadata.items()
            if value is not None and value != ""
        },
    }


def _trace_result(content: str) -> dict[str, Any]:
    try:
        payload = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return {"raw": content}
    if not isinstance(payload, dict):
        return {"raw": content}
    if isinstance(payload.get("results"), list):
        return {
            "result_ids": [
                item.get("result_id")
                for item in payload["results"]
                if isinstance(item, dict) and isinstance(item.get("result_id"), str)
            ],
            "new_result_ids": payload.get("new_result_ids"),
            "duplicate_query": payload.get("duplicate_query"),
            "match_mode": payload.get("match_mode"),
            "next_cursor": payload.get("next_cursor"),
            "effective_limit": payload.get("effective_limit"),
            "effective_excerpt_chars": payload.get("effective_excerpt_chars"),
            "remaining_context_bytes": payload.get("remaining_context_bytes"),
        }
    if isinstance(payload.get("submitted"), list):
        return {"submitted": payload["submitted"]}
    if "content" in payload:
        return {
            "result_id": payload.get("result_id"),
            "truncated": payload.get("truncated"),
            "content": str(payload.get("content") or ""),
        }
    return {"raw": content}


def _fit_block(block: str, limit: int) -> str:
    if len(block) <= limit:
        return block
    marker = "\n[... truncated ...]\n"
    if limit <= len(marker):
        return block[:limit]
    head = (limit - len(marker)) // 2
    tail = limit - len(marker) - head
    return block[:head] + marker + block[-tail:]


def _text(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _optional_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _optional_time(value: object, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be an ISO-8601 datetime")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO-8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return parsed


def _optional_string_list(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{name} must be a string list")
    return tuple(dict.fromkeys(item.strip() for item in value))


def _domain(value: object) -> SearchDomain:
    if not isinstance(value, str):
        raise ValueError("domain must be memory or evidence")
    try:
        return SearchDomain(value)
    except ValueError as exc:
        raise ValueError("domain must be memory or evidence") from exc


def _match_mode(value: object) -> str:
    if value is None:
        return "all"
    if value not in {"all", "any"}:
        raise ValueError("match_mode must be all or any")
    return str(value)


def _bounded_int(
    value: object,
    *,
    default: int,
    low: int,
    high: int | None,
) -> int:
    if value is None:
        number = default
    elif isinstance(value, bool):
        raise ValueError("integer tool argument cannot be boolean")
    else:
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("tool argument must be an integer") from exc
    if number < low:
        raise ValueError(f"integer tool argument must be at least {low}")
    if high is not None and number > high:
        raise ValueError(f"integer tool argument must be at most {high}")
    return number


def _positive_int(value: object, *, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if number < 1:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _optional_positive_int(
    value: object,
    *,
    default: int,
    name: str,
) -> int:
    return default if value is None else _positive_int(value, name=name)


def _non_negative_int(value: object, *, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("cursor must be a non-negative integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("cursor must be a non-negative integer") from exc
    if number < 0:
        raise ValueError("cursor must be a non-negative integer")
    return number


__all__ = ["LmeQueryAgent", "QueryAgentError", "QueryAgentResult", "TOOL_SPECS"]

"""Replay saved LongMemEval searches to measure Mneme route contributions."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from mneme import (
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalService,
    RetrievalPolicy,
    ScopeWorkspace,
    SearchDomain,
    SearchHit,
    SearchRequest,
    SemanticIndex,
)
from mneme.ai import OpenAICompatEmbeddingProvider


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--memory-state", type=Path, required=True)
    parser.add_argument(
        "--memory-config",
        type=Path,
        help="Optional Mneme config used to build semantic routes.",
    )
    parser.add_argument(
        "--routes",
        help="Comma-separated route allowlist for ablation.",
    )
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError(f"expected a JSON object in {path}")
            rows.append(payload)
    return rows


def build_service(
    memory_state: Path,
    *,
    memory_config: Path | None = None,
    routes: str | None = None,
) -> RetrievalService:
    workspace = ScopeWorkspace(memory_state / "workspace")
    store = MemoryStore(workspace, MemoryScope.THREAD, "longmemeval-v2")
    index = MemoryIndex(workspace)
    evidence_index = EvidenceIndex(workspace)
    policy = RetrievalPolicy()
    semantic_index = None
    if memory_config is not None:
        config = json.loads(memory_config.read_text(encoding="utf-8"))
        params = config.get("memory_params", {})
        if not isinstance(params, dict):
            raise ValueError("memory config params must be an object")
        raw_policy = params.get("retrieval_policy")
        if isinstance(raw_policy, dict):
            policy = RetrievalPolicy.from_mapping(raw_policy)
        raw_embedding = params.get("embedding")
        if isinstance(raw_embedding, dict):
            api_key_env = str(
                raw_embedding.get("api_key_env", "OPENAI_API_KEY")
            )
            provider = OpenAICompatEmbeddingProvider(
                model=str(raw_embedding["model"]),
                dimensions=int(raw_embedding["dimensions"]),
                base_url=str(raw_embedding["base_url"]),
                api_key=os.environ.get(api_key_env),
                batch_size=int(raw_embedding.get("batch_size", 10)),
                max_batch_chars=int(
                    raw_embedding.get("max_batch_chars", 24_000)
                ),
                timeout_seconds=float(raw_embedding.get("timeout_seconds", 20)),
            )
            semantic_index = SemanticIndex(
                workspace=workspace,
                store=store,
                memory_index=index,
                evidence_index=evidence_index,
                provider=provider,
                max_documents=policy.semantic_max_documents,
                max_chars_per_document=policy.semantic_max_chars_per_document,
                batch_size=policy.semantic_embed_batch_size,
                max_concurrency=policy.semantic_concurrency,
                max_vector_bytes=policy.semantic_max_vector_bytes,
            )
    if routes is not None:
        selected = tuple(
            item.strip() for item in routes.split(",") if item.strip()
        )
        policy = RetrievalPolicy(
            rrf_k=policy.rrf_k,
            candidate_multiplier=policy.candidate_multiplier,
            minimum_candidates=policy.minimum_candidates,
            route_budgets=policy.route_budgets,
            semantic_query_timeout_seconds=policy.semantic_query_timeout_seconds,
            semantic_backfill_seconds=policy.semantic_backfill_seconds,
            semantic_max_documents=policy.semantic_max_documents,
            semantic_max_chars_per_document=policy.semantic_max_chars_per_document,
            semantic_embed_batch_size=policy.semantic_embed_batch_size,
            semantic_concurrency=policy.semantic_concurrency,
            semantic_max_vector_bytes=policy.semantic_max_vector_bytes,
            enabled_routes=selected,
            neighbor_limit=policy.neighbor_limit,
            neighbor_distance=policy.neighbor_distance,
            group_by_session=policy.group_by_session,
        )
    return RetrievalService(
        store,
        index,
        evidence_index,
        semantic_index=semantic_index,
        policy=policy,
    )


def replay_search(
    service: RetrievalService,
    arguments: dict[str, Any],
    expected_ids: list[str],
) -> tuple[list[SearchHit], list[str]]:
    domain = SearchDomain(str(arguments["domain"]))
    request = SearchRequest(
        query=str(arguments["query"]),
        domain=domain,
        limit=int(arguments.get("limit") or 8),
        excerpt_chars=int(arguments.get("excerpt_chars") or 300),
        cursor=int(arguments.get("cursor") or 0),
        match_mode=str(arguments.get("match_mode") or "all"),  # type: ignore[arg-type]
    )
    results = service.search(request)
    hits = list(results.hits)
    warnings: list[str] = []
    if len(hits) != len(expected_ids):
        warnings.append(
            f"replayed {len(hits)} hits but trace recorded {len(expected_ids)}"
        )
    return hits, warnings


def main() -> None:
    args = parse_args()
    run_dir = args.run_dir.expanduser().resolve()
    memory_state = args.memory_state.expanduser().resolve()
    rows = load_jsonl(run_dir / "per_question.jsonl")
    service = build_service(
        memory_state,
        memory_config=(
            args.memory_config.expanduser().resolve()
            if args.memory_config is not None
            else None
        ),
        routes=args.routes,
    )

    route_search_counts: Counter[str] = Counter()
    route_submitted_counts: Counter[str] = Counter()
    route_best_ranks: dict[str, list[int]] = defaultdict(list)
    questions: list[dict[str, Any]] = []

    for row in rows:
        metadata = row.get("memory_post_query_metadata")
        trace = metadata.get("trace") if isinstance(metadata, dict) else None
        if not isinstance(trace, list):
            trace = []
        result_hits: dict[str, SearchHit] = {}
        search_rows: list[dict[str, Any]] = []
        replay_warnings: list[str] = []
        unique_sources: set[str] = set()

        for event in trace:
            if not isinstance(event, dict):
                continue
            if event.get("event") != "tool" or event.get("name") != "memory_search":
                continue
            if event.get("is_error"):
                continue
            event_result = event.get("result")
            expected_ids = (
                event_result.get("result_ids")
                if isinstance(event_result, dict)
                else None
            )
            if not isinstance(expected_ids, list):
                expected_ids = []
            arguments = event.get("arguments")
            if not isinstance(arguments, dict):
                continue
            try:
                hits, warnings = replay_search(service, arguments, expected_ids)
            except (KeyError, TypeError, ValueError) as exc:
                replay_warnings.append(str(exc))
                continue
            replay_warnings.extend(warnings)

            route_counts: Counter[str] = Counter()
            for result_id, hit in zip(expected_ids, hits):
                if not isinstance(result_id, str):
                    continue
                result_hits[result_id] = hit
                route_names = [item.route for item in hit.routes] or ["unattributed"]
                for route in route_names:
                    route_counts[route] += 1
                    route_search_counts[route] += 1
                    route_best_ranks[route].extend(
                        item.rank
                        for item in hit.routes
                        if item.route == route
                    )
                unique_sources.add(source_identity(hit))
            search_rows.append(
                {
                    "query": str(arguments.get("query") or ""),
                    "domain": str(arguments.get("domain") or ""),
                    "match_mode": str(arguments.get("match_mode") or "all"),
                    "hits": len(hits),
                    "route_hits": dict(sorted(route_counts.items())),
                }
            )

        submitted_ids: list[str] = []
        for event in trace:
            if (
                isinstance(event, dict)
                and event.get("event") == "submission"
                and isinstance(event.get("result_ids"), list)
            ):
                submitted_ids = [
                    item for item in event["result_ids"] if isinstance(item, str)
                ]
        submitted_sources = {
            source_identity(result_hits[result_id])
            for result_id in submitted_ids
            if result_id in result_hits
        }
        submitted_routes: Counter[str] = Counter()
        for result_id in submitted_ids:
            hit = result_hits.get(result_id)
            if hit is None:
                continue
            for route in [item.route for item in hit.routes] or ["unattributed"]:
                submitted_routes[route] += 1
                route_submitted_counts[route] += 1

        score_bool = bool(row.get("score_bool"))
        if score_bool:
            failure_layer = "correct"
        elif not search_rows:
            failure_layer = "no_search"
        elif not unique_sources:
            failure_layer = "no_lexical_candidate"
        elif not submitted_ids:
            failure_layer = "candidate_present_not_submitted"
        else:
            failure_layer = "submitted_but_reader_or_evidence_failed"
        questions.append(
            {
                "question_id": row.get("question_id"),
                "question_type": row.get("question_type"),
                "historical_score_bool": score_bool,
                "failure_layer": failure_layer,
                "search_count": len(search_rows),
                "unique_result_sources": len(unique_sources),
                "submitted_result_count": len(submitted_ids),
                "submitted_source_count": len(submitted_sources),
                "submitted_routes": dict(sorted(submitted_routes.items())),
                "searches": search_rows,
                "replay_warnings": replay_warnings,
            }
        )

    payload = {
        "run_dir": str(run_dir),
        "memory_state": str(memory_state),
        "score_semantics": (
            "historical reader score; route replay does not rerun the reader"
        ),
        "question_count": len(questions),
        "historical_correct": sum(
            bool(item["historical_score_bool"]) for item in questions
        ),
        "failure_layers": dict(
            sorted(
                Counter(
                    str(item["failure_layer"]) for item in questions
                ).items()
            )
        ),
        "route_search_counts": dict(sorted(route_search_counts.items())),
        "route_submitted_counts": dict(sorted(route_submitted_counts.items())),
        "route_rank_summary": {
            route: {
                "count": len(ranks),
                "minimum": min(ranks),
                "median": sorted(ranks)[len(ranks) // 2],
            }
            for route, ranks in sorted(route_best_ranks.items())
            if ranks
        },
        "questions": questions,
    }
    output = (
        args.output.expanduser().resolve()
        if args.output is not None
        else run_dir / "route_baseline.json"
    )
    output.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    lines = [
        "# Retrieval Route Baseline",
        "",
        f"- Questions: `{payload['question_count']}`",
        f"- Historical correct: `{payload['historical_correct']}`",
        f"- Failure layers: `{payload['failure_layers']}`",
        f"- Route search counts: `{payload['route_search_counts']}`",
        f"- Route submitted counts: `{payload['route_submitted_counts']}`",
        "",
        "| Question | Score | Failure Layer | Searches | Submitted |",
        "|---|---:|---|---:|---:|",
    ]
    for item in questions:
        lines.append(
            "| {question_id} | {score} | {layer} | {searches} | {submitted} |".format(
                question_id=item["question_id"],
                score="1" if item["historical_score_bool"] else "0",
                layer=item["failure_layer"],
                searches=item["search_count"],
                submitted=item["submitted_result_count"],
            )
        )
    output.with_suffix(".md").write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"json": str(output), "markdown": str(output.with_suffix('.md'))}))


def source_identity(hit: SearchHit) -> str:
    if hit.domain is SearchDomain.MEMORY:
        return f"{hit.note_id}:{hit.line_start}-{hit.line_end}"
    if hit.document_type == "element" and hit.element_id:
        return hit.element_id
    return f"session:{hit.session_id}#event-{hit.event_index}"


if __name__ == "__main__":
    main()

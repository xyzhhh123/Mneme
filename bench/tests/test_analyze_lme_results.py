from bench.analyze_lme_results import context_stats, summarize


def _row(
    *,
    score: bool,
    context: str,
    assembly: dict[str, object] | None = None,
) -> dict[str, object]:
    trace: list[dict[str, object]] = []
    if assembly is not None:
        trace.append({"event": "assembly", **assembly})
    return {
        "question_id": "question-one",
        "score_bool": score,
        "memory_context": [{"type": "text", "value": context}],
        "memory_post_query_metadata": {"trace": trace},
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "total_tokens": 12,
        },
    }


def test_context_stats_measures_source_and_body_duplicates() -> None:
    context = """Evidence: session:s1#event-1 | page=One
Trajectory: abc
Repeated body

Evidence: session:s2#event-2 | page=Two
Trajectory: abc
Repeated body

Evidence: session:s1#event-1#ui-7 | page=One
Trajectory: abc
Unique body
"""
    stats = context_stats(
        _row(
            score=False,
            context=context,
            assembly={
                "submitted_result_count": 3,
                "rendered_result_count": 2,
                "duplicate_body_result_count": 1,
                "incomplete_result_count": 0,
                "assembly_loss": False,
            },
        )
    )

    assert stats["context_blocks"] == 3
    assert stats["context_unique_sources"] == 2
    assert stats["context_unique_bodies"] == 2
    assert stats["context_duplicate_sources"] == 1
    assert stats["context_duplicate_bodies"] == 1
    assert stats["assembly_submitted_results"] == 3
    assert stats["assembly_rendered_results"] == 2
    assert stats["assembly_duplicate_body_results"] == 1
    assert stats["assembly_loss_questions"] == 0


def test_summarize_aggregates_assembly_failures() -> None:
    rows = [
        _row(
            score=False,
            context="Evidence: session:s1#event-1\nBody one\n",
            assembly={
                "submitted_result_count": 1,
                "rendered_result_count": 1,
                "duplicate_body_result_count": 0,
                "incomplete_result_count": 1,
                "missing_handle_count": 1,
                "assembly_loss": False,
            },
        ),
        _row(
            score=True,
            context="Evidence: session:s2#event-2\nBody two\n",
            assembly={
                "submitted_result_count": 1,
                "rendered_result_count": 1,
                "duplicate_body_result_count": 0,
                "incomplete_result_count": 0,
                "assembly_loss": False,
            },
        ),
    ]

    summary = summarize(rows)

    assert summary["correct"] == 1
    assert summary["assembly_event_count"] == 2
    assert summary["assembly_submitted_results"] == 2
    assert summary["assembly_incomplete_results"] == 1
    assert summary["assembly_loss_questions"] == 1

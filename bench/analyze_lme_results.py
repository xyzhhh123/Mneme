"""Compare LongMemEval-V2 per-question results without loading prompt text from disk twice."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


TRAJECTORY_PATTERN = re.compile(r"Trajectory:\s+([0-9a-fA-F]+)")
SOURCE_HEADER_PATTERN = re.compile(
    r"(?m)^(?:Evidence|Memory):\s*([^|\n]+)[^\n]*"
)
UI_SUFFIX_PATTERN = re.compile(r"#ui-\d+$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--treatment", type=Path, required=True)
    parser.add_argument("--control-label", default="control")
    parser.add_argument("--treatment-label", default="treatment")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    return parser.parse_args()


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_number} must be a JSON object")
            rows.append(value)
    return rows


def usage_value(row: dict[str, Any], key: str) -> int:
    usage = row.get("usage")
    if not isinstance(usage, dict):
        return 0
    value = usage.get(key)
    return int(value) if isinstance(value, (int, float)) else 0


def context_text(row: dict[str, Any]) -> str:
    context = row.get("memory_context")
    if not isinstance(context, list):
        return ""
    values: list[str] = []
    for item in context:
        if isinstance(item, dict) and isinstance(item.get("value"), str):
            values.append(item["value"])
    return "\n".join(values)


def context_stats(row: dict[str, Any]) -> dict[str, Any]:
    text = context_text(row)
    trajectory_ids = TRAJECTORY_PATTERN.findall(text)
    blocks = context_blocks(text)
    bodies = {
        hashlib.sha256(normalize_block_body(body).encode("utf-8")).hexdigest()
        for _, body in blocks
        if normalize_block_body(body)
    }
    sources = {source for source, _ in blocks}
    trace = _trace(row)
    assembly_events = [
        event
        for event in trace
        if isinstance(event, dict) and event.get("event") == "assembly"
    ]
    return {
        "context_chars": len(text),
        "context_slices": len(trajectory_ids),
        "context_unique_trajectories": len(set(trajectory_ids)),
        "context_blocks": len(blocks),
        "context_unique_sources": len(sources),
        "context_unique_bodies": len(bodies),
        "context_duplicate_sources": max(0, len(blocks) - len(sources)),
        "context_duplicate_bodies": max(0, len(blocks) - len(bodies)),
        "context_duplicate_source_ratio": (
            round(1 - len(sources) / len(blocks), 4) if blocks else 0.0
        ),
        "context_duplicate_body_ratio": (
            round(1 - len(bodies) / len(blocks), 4) if blocks else 0.0
        ),
        "context_repeated_slice_ratio": (
            round(1 - len(set(trajectory_ids)) / len(trajectory_ids), 4)
            if trajectory_ids
            else 0.0
        ),
        "assembly_event_count": len(assembly_events),
        "assembly_submitted_results": sum(
            _int_value(event.get("submitted_result_count"))
            for event in assembly_events
        ),
        "assembly_rendered_results": sum(
            _int_value(event.get("rendered_result_count"))
            for event in assembly_events
        ),
        "assembly_duplicate_body_results": sum(
            _int_value(event.get("duplicate_body_result_count"))
            for event in assembly_events
        ),
        "assembly_incomplete_results": sum(
            _int_value(event.get("incomplete_result_count"))
            for event in assembly_events
        ),
        "assembly_loss_questions": int(
            any(_assembly_loss(event) for event in assembly_events)
        ),
    }


def context_blocks(text: str) -> list[tuple[str, str]]:
    matches = list(SOURCE_HEADER_PATTERN.finditer(text))
    blocks: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        source = UI_SUFFIX_PATTERN.sub("", match.group(1).strip())
        blocks.append((source, text[match.end() : end]))
    return blocks


def normalize_block_body(value: str) -> str:
    return " ".join(value.casefold().split())


def _int_value(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


def _assembly_loss(event: dict[str, Any]) -> bool:
    if _int_value(event.get("missing_handle_count")) > 0:
        return True
    if _int_value(event.get("missing_anchor_count")) > 0:
        return True
    return (
        _int_value(event.get("submitted_result_count")) > 0
        and _int_value(event.get("rendered_result_count")) == 0
        and _int_value(event.get("duplicate_body_result_count")) == 0
    )


def _trace(row: dict[str, Any]) -> list[dict[str, Any]]:
    metadata = row.get("memory_post_query_metadata")
    trace = metadata.get("trace") if isinstance(metadata, dict) else None
    if not isinstance(trace, list):
        return []
    return [item for item in trace if isinstance(item, dict)]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    correct = sum(bool(row.get("score_bool")) for row in rows)
    unknown = sum(bool(row.get("is_unknown")) for row in rows)
    context_rows = [context_stats(row) for row in rows]
    return {
        "question_count": len(rows),
        "correct": correct,
        "accuracy": round(correct / len(rows), 4) if rows else 0.0,
        "unknown": unknown,
        "prompt_tokens": sum(usage_value(row, "prompt_tokens") for row in rows),
        "completion_tokens": sum(
            usage_value(row, "completion_tokens") for row in rows
        ),
        "total_tokens": sum(usage_value(row, "total_tokens") for row in rows),
        "memory_context_tokens": sum(
            int(row.get("memory_context_token_count") or 0) for row in rows
        ),
        "memory_query_seconds": round(
            sum(float(row.get("memory_query_duration_seconds") or 0) for row in rows),
            4,
        ),
        "context_chars": sum(item["context_chars"] for item in context_rows),
        "context_slices": sum(item["context_slices"] for item in context_rows),
        "context_unique_trajectories": sum(
            item["context_unique_trajectories"] for item in context_rows
        ),
        "context_blocks": sum(item["context_blocks"] for item in context_rows),
        "context_unique_sources": sum(
            item["context_unique_sources"] for item in context_rows
        ),
        "context_unique_bodies": sum(
            item["context_unique_bodies"] for item in context_rows
        ),
        "context_duplicate_sources": sum(
            item["context_duplicate_sources"] for item in context_rows
        ),
        "context_duplicate_bodies": sum(
            item["context_duplicate_bodies"] for item in context_rows
        ),
        "assembly_event_count": sum(
            item["assembly_event_count"] for item in context_rows
        ),
        "assembly_submitted_results": sum(
            item["assembly_submitted_results"] for item in context_rows
        ),
        "assembly_rendered_results": sum(
            item["assembly_rendered_results"] for item in context_rows
        ),
        "assembly_duplicate_body_results": sum(
            item["assembly_duplicate_body_results"] for item in context_rows
        ),
        "assembly_incomplete_results": sum(
            item["assembly_incomplete_results"] for item in context_rows
        ),
        "assembly_loss_questions": sum(
            item["assembly_loss_questions"] for item in context_rows
        ),
    }


def grouped_summary(
    rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        question_type = str(row.get("question_type") or "unknown")
        groups.setdefault(question_type, []).append(row)
    return {
        question_type: summarize(group)
        for question_type, group in sorted(groups.items())
    }


def pair_rows(
    control_rows: list[dict[str, Any]],
    treatment_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    control = {str(row["question_id"]): row for row in control_rows}
    treatment = {str(row["question_id"]): row for row in treatment_rows}
    if control.keys() != treatment.keys():
        missing_control = sorted(treatment.keys() - control.keys())
        missing_treatment = sorted(control.keys() - treatment.keys())
        raise ValueError(
            "question sets differ; "
            f"missing_control={missing_control[:10]}, "
            f"missing_treatment={missing_treatment[:10]}"
        )

    pairs: list[dict[str, Any]] = []
    for question_id in sorted(control):
        left = control[question_id]
        right = treatment[question_id]
        left_correct = bool(left.get("score_bool"))
        right_correct = bool(right.get("score_bool"))
        pairs.append(
            {
                "question_id": question_id,
                "question_type": right.get("question_type")
                or left.get("question_type"),
                "control_correct": left_correct,
                "treatment_correct": right_correct,
                "outcome": (
                    "both_correct"
                    if left_correct and right_correct
                    else "treatment_only"
                    if right_correct
                    else "control_only"
                    if left_correct
                    else "neither_correct"
                ),
                "control_answer": left.get("response_parsed_boxed"),
                "treatment_answer": right.get("response_parsed_boxed"),
                "answer_gold": right.get("answer_gold")
                or left.get("answer_gold"),
                "control_prompt_tokens": usage_value(left, "prompt_tokens"),
                "treatment_prompt_tokens": usage_value(right, "prompt_tokens"),
                "control_completion_tokens": usage_value(
                    left, "completion_tokens"
                ),
                "treatment_completion_tokens": usage_value(
                    right, "completion_tokens"
                ),
                **{
                    f"control_{key}": value
                    for key, value in context_stats(left).items()
                },
                **{
                    f"treatment_{key}": value
                    for key, value in context_stats(right).items()
                },
            }
        )
    return pairs


def build_report(
    *,
    control_label: str,
    treatment_label: str,
    control_rows: list[dict[str, Any]],
    treatment_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    pairs = pair_rows(control_rows, treatment_rows)
    outcomes = Counter(pair["outcome"] for pair in pairs)
    return {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "control_label": control_label,
        "treatment_label": treatment_label,
        "control": summarize(control_rows),
        "treatment": summarize(treatment_rows),
        "paired_outcomes": dict(sorted(outcomes.items())),
        "control_by_question_type": grouped_summary(control_rows),
        "treatment_by_question_type": grouped_summary(treatment_rows),
        "questions": pairs,
    }


def markdown_report(report: dict[str, Any]) -> str:
    control_label = report["control_label"]
    treatment_label = report["treatment_label"]
    outcomes = report["paired_outcomes"]
    lines = [
        f"# {control_label} vs {treatment_label}",
        "",
        f"Generated: `{report['created_at_utc']}`",
        "",
        "## Summary",
        "",
        "| Metric | " + control_label + " | " + treatment_label + " |",
        "|---|---:|---:|",
    ]
    for key in (
        "question_count",
        "correct",
        "accuracy",
        "unknown",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "memory_context_tokens",
        "memory_query_seconds",
        "context_slices",
        "context_unique_trajectories",
        "context_blocks",
        "context_unique_sources",
        "context_unique_bodies",
        "context_duplicate_sources",
        "context_duplicate_bodies",
        "assembly_event_count",
        "assembly_submitted_results",
        "assembly_rendered_results",
        "assembly_duplicate_body_results",
        "assembly_incomplete_results",
        "assembly_loss_questions",
    ):
        lines.append(
            f"| {key} | {report['control'][key]} | {report['treatment'][key]} |"
        )

    lines.extend(
        [
            "",
            "## Paired Outcomes",
            "",
            f"- both correct: {outcomes.get('both_correct', 0)}",
            f"- {treatment_label} only: {outcomes.get('treatment_only', 0)}",
            f"- {control_label} only: {outcomes.get('control_only', 0)}",
            f"- neither correct: {outcomes.get('neither_correct', 0)}",
            "",
            "## By Question Type",
            "",
            "| Type | "
            + control_label
            + " correct | "
            + treatment_label
            + " correct |",
            "|---|---:|---:|",
        ]
    )
    question_types = sorted(
        set(report["control_by_question_type"])
        | set(report["treatment_by_question_type"])
    )
    for question_type in question_types:
        control = report["control_by_question_type"].get(
            question_type, {"correct": 0}
        )
        treatment = report["treatment_by_question_type"].get(
            question_type, {"correct": 0}
        )
        lines.append(
            f"| {question_type} | {control['correct']} | "
            f"{treatment['correct']} |"
        )

    lines.extend(
        [
            "",
            "## Question Outcomes",
            "",
            "| Question | Type | Outcome | Gold | "
            + control_label
            + " answer | "
            + treatment_label
            + " answer |",
            "|---|---|---|---|---|---|",
        ]
    )
    for pair in report["questions"]:
        lines.append(
            "| {question_id} | {question_type} | {outcome} | {gold} | "
            "{control_answer} | {treatment_answer} |".format(
                question_id=pair["question_id"],
                question_type=pair["question_type"],
                outcome=pair["outcome"],
                gold=str(pair["answer_gold"]).replace("|", "\\|"),
                control_answer=str(pair["control_answer"]).replace("|", "\\|"),
                treatment_answer=str(pair["treatment_answer"]).replace(
                    "|", "\\|"
                ),
            )
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    args = parse_args()
    report = build_report(
        control_label=args.control_label,
        treatment_label=args.treatment_label,
        control_rows=load_rows(args.control),
        treatment_rows=load_rows(args.treatment),
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(
            markdown_report(report),
            encoding="utf-8",
        )
    print(
        json.dumps(
            {
                "control": report["control"],
                "treatment": report["treatment"],
                "paired_outcomes": report["paired_outcomes"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

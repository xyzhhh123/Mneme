"""Lexically diagnose whether gold evidence was retrieved for LongMemEval-V2.

This is an offline analysis helper. It is not imported by Mneme core or by the
benchmark memory backend and therefore cannot influence answers.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any


TRAJECTORY_PATTERN = re.compile(r"Trajectory:\s+([0-9a-fA-F]+)")
NON_WORD = re.compile(r"[^a-z0-9]+")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--haystack", type=Path, required=True)
    parser.add_argument("--trajectories", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--labels",
        type=Path,
        help="Optional diagnostic-only manual attribution overrides.",
    )
    return parser.parse_args()


def normalize(value: str) -> str:
    return " ".join(NON_WORD.sub(" ", value.lower()).split())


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


def context_text(row: dict[str, Any]) -> str:
    context = row.get("memory_context")
    if not isinstance(context, list):
        return ""
    return "\n".join(
        item["value"]
        for item in context
        if isinstance(item, dict) and isinstance(item.get("value"), str)
    )


def answer_phrases(answer: str) -> list[str]:
    phrases = [
        normalize(part)
        for part in re.split(r"[;,]", answer)
        if normalize(part)
    ]
    return phrases or [normalize(answer)]


def contains_phrase(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    if len(phrase) <= 2:
        return f" {phrase} " in f" {text} "
    return phrase in text


def l_failure_layer(classification: str) -> str:
    """Map detailed lexical diagnostics onto the Phase L acceptance layers."""

    return {
        "correct": "correct",
        "evidence_in_context_wrong_answer": "reader_failure",
        "candidate_trajectory_retrieved": "assembly_loss",
        "retrieval_miss": "retrieval_miss",
        "no_lexical_gold_evidence": "ambiguous_evidence",
    }.get(classification, "ambiguous_evidence")


def load_label_overrides(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("labels file must be a JSON object")
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, dict):
        raise ValueError("labels file must contain a questions object")
    allowed = {
        "retrieval_miss",
        "assembly_loss",
        "reader_failure",
        "ambiguous_evidence",
    }
    overrides: dict[str, dict[str, str]] = {}
    for question_id, raw in raw_questions.items():
        if not isinstance(question_id, str) or not isinstance(raw, dict):
            raise ValueError("label entries must map string IDs to objects")
        layer = raw.get("l_failure_layer")
        if layer not in allowed:
            raise ValueError(
                f"invalid l_failure_layer for {question_id}: {layer!r}"
            )
        reason = raw.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError(f"reason for {question_id} must be a string")
        overrides[question_id] = {
            "l_failure_layer": layer,
            "reason": reason,
        }
    return overrides


def trajectory_text(trajectory: dict[str, Any]) -> str:
    values = [
        str(trajectory.get("goal") or ""),
        str(trajectory.get("start_url") or ""),
    ]
    actions = trajectory.get("actions")
    if isinstance(actions, list):
        values.extend(str(action) for action in actions)
    states = trajectory.get("states")
    if isinstance(states, list):
        for state in states:
            if not isinstance(state, dict):
                continue
            values.extend(
                [
                    str(state.get("url") or ""),
                    str(state.get("action") or ""),
                    str(state.get("thought") or state.get("thoughts") or ""),
                    str(
                        state.get("accessibility_tree")
                        or state.get("text")
                        or ""
                    ),
                ]
            )
    return normalize("\n".join(values))


def main() -> None:
    args = parse_args()
    rows = load_rows(args.results)
    overrides = load_label_overrides(args.labels)
    haystack = json.loads(args.haystack.read_text(encoding="utf-8"))
    if not isinstance(haystack, dict):
        raise SystemExit("haystack must be a JSON object")

    selected_ids = {
        trajectory_id
        for row in rows
        for trajectory_id in haystack[str(row["question_id"])]
    }
    trajectory_texts: dict[str, str] = {}
    with args.trajectories.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            trajectory = json.loads(line)
            if not isinstance(trajectory, dict):
                raise ValueError(
                    f"{args.trajectories}:{line_number} must be a JSON object"
                )
            trajectory_id = trajectory.get("id")
            if trajectory_id in selected_ids:
                trajectory_texts[str(trajectory_id)] = trajectory_text(trajectory)

    missing_haystack_ids = selected_ids - trajectory_texts.keys()
    if missing_haystack_ids:
        raise SystemExit(
            "trajectory file is missing haystack IDs: "
            + ", ".join(sorted(missing_haystack_ids)[:20])
        )

    diagnostics: list[dict[str, Any]] = []
    for row in rows:
        question_id = str(row["question_id"])
        answer = str(row.get("answer_gold") or "")
        phrases = answer_phrases(answer)
        candidate_ids: list[str] = []
        phrase_hits: dict[str, int] = {phrase: 0 for phrase in phrases}
        for trajectory_id in haystack[question_id]:
            text = trajectory_texts[str(trajectory_id)]
            matches = {
                phrase: contains_phrase(text, phrase)
                for phrase in phrases
            }
            for phrase, matched in matches.items():
                if matched:
                    phrase_hits[phrase] += 1
            if all(matches.values()):
                candidate_ids.append(str(trajectory_id))

        context = normalize(context_text(row))
        context_ids = set(TRAJECTORY_PATTERN.findall(context_text(row)))
        evidence_in_context = all(
            contains_phrase(context, phrase) for phrase in phrases
        )
        candidate_retrieved = bool(context_ids & set(candidate_ids))
        score_bool = bool(row.get("score_bool"))
        if score_bool:
            classification = "correct"
        elif evidence_in_context:
            classification = "evidence_in_context_wrong_answer"
        elif candidate_retrieved:
            classification = "candidate_trajectory_retrieved"
        elif candidate_ids:
            classification = "retrieval_miss"
        else:
            classification = "no_lexical_gold_evidence"
        override = None if score_bool else overrides.get(question_id)
        failure_layer = (
            override["l_failure_layer"]
            if override is not None
            else l_failure_layer(classification)
        )

        diagnostics.append(
            {
                "question_id": question_id,
                "question_type": row.get("question_type"),
                "score_bool": score_bool,
                "response": row.get("response_parsed_boxed"),
                "answer_gold": answer,
                "phrases": phrases,
                "candidate_trajectory_ids": candidate_ids,
                "retrieved_trajectory_ids": sorted(context_ids),
                "candidate_retrieved": candidate_retrieved,
                "evidence_in_context": evidence_in_context,
                "phrase_trajectory_counts": phrase_hits,
                "classification": classification,
                "l_failure_layer": failure_layer,
                "attribution_source": (
                    "manual_label" if override is not None else "lexical_heuristic"
                ),
                "attribution_reason": (
                    override["reason"] if override is not None else ""
                ),
            }
        )

    counts = Counter(item["classification"] for item in diagnostics)
    layer_counts = Counter(item["l_failure_layer"] for item in diagnostics)
    output = {
        "result_source": str(args.results.resolve()),
        "haystack_source": str(args.haystack.resolve()),
        "trajectory_source": str(args.trajectories.resolve()),
        "question_count": len(rows),
        "manual_label_count": sum(
            item["attribution_source"] == "manual_label"
            for item in diagnostics
        ),
        "classification_counts": dict(sorted(counts.items())),
        "l_failure_layers": dict(sorted(layer_counts.items())),
        "diagnostics": diagnostics,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(output["l_failure_layers"], ensure_ascii=False))


if __name__ == "__main__":
    main()

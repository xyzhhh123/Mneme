import ast
import asyncio
from pathlib import Path

from mneme.ai import (
    AssistantMessage,
    ModelSpec,
    StreamDone,
    TextBlock,
    Usage,
    create_provider,
)
from mneme.dreaming import (
    ProviderCandidateGenerator,
    SessionObservation,
    candidate_from_text,
)


class FakeProvider:
    def __init__(self, text: str) -> None:
        self.text = text
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        yield StreamDone(
            stop_reason="stop",
            message=AssistantMessage([TextBlock(self.text)], stop_reason="stop"),
            usage=Usage(),
        )


class SequenceProvider:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        text = self.texts[min(len(self.requests) - 1, len(self.texts) - 1)]
        yield StreamDone(
            stop_reason="stop",
            message=AssistantMessage([TextBlock(text)], stop_reason="stop"),
            usage=Usage(),
        )


def test_memory_ai_factory_uses_its_own_provider_classes() -> None:
    spec = ModelSpec(
        provider="openai_compat",
        model="test",
        base_url="https://example.invalid/v1",
        context_window=8_192,
        max_output_tokens=1_024,
    )
    provider = create_provider(spec, "")
    assert provider.__class__.__module__.startswith("mneme.ai.providers")


def test_mneme_core_does_not_import_a_product_harness() -> None:
    root = Path(__file__).parents[1]
    violations: list[str] = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "gradus.ai" or alias.name.startswith("gradus.ai."):
                        violations.append(f"{path}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "gradus.ai" or node.module.startswith("gradus.ai."):
                    violations.append(f"{path}: from {node.module}")
    assert violations == []


def test_candidate_from_text_accepts_fenced_json() -> None:
    candidate = candidate_from_text(
        """```json
{"note_id":"package-manager","path":"notes/package-manager.md","content":"# Package Manager\\n\\nUse pnpm."}
```"""
    )
    assert candidate.note_id == "package-manager"
    assert candidate.path == "notes/package-manager.md"
    assert candidate.evidence_refs == ()


def test_candidate_from_text_extracts_json_from_model_explanation() -> None:
    candidate = candidate_from_text(
        """Here is the durable note:
{"note_id":"package-manager","path":"notes/package-manager.md","content":"# Package Manager\\n\\nUse pnpm."}
This note is based only on the supplied transcript."""
    )
    assert candidate.note_id == "package-manager"
    assert candidate.path == "notes/package-manager.md"
    assert "Use pnpm." in candidate.content


def test_provider_candidate_generator_uses_internal_ai_contract() -> None:
    provider = FakeProvider(
        '{"note_id":"one","path":"notes/one.md","content":"# One"}'
    )
    generator = ProviderCandidateGenerator(
        provider,
        max_input_chars=1_000,
        max_output_tokens=200,
    )
    observation = SessionObservation(
        session_id="session-one",
        evidence_refs=(),
        events=({"event_index": 0, "kind": "turn", "content": "Use pnpm."},),
        transcript="[0] turn\nUse pnpm.",
    )

    candidate = asyncio.run(generator(observation))

    assert candidate.note_id == "one"
    assert provider.requests[0].max_output_tokens == 200


def test_provider_candidate_generator_repairs_invalid_output() -> None:
    provider = SequenceProvider(
        [
            "I could not format that as JSON.",
            '{"note_id":"one","path":"notes/one.md","content":"# One"}',
        ]
    )
    generator = ProviderCandidateGenerator(
        provider,
        max_input_chars=1_000,
        max_output_tokens=200,
    )
    observation = SessionObservation(
        session_id="session-one",
        evidence_refs=(),
        events=({"event_index": 0, "kind": "turn", "content": "Use pnpm."},),
        transcript="[0] turn\nUse pnpm.",
    )

    candidate = asyncio.run(generator(observation))

    assert candidate.note_id == "one"
    assert len(provider.requests) == 2
    assert "Repair the previous response" in provider.requests[1].messages[0].content

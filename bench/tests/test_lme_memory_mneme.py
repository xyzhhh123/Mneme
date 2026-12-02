"""Offline contract tests for the single LongMemEval Mneme pipeline."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch

from bench.lme_query_agent import LmeQueryAgent, QueryAgentResult
from mneme import CandidateDraft, MemoryState
from mneme.ai import AssistantMessage, ModelSpec, StreamDone, Usage
from mneme.ai.types import ToolCallBlock


def _load_adapter():
    package = types.ModuleType("memory_modules")
    package.__path__ = []
    memory_module = types.ModuleType("memory_modules.memory")

    class Memory:
        def __init__(self, memory_params):
            self.memory_params = memory_params
            self._query_context = {}

        def set_query_context(self, *, query_invocation_id: str) -> None:
            self._query_context = {
                "query_invocation_id": query_invocation_id,
            }

        def get_query_context(self) -> dict[str, str]:
            return dict(self._query_context)

        def clear_query_context(self) -> None:
            self._query_context = {}

    class MemoryContextItem(dict):
        pass

    def register_memory(memory_cls):
        return memory_cls

    memory_module.Memory = Memory
    memory_module.MemoryContextItem = MemoryContextItem
    memory_module.register_memory = register_memory
    path = Path(__file__).resolve().parents[1] / "lme_memory_mneme.py"
    spec = importlib.util.spec_from_file_location("_test_lme_memory_mneme", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {
            "memory_modules": package,
            "memory_modules.memory": memory_module,
            spec.name: module,
        },
    ):
        spec.loader.exec_module(module)
    return module


class StaticQueryAgent:
    def __init__(self, context: str) -> None:
        self.context = context
        self.questions: list[str] = []

    async def run(self, question: str) -> QueryAgentResult:
        self.questions.append(question)
        return QueryAgentResult(
            context=self.context,
            submitted_ids=(),
            termination="submitted",
            trace=(),
            usage=Usage(),
        )


class ToolProvider:
    def __init__(self, messages: list[AssistantMessage]) -> None:
        self.spec = ModelSpec(
            provider="fake",
            model="fake",
            base_url="",
            context_window=32_000,
            max_output_tokens=4096,
        )
        self.messages = messages
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        message = self.messages[min(len(self.requests) - 1, len(self.messages) - 1)]
        yield StreamDone(
            stop_reason=message.stop_reason or "stop",
            message=message,
            usage=Usage(),
        )


def _tool_call(
    call_id: str,
    name: str,
    arguments: dict,
) -> AssistantMessage:
    return AssistantMessage(
        [ToolCallBlock(id=call_id, name=name, arguments=arguments)],
        stop_reason="tool_use",
    )


def test_batch_dreaming_and_query_agent_are_one_pipeline(
    tmp_path: Path,
) -> None:
    adapter = _load_adapter()

    async def generate(observation):
        return CandidateDraft(
            note_id=f"note-{observation.session_id}",
            path=f"notes/{observation.session_id}.md",
            content=(
                "# Environment Memory\n\n"
                "The largest SSD option adds 300 dollars."
            ),
            evidence_refs=(),
        )

    query_agent = StaticQueryAgent(
        "Evidence: session:order#event-1\n"
        "Dell XPS largest SSD adds 300 dollars"
    )
    adapter._build_candidate_generator = lambda **_kwargs: generate
    adapter._build_query_agent = lambda **_kwargs: query_agent
    memory = adapter.MnemeMemory(
        {
            "workspace_dir": str(tmp_path),
            "dream_batch_size": 2,
            "max_context_chars": 8000,
        }
    )
    memory.insert(
        {
            "id": "trajectory-one",
            "goal": "Order a developer laptop",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/catalog",
                    "action": "open catalog",
                    "thought": "Find hardware",
                    "accessibility_tree": "Catalog Items Developer Laptop",
                }
            ],
        }
    )
    memory.insert(
        {
            "id": "trajectory-two",
            "goal": "Choose laptop storage",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/order",
                    "action": "choose largest SSD",
                    "thought": "Check price",
                    "accessibility_tree": "Dell XPS largest SSD adds 300 dollars",
                }
            ],
        }
    )

    memory.set_query_context(query_invocation_id="query-1")
    try:
        context = memory.query(
            "What extra price does the largest SSD add?"
        )[0]["value"]
        metadata = memory.post_query_hook(
            query="What extra price does the largest SSD add?",
            query_image=None,
            memory_context=[{"type": "text", "value": context}],
        )
    finally:
        memory.clear_query_context()

    assert "Dell XPS largest SSD adds 300 dollars" in context
    assert metadata is not None
    assert metadata["termination"] == "submitted"
    assert query_agent.questions == [
        "What extra price does the largest SSD add?"
    ]
    assert len(memory.core.store.list_records()) == 1
    assert len(memory.core.scheduler.jobs(status="completed")) == 1
    assert memory.core.scheduler.jobs(status="pending") == ()


def test_adapter_keeps_full_accessibility_tree_as_evidence(
    tmp_path: Path,
) -> None:
    adapter = _load_adapter()

    async def generate(observation):
        return CandidateDraft(
            note_id=f"note-{observation.session_id}",
            path=f"notes/{observation.session_id}.md",
            content="# Environment Memory\n\nDeep UI facts are retained.",
            evidence_refs=(),
        )

    adapter._build_candidate_generator = lambda **_kwargs: generate
    adapter._build_query_agent = lambda **_kwargs: StaticQueryAgent("")
    memory = adapter.MnemeMemory(
        {
            "workspace_dir": str(tmp_path),
            "dream_batch_size": 2,
            "max_context_chars": 8000,
        }
    )
    long_prefix = "StaticText '" + ("A" * 6000) + "'"
    memory.insert(
        {
            "id": "long-tree-one",
            "goal": "Inspect a long tree",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/long",
                    "accessibility_tree": (
                        "RootWebArea 'Long Tree'\n"
                        f"{long_prefix}\n"
                        "button 'Deep Needle', clickable, visible"
                    ),
                }
            ],
        }
    )
    memory.insert(
        {
            "id": "long-tree-two",
            "goal": "Second batch member",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/second",
                    "accessibility_tree": "RootWebArea 'Second'",
                }
            ],
        }
    )
    memory.query("Where is Deep Needle?")

    documents = memory.core.evidence_index.documents()
    assert any("Deep Needle" in document.content for document in documents)
    assert any(
        element.name == "Deep Needle"
        for element in memory.core.evidence_index.elements()
    )


def test_adapter_query_agent_uses_real_phase_b_retrieval(
    tmp_path: Path,
) -> None:
    adapter = _load_adapter()

    async def generate(observation):
        return CandidateDraft(
            note_id=f"note-{observation.session_id}",
            path=f"notes/{observation.session_id}.md",
            content="# Environment Memory\n\nOne Deep Needle control.",
            evidence_refs=(),
        )

    provider = ToolProvider(
        [
            _tool_call(
                "c1",
                "memory_search",
                {
                    "query": "Deep Needle",
                    "domain": "evidence",
                    "limit": 6,
                    "excerpt_chars": 300,
                },
            ),
            _tool_call(
                "c2",
                "submit_context",
                {"result_ids": ["result-1"]},
            ),
        ]
    )

    def build_agent(**kwargs):
        return LmeQueryAgent(
            provider,
            kwargs["retrieval"],
            context_window=32_000,
            max_context_chars=kwargs["max_context_chars"],
            max_output_tokens=kwargs["max_output_tokens"],
            default_search_limit=kwargs["default_search_limit"],
            default_search_excerpt_chars=kwargs[
                "default_search_excerpt_chars"
            ],
        )

    adapter._build_candidate_generator = lambda **_kwargs: generate
    adapter._build_query_agent = build_agent
    memory = adapter.MnemeMemory(
        {
            "workspace_dir": str(tmp_path),
            "dream_batch_size": 2,
            "max_context_chars": 8000,
        }
    )
    memory.insert(
        {
            "id": "retrieval-one",
            "goal": "Inspect the target control",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/target",
                    "accessibility_tree": (
                        "RootWebArea 'Target Form'\n"
                        "  main '', visible\n"
                        "    button 'Deep Needle', clickable, visible"
                    ),
                }
            ],
        }
    )
    memory.insert(
        {
            "id": "retrieval-two",
            "goal": "Unrelated batch member",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/unrelated",
                    "accessibility_tree": "RootWebArea 'Unrelated'",
                }
            ],
        }
    )

    context = memory.query("Where is Deep Needle?")[0]["value"]

    assert "Evidence: session:batch-000000#event-1" in context
    assert "button 'Deep Needle', clickable, visible" in context
    assert memory.last_query is not None
    assert memory.last_query.submitted_ids == ("result-1",)
    assert provider.requests


def test_memory_workspace_can_be_saved_and_loaded(
    tmp_path: Path,
    monkeypatch,
) -> None:
    adapter = _load_adapter()

    async def generate(observation):
        return CandidateDraft(
            note_id=f"note-{observation.session_id}",
            path=f"notes/{observation.session_id}.md",
            content="# Environment Memory\n\nCached evidence is reusable.",
            evidence_refs=(),
        )

    adapter._build_candidate_generator = lambda **_kwargs: generate
    adapter._build_query_agent = lambda **_kwargs: StaticQueryAgent("")
    first = adapter.MnemeMemory(
        {
            "workspace_dir": str(tmp_path / "first"),
            "dream_batch_size": 1,
            "max_context_chars": 8000,
        }
    )
    first.insert(
        {
            "id": "cache-source",
            "goal": "Build a reusable memory",
            "states": [
                {
                    "state_index": 0,
                    "url": "https://example/cache",
                    "accessibility_tree": "RootWebArea 'Cached Form'",
                }
            ],
        }
    )
    first._finalize()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    first._save_backend(cache_dir)

    monkeypatch.setattr(
        adapter,
        "OpenAICompatEmbeddingProvider",
        lambda **_kwargs: type(
            "FakeEmbedder",
            (),
            {
                "identity": "fake:4",
                "dimensions": 4,
                "embed": lambda self, texts, **_kwargs: tuple(
                    (1.0, 0.0, 0.0, 0.0) for _ in texts
                ),
            },
        )(),
    )
    second = adapter.MnemeMemory(
        {
            "workspace_dir": str(tmp_path / "second"),
            "dream_batch_size": 1,
            "max_context_chars": 8000,
            "embedding": {
                "model": "fake-embedding",
                "base_url": "https://example.invalid/v1",
                "dimensions": 4,
                "api_key_env": "UNUSED_TEST_KEY",
            },
        }
    )
    second._load_backend(cache_dir)

    assert second.core.store.list_records(
        states=(MemoryState.ACTIVE,)
    )
    assert second.core.evidence_index.documents()
    assert second.core.retrieval.semantic_index is not None
    assert second.core.retrieval.semantic_index.pending_count() == 0

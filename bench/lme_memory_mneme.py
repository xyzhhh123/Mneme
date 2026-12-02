"""Single Mneme memory pipeline for LongMemEval-V2."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from memory_modules.memory import Memory, MemoryContextItem, register_memory

from bench.lme_query_agent import LmeQueryAgent, QueryAgentResult
from mneme import (
    BootstrapBuilder,
    DreamingEngine,
    DreamingService,
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    MnemeCore,
    ProviderCandidateGenerator,
    RetrievalPolicy,
    RetrievalService,
    ScopeWorkspace,
    SemanticIndex,
    UsageStore,
)
from mneme.ai import (
    ModelSpec,
    OpenAICompatEmbeddingProvider,
    create_provider,
)


@register_memory
class MnemeMemory(Memory):
    """Dreaming-compressed notes plus tool-driven exact evidence retrieval."""

    memory_type = "mneme"
    _runtime_param_keys = frozenset(
        {
            "workspace_dir",
            "trajectories_path",
            "query_trace_dir",
            "reader_temperature",
            "reader_top_p",
            "embedding",
            "retrieval_policy",
        }
    )

    @classmethod
    def reconcile_loaded_memory_config(
        cls,
        saved_config: dict[str, object],
        requested_config: dict[str, object] | None,
    ) -> dict[str, object]:
        """Allow retrieval-only settings to change without rebuilding state."""

        if requested_config is None:
            return {
                "memory_type": saved_config["memory_type"],
                "memory_params": dict(saved_config["memory_params"]),
            }
        if requested_config.get("memory_type") != cls.memory_type:
            raise RuntimeError("requested memory config type does not match Mneme")
        saved_params = dict(saved_config.get("memory_params") or {})
        requested_params = dict(requested_config.get("memory_params") or {})
        runtime_only = {"embedding", "retrieval_policy"}
        saved_core = {
            key: value
            for key, value in saved_params.items()
            if key not in runtime_only
        }
        requested_core = {
            key: value
            for key, value in requested_params.items()
            if key not in runtime_only
        }
        if saved_core != requested_core:
            raise RuntimeError(
                "Mneme persisted memory parameters differ from the requested config"
            )
        effective = dict(saved_core)
        effective.update(
            {
                key: value
                for key, value in requested_params.items()
                if key in runtime_only
            }
        )
        return {
            "memory_type": cls.memory_type,
            "memory_params": effective,
        }

    def __init__(self, memory_params: dict[str, object]) -> None:
        super().__init__(memory_params)
        self.max_context_chars = max(
            2_000,
            int(memory_params.get("max_context_chars", 12_000)),
        )
        self.query_default_limit = max(
            1,
            int(memory_params.get("query_default_limit", 8)),
        )
        self.query_default_excerpt_chars = max(
            1,
            int(memory_params.get("query_default_excerpt_chars", 300)),
        )
        self.dream_batch_size = max(
            1,
            int(memory_params.get("dream_batch_size", 4)),
        )
        self.dream_max_input_chars = max(
            4_000,
            int(memory_params.get("dream_max_input_chars", 60_000)),
        )
        self.dream_max_output_tokens = max(
            512,
            int(memory_params.get("dream_max_output_tokens", 4_096)),
        )
        self.dream_timeout_seconds = max(
            10.0,
            float(memory_params.get("dream_timeout_seconds", 180.0)),
        )

        configured_workspace = memory_params.get("workspace_dir")
        if isinstance(configured_workspace, str) and configured_workspace.strip():
            workspace_root = Path(configured_workspace).expanduser()
        else:
            workspace_root = Path(tempfile.mkdtemp(prefix="mneme-lme-"))
        workspace = ScopeWorkspace(workspace_root / "scope")
        store = MemoryStore(workspace, MemoryScope.THREAD, "longmemeval-v2")
        index = MemoryIndex(workspace)
        evidence_index = EvidenceIndex(workspace)
        retrieval = _build_retrieval_service(
            memory_params,
            workspace=workspace,
            store=store,
            index=index,
            evidence_index=evidence_index,
        )
        usage = UsageStore(workspace)
        bootstrap = BootstrapBuilder(store, index, usage)
        self.core = MnemeCore(
            store,
            index,
            evidence_index,
            retrieval,
            usage,
            bootstrap,
        )
        self._dreaming = DreamingService(
            evidence_index,
            DreamingEngine(store, index),
        )
        self._generator = _build_candidate_generator(
            max_input_chars=self.dream_max_input_chars,
            max_output_tokens=self.dream_max_output_tokens,
        )
        self._query_agent_factory = lambda: _build_query_agent(
            retrieval=retrieval,
            max_context_chars=self.max_context_chars,
            max_output_tokens=min(2_048, self.dream_max_output_tokens),
            default_search_limit=self.query_default_limit,
            default_search_excerpt_chars=self.query_default_excerpt_chars,
        )
        self._buffer: list[dict[str, object]] = []
        self._batch_index = 0
        self._finalized = False
        self.last_query: QueryAgentResult | None = None
        self._query_results: dict[str, QueryAgentResult] = {}
        self._query_results_lock = threading.Lock()

    @property
    def memory_config(self) -> dict[str, object]:
        return {
            "memory_type": self.memory_type,
            "memory_params": {
                key: value
                for key, value in self.memory_params.items()
                if key not in self._runtime_param_keys
            },
        }

    def _save_backend(self, output_dir: Path) -> None:
        target = output_dir / "workspace"
        if target.exists():
            raise RuntimeError(f"memory cache workspace already exists: {target}")
        source_root = self.core.store.workspace.root
        shutil.copytree(
            source_root,
            target,
            ignore=shutil.ignore_patterns(
                "memory.sqlite",
                "memory.sqlite-journal",
                "memory.sqlite-shm",
                "memory.sqlite-wal",
            ),
        )
        source_db = self.core.store.workspace.db_path
        target_db = target / ".meta" / "memory.sqlite"
        source_connection = sqlite3.connect(source_db)
        target_connection = sqlite3.connect(target_db)
        try:
            source_connection.backup(target_connection)
        finally:
            target_connection.close()
            source_connection.close()

    def _load_backend(self, input_dir: Path) -> None:
        source = input_dir / "workspace"
        if not source.is_dir():
            raise RuntimeError(f"memory cache workspace is missing: {source}")
        target = self.core.store.workspace.root
        for child in target.iterdir():
            if child.name == ".meta":
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        target_meta = target / ".meta"
        source_db = source / ".meta" / "memory.sqlite"
        target_db = target_meta / "memory.sqlite"
        if not source_db.is_file() or not target_db.is_file():
            raise RuntimeError("memory cache is missing its SQLite database")
        for child in target_meta.iterdir():
            if child.name.startswith("memory.sqlite"):
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        source_connection = sqlite3.connect(source_db)
        target_connection = sqlite3.connect(target_db)
        try:
            source_connection.backup(target_connection)
        finally:
            target_connection.close()
            source_connection.close()
        shutil.copytree(
            source,
            target,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("memory.sqlite*"),
        )
        self.core.store.ensure_schema()
        self.core.index.ensure_schema()
        self.core.evidence_index.ensure_schema()
        if self.core.retrieval.semantic_index is not None:
            self.core.retrieval.semantic_index.ensure_schema()

    def insert(self, trajectory: dict[str, object]) -> None:
        if self._finalized:
            raise RuntimeError("cannot insert after the first query")
        if not str(trajectory.get("id") or "").strip():
            return
        self._buffer.append(trajectory)
        if len(self._buffer) >= self.dream_batch_size:
            self._flush_batch()

    def query(
        self,
        query: str,
        query_image: str | None = None,
    ) -> list[MemoryContextItem]:
        del query_image
        self._finalize()
        result = self._run_query_agent(query)
        self.last_query = result
        invocation_id = self.get_query_context().get("query_invocation_id")
        if invocation_id:
            with self._query_results_lock:
                self._query_results[invocation_id] = result
        context = result.context.strip()
        return [{"type": "text", "value": context}] if context else []

    def post_query_hook(
        self,
        *,
        query: str,
        query_image: str | None,
        memory_context: list[MemoryContextItem],
    ) -> dict[str, object] | None:
        del query, query_image, memory_context
        invocation_id = self.get_query_context().get("query_invocation_id")
        if not invocation_id:
            return None
        with self._query_results_lock:
            result = self._query_results.pop(invocation_id, None)
        if result is None:
            return None
        return {
            "termination": result.termination,
            "submitted_ids": list(result.submitted_ids),
            "usage": {
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "cache_read_tokens": result.usage.cache_read_tokens,
                "cache_write_tokens": result.usage.cache_write_tokens,
            },
            "trace": list(result.trace),
            "semantic_pending": (
                self.core.retrieval.semantic_index.pending_count(
                    current_identity=True
                )
                if self.core.retrieval.semantic_index is not None
                else 0
            ),
            "semantic_pending_details": (
                list(
                    self.core.retrieval.semantic_index.pending_details(
                        limit=20,
                        current_identity=True,
                    )
                )
                if self.core.retrieval.semantic_index is not None
                else []
            ),
            "semantic_prebuild": (
                {
                    "running": status.running,
                    "rerun_requested": status.rerun_requested,
                    "last_error": status.last_error,
                    "started_at": status.started_at,
                    "finished_at": status.finished_at,
                }
                if (
                    self.core.retrieval.semantic_index is not None
                    and (
                        status := self.core.retrieval.semantic_index.prebuild_status()
                    )
                )
                else None
            ),
        }

    def _run_query_agent(self, question: str) -> QueryAgentResult:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._query_agent_factory().run(question))
        raise RuntimeError("query agent cannot run inside an active event loop")

    def _flush_batch(self) -> None:
        if not self._buffer:
            return
        session_id = f"batch-{self._batch_index:06d}"
        self._batch_index += 1
        count = 0
        for trajectory in self._buffer:
            trajectory_id = str(trajectory["id"])
            count += self._append_trajectory_events(
                session_id=session_id,
                trajectory_id=trajectory_id,
                trajectory=trajectory,
            )
        self._buffer.clear()
        if count == 0:
            return
        self.core.evidence_index.rebuild_session(session_id)
        self._drain_dreaming()
        self._schedule_semantic_prebuild()

    def _schedule_semantic_prebuild(self) -> None:
        semantic_index = self.core.retrieval.semantic_index
        if semantic_index is None:
            return
        if self.memory_params.get("semantic_prebuild", True) is False:
            return
        semantic_index.schedule_prebuild()

    def _append_trajectory_events(
        self,
        *,
        session_id: str,
        trajectory_id: str,
        trajectory: dict[str, object],
    ) -> int:
        goal = str(trajectory.get("goal") or "")
        states = [
            dict(state)
            for state in (trajectory.get("states") or [])
            if isinstance(state, dict)
        ]
        rendered = [
            f"Trajectory: {trajectory_id}\nGoal: {goal}",
            *(
                _render_state(
                    trajectory_id=trajectory_id,
                    goal=goal,
                    state=state,
                )
                for state in states
            ),
        ]
        for content in rendered:
            self.core.store.append_evidence(
                session_id,
                content,
                kind="benchmark_trajectory",
                metadata={"trajectory_id": trajectory_id},
            )
        return len(rendered)

    def _finalize(self) -> None:
        if self._finalized:
            return
        self._flush_batch()
        self._drain_dreaming()
        failed = self.core.scheduler.jobs(status="failed")
        if failed:
            details = "; ".join(
                f"{job['session_id']}: {job['last_error']}" for job in failed
            )
            raise RuntimeError(f"Dreaming failed: {details}")
        self._finalized = True
        self._schedule_semantic_prebuild()

    def _drain_dreaming(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._drain_dreaming_async())
            return
        raise RuntimeError("Mneme Dreaming cannot run inside an active event loop")

    async def _drain_dreaming_async(self) -> None:
        self.core.scheduler.enqueue_pending_sessions()
        owner = f"lme-{uuid4().hex}"
        for _ in range(1_000):
            pending = (
                self.core.scheduler.jobs(status="pending")
                + self.core.scheduler.jobs(status="repair")
            )
            if not pending:
                return
            result = await self.core.scheduler.run_once(
                self._dreaming,
                self._generator,
                owner=owner,
                lease_seconds=max(30.0, self.dream_timeout_seconds),
                timeout_seconds=self.dream_timeout_seconds,
                max_attempts=3,
                repair_delay_seconds=0,
            )
            if result.status == "no_job":
                return
            if result.status == "repair":
                continue
            if result.status != "completed":
                raise RuntimeError(
                    f"Dreaming job {result.job.session_id if result.job else '?'} "
                    f"ended with {result.status}: {result.error}"
                )
        raise RuntimeError("Dreaming drain exceeded the safety limit")


def _build_candidate_generator(
    *,
    max_input_chars: int,
    max_output_tokens: int,
) -> ProviderCandidateGenerator:
    provider = _build_provider(max_output_tokens=max_output_tokens)
    return ProviderCandidateGenerator(
        provider,
        max_input_chars=max_input_chars,
        max_output_tokens=max_output_tokens,
    )


def _build_retrieval_service(
    memory_params: dict[str, object],
    *,
    workspace: ScopeWorkspace,
    store: MemoryStore,
    index: MemoryIndex,
    evidence_index: EvidenceIndex,
) -> RetrievalService:
    raw_policy = memory_params.get("retrieval_policy")
    policy = RetrievalPolicy.from_mapping(
        raw_policy if isinstance(raw_policy, dict) else None
    )
    raw_embedding = memory_params.get("embedding")
    semantic_index = None
    if raw_embedding is not None:
        if not isinstance(raw_embedding, dict):
            raise RuntimeError("embedding config must be an object")
        model = raw_embedding.get("model")
        base_url = raw_embedding.get("base_url")
        dimensions = raw_embedding.get("dimensions")
        if not isinstance(model, str) or not model.strip():
            raise RuntimeError("embedding.model must be a non-empty string")
        if not isinstance(base_url, str) or not base_url.strip():
            raise RuntimeError("embedding.base_url must be a non-empty string")
        if not isinstance(dimensions, int) or dimensions < 1:
            raise RuntimeError("embedding.dimensions must be a positive integer")
        api_key_env = str(
            raw_embedding.get("api_key_env", "OPENAI_API_KEY")
        )
        api_key = os.environ.get(api_key_env)
        provider = OpenAICompatEmbeddingProvider(
            model=model,
            dimensions=dimensions,
            base_url=base_url,
            api_key=api_key,
            batch_size=int(raw_embedding.get("batch_size", 16)),
            max_batch_chars=int(raw_embedding.get("max_batch_chars", 24_000)),
            timeout_seconds=float(raw_embedding.get("timeout_seconds", 20.0)),
            provider_namespace=str(
                raw_embedding.get("provider_namespace", "openai_compatible")
            ),
            representation_version=str(
                raw_embedding.get("representation_version", "v1")
            ),
            query_prefix=str(raw_embedding.get("query_prefix", "")),
            document_prefix=str(raw_embedding.get("document_prefix", "")),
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
    return RetrievalService(
        store,
        index,
        evidence_index,
        semantic_index=semantic_index,
        policy=policy,
    )


def _build_query_agent(
    *,
    retrieval: RetrievalService,
    max_context_chars: int,
    max_output_tokens: int,
    default_search_limit: int,
    default_search_excerpt_chars: int,
) -> LmeQueryAgent:
    provider = _build_provider(
        max_output_tokens=max(4096, max_output_tokens),
    )
    return LmeQueryAgent(
        provider,
        retrieval,
        context_window=provider.spec.context_window,
        max_context_chars=max_context_chars,
        max_output_tokens=max_output_tokens,
        default_search_limit=default_search_limit,
        default_search_excerpt_chars=default_search_excerpt_chars,
    )


def _build_provider(*, max_output_tokens: int):
    missing = [
        name
        for name in (
            "MNEME_DREAM_API_KEY",
            "MNEME_DREAM_BASE_URL",
            "MNEME_DREAM_MODEL",
        )
        if not os.environ.get(name)
    ]
    if missing:
        raise RuntimeError(
            "Dreaming is required for the Mneme benchmark pipeline; missing "
            + ", ".join(missing)
        )
    return create_provider(
        ModelSpec(
            provider="openai_compat",
            model=os.environ["MNEME_DREAM_MODEL"],
            base_url=os.environ["MNEME_DREAM_BASE_URL"],
            context_window=128_000,
            max_output_tokens=max_output_tokens,
        ),
        os.environ["MNEME_DREAM_API_KEY"],
        headers={
            "x-opencode-session": os.environ.get(
                "MNEME_DREAM_SESSION_ID",
                f"mneme-{uuid4().hex}",
            )
        },
    )


def _render_state(
    *,
    trajectory_id: str,
    goal: str,
    state: dict[str, Any],
) -> str:
    url = str(state.get("url") or "")
    action = state.get("action")
    thought = str(state.get("thought") or "")
    tree = str(state.get("accessibility_tree") or "")
    action_text = (
        json.dumps(action, ensure_ascii=False)
        if isinstance(action, (dict, list))
        else str(action or "")
    )
    return "\n".join(
        [
            f"Trajectory: {trajectory_id}",
            f"Goal: {goal}",
            f"State: {state.get('state_index')}",
            f"URL: {url}",
            f"Thought: {thought}",
            f"Action: {action_text}",
            "Accessibility tree:",
            tree,
        ]
    )

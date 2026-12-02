from pathlib import Path

from mneme import (
    BootstrapBuilder,
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    MnemeCore,
    RetrievalService,
    ScopeWorkspace,
    UsageStore,
    memory_guidance,
)


def core(tmp_path: Path) -> tuple[MnemeCore, BootstrapBuilder]:
    workspace = ScopeWorkspace(tmp_path / "scope")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence = EvidenceIndex(workspace)
    usage = UsageStore(workspace)
    bootstrap = BootstrapBuilder(store, index, usage)
    return (
        MnemeCore(
            store,
            index,
            evidence,
            RetrievalService(store, index, evidence),
            usage,
            bootstrap,
        ),
        bootstrap,
    )


def test_control_api_runs_session_lifecycle(tmp_path: Path) -> None:
    api, bootstrap = core(tmp_path)
    binding = api.begin_session("session-one", token_budget=200)
    assert binding.generation == 0
    refs = api.append_events(
        "session-one",
        (("turn", "Use pnpm."),),
    )
    assert len(refs) == 1
    assert api.seal_session("session-one") == 1
    assert bootstrap.build(token_budget=200).memory_generation >= 0


def test_capability_guidance_is_explicit() -> None:
    text = memory_guidance(("minimal", "verify"))
    assert "low-authority" in text
    assert "Verify" in text

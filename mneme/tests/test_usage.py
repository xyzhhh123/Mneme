from datetime import datetime, timezone
from pathlib import Path

from mneme import (
    BootstrapBuilder,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    MemoryCitation,
    ScopeWorkspace,
    UsageStore,
    parse_memory_citations,
    strip_memory_citations,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def test_citation_parser_and_strip() -> None:
    text = (
        "answer\n\n"
        '<mneme-memory-citation><citation note_id="one" start="1" end="3">'
        "used project setup</citation></mneme-memory-citation>"
    )

    citations = parse_memory_citations(text)
    assert citations == (
        MemoryCitation(
            note_id="one",
            line_start=1,
            line_end=3,
            detail="used project setup",
        ),
    )
    assert strip_memory_citations(text) == "answer"


def test_usage_counts_and_bootstrap_priority(tmp_path: Path) -> None:
    workspace = ScopeWorkspace(tmp_path / "project")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    usage = UsageStore(workspace)
    store.create_note(
        "notes/low.md",
        "# Low\n\nused less",
        note_id="low",
        now=NOW,
    )
    store.create_note(
        "notes/high.md",
        "# High\n\nused more",
        note_id="high",
        now=NOW,
    )
    usage.record_retrieval(("high",), source_id="search", now=NOW)
    usage.record_read(
        "high",
        source_id="read",
        line_start=1,
        line_end=2,
        now=NOW,
    )
    usage.record_citations(
        (MemoryCitation("high", 1, 2, "answer used it"),),
        source_id="answer",
        now=NOW,
    )
    index.rebuild(store)

    context = BootstrapBuilder(store, index, usage).build(token_budget=200)

    assert context.included_note_ids[0] == "high"
    record = usage.get("high")
    assert record.retrieval_count == 1
    assert record.read_count == 1
    assert record.citation_count == 1
    assert record.last_used_at == NOW

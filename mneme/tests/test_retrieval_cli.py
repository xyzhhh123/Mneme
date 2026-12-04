from datetime import datetime, timezone
import json
from pathlib import Path

from mneme import (
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    ScopeWorkspace,
    SemanticIndex,
)
from mneme.cli import backfill_vectors, missing_vectors, retrieval_status
from mneme.ai.embeddings import EmbeddingUnavailable
from mneme import RetrievalIntegrityError, SemanticBusy

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


class FakeEmbedder:
    identity = "fake:2"
    dimensions = 2

    def embed(self, texts, *, timeout_seconds=None):
        del timeout_seconds
        return tuple((1.0, 0.0) for _ in texts)


class FailingEmbedder(FakeEmbedder):
    identity = "failing:2"

    def embed(self, texts, *, timeout_seconds=None):
        del texts, timeout_seconds
        raise EmbeddingUnavailable("provider failed")


def make_scope(path: Path):
    store = MemoryStore(
        ScopeWorkspace(path),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence = EvidenceIndex(store.workspace)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    return store, index, evidence


def test_missing_vector_cli_reports_fact_without_pending(
    tmp_path: Path,
    capsys,
) -> None:
    path = tmp_path / "project"
    make_scope(path)

    exit_code = missing_vectors.main(
        [
            str(path),
            "--scope-id",
            "project",
            "--provider-identity",
            "fake:2",
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["status"] == "missing"
    assert payload["counts"]["documents"] == 1


def test_vector_cli_help_scopes_document_vectors_only() -> None:
    missing_help = missing_vectors.build_parser().format_help()
    backfill_help = backfill_vectors.build_parser().format_help()
    missing_help_flat = " ".join(missing_help.split())
    backfill_help_flat = " ".join(backfill_help.split())

    assert "semantic_element" in missing_help_flat
    assert "memory units" in missing_help_flat
    assert "semantic_element" in backfill_help_flat
    assert "evidence-event windows" in backfill_help_flat


def test_retrieval_status_cli_is_structured_and_secret_free(
    tmp_path: Path,
    capsys,
) -> None:
    path = tmp_path / "project"
    make_scope(path)

    exit_code = retrieval_status.main(
        [
            str(path),
            "--scope-id",
            "project",
            "--provider-identity",
            "https://secret.example/v1:key",
            "--json",
        ]
    )

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert exit_code == 0
    assert payload["schema_version"] == 1
    assert payload["status"] == "ok"
    assert payload["counts"]["missing_documents"] == 1
    assert "generation" in payload
    assert payload["errors"] == []
    assert "secret.example" not in output
    assert "api_key" not in output


def test_backfill_documents_uses_fact_diff(tmp_path: Path) -> None:
    path = tmp_path / "project"
    store, index, evidence = make_scope(path)
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=FakeEmbedder(),
    )

    assert semantic.missing_document_hashes()
    assert semantic.backfill_documents(batch_size=1, deadline_seconds=5) == 1
    assert semantic.missing_document_hashes() == ()


def test_backfill_cli_dry_run_does_not_call_provider(
    tmp_path: Path,
    capsys,
) -> None:
    path = tmp_path / "project"
    make_scope(path)

    exit_code = backfill_vectors.main(
        [
            str(path),
            "--scope-id",
            "project",
            "--model",
            "fake",
            "--dimensions",
            "2",
            "--base-url",
            "https://example.invalid/v1",
            "--dry-run",
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["status"] == "dry-run"
    assert payload["counts"]["remaining"] == 1


def test_backfill_report_reconciles_provider_failure_per_record(
    tmp_path: Path,
) -> None:
    path = tmp_path / "project"
    store, index, evidence = make_scope(path)
    store.create_note(
        "notes/two.md",
        "# Two\n\nsecond hidden concept",
        note_id="two",
        now=NOW,
    )
    index.rebuild(store)
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=FailingEmbedder(),
        prebuild_on_write=False,
    )

    result = semantic.backfill_documents_with_report(
        batch_size=1,
        deadline_seconds=5,
    )

    assert result.completed == 0
    assert len(result.failed) == 2
    assert result.deferred == 0


def test_status_cli_emits_structured_busy_failure(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    def busy(*args, **kwargs):
        del args, kwargs
        raise SemanticBusy("status slots busy")

    monkeypatch.setattr(retrieval_status, "build_semantic_index", busy)

    exit_code = retrieval_status.main(
        [
            str(tmp_path),
            "--provider-identity",
            "fake:2",
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["status"] == "busy"
    assert payload["errors"][0]["retryable"] is True


def test_missing_cli_emits_structured_integrity_failure(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    def broken(*args, **kwargs):
        del args, kwargs
        raise RetrievalIntegrityError("broken schema")

    monkeypatch.setattr(missing_vectors, "build_semantic_index", broken)

    exit_code = missing_vectors.main(
        [
            str(tmp_path),
            "--provider-identity",
            "fake:2",
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 3
    assert payload["status"] == "error"
    assert payload["errors"][0]["class"] == "RetrievalIntegrityError"

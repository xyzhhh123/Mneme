from datetime import datetime, timezone
from pathlib import Path

from mneme import (
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalService,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)

ORDER_PAGE = """\
Trajectory: order-1
Goal: Inspect an order
State: 5
URL: http://localhost/admin/sales/order/view/order_id/301/
Thought: The order toolbar is visible.
Action: noop()
Accessibility tree:
RootWebArea '#000000301 / Orders / Operations / Sales / Magento Admin', focused
  navigation 'Global navigation', visible
    link 'Global Home', clickable, visible
  main '', visible
    button 'Send Email', clickable, visible
      StaticText 'Send Email'
    button 'Hold', clickable, visible
      StaticText 'Hold'
    button 'Invoice', clickable, visible
      StaticText 'Invoice'
    button 'Ship', clickable, visible
      StaticText 'Ship'
    button 'Reorder', clickable, visible
      StaticText 'Reorder'
    region 'Incident form section', visible
      LabelText '', clickable, visible
        StaticText 'Configuration item'
      searchbox 'Configuration item', clickable, visible
      LabelText '', clickable, visible
        StaticText 'Legacy asset'
      textbox 'Read only - cannot be modified Legacy asset', clickable, visible
      LabelText '', clickable, visible
        StaticText 'Caller'
      combobox 'Mandatory - must be populated before Submit Caller', clickable, visible, required
      LabelText '', clickable, visible
        StaticText 'Problem statement'
      textbox '\uf1ddProblem statement', clickable, visible, required
"""


def services(tmp_path: Path):
    workspace = ScopeWorkspace(tmp_path / "project")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence_index = EvidenceIndex(workspace)
    return store, index, evidence_index


def test_evidence_index_extracts_atomic_ui_elements(tmp_path: Path) -> None:
    store, _, evidence_index = services(tmp_path)
    store.append_evidence(
        "session-one",
        ORDER_PAGE,
        kind="benchmark_trajectory",
        now=NOW,
    )

    stats = evidence_index.rebuild()
    elements = evidence_index.elements("session-one")

    assert stats.documents == 1
    assert stats.elements == 9
    assert evidence_index.documents("session-one")[0].kind == "benchmark_trajectory"
    ship = next(element for element in elements if element.name == "Ship")
    assert all(element.name != "Global Home" for element in elements)
    assert ship.role == "button"
    assert ship.page_title.startswith("#000000301")
    assert "Send Email" in ship.context
    assert "Reorder" in ship.context
    assert ship.element_order < next(
        element.element_order for element in elements if element.name == "Reorder"
    )

    config = next(
        element for element in elements if element.name == "Configuration item"
    )
    assert config.role == "searchbox"
    assert config.required is False
    assert config.readonly is False

    legacy = next(element for element in elements if element.name == "Legacy asset")
    assert legacy.readonly is True

    caller = next(element for element in elements if element.name == "Caller")
    assert caller.required is True
    problem_statement = next(
        element for element in elements if element.name == "Problem statement"
    )
    assert problem_statement.required is True
    assert evidence_index.elements_for_parent(
        "session:session-one#event-0"
    ) == elements


def test_evidence_search_fuses_atomic_elements_and_raw_events(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    retrieval = RetrievalService(store, index, evidence_index)
    store.append_evidence(
        "session-one",
        ORDER_PAGE,
        kind="benchmark_trajectory",
        now=NOW,
    )
    evidence_index.rebuild()

    results = retrieval.search(
        SearchRequest(
            query="Ship",
            domain=SearchDomain.EVIDENCE,
            limit=10,
            excerpt_chars=800,
        )
    )

    element_hits = [
        hit for hit in results.hits if hit.document_type == "element"
    ]
    ship = next(hit for hit in element_hits if hit.name == "Ship")
    assert ship.parent_source_id == "session:session-one#event-0"
    assert ship.role == "button"
    assert ship.element_order is not None
    assert "Send Email" in ship.excerpt
    assert "Reorder" in ship.excerpt
    assert {route.route for route in ship.routes} == {
        "evidence_event_fts",
        "evidence_element_fts",
    }

    read = retrieval.read_evidence(
        "session-one",
        0,
        ship.content_hash,
        max_chars=1000,
    )
    assert "button 'Ship'" in read.content

    exact = retrieval.read_evidence_element(
        ship.element_id,
        max_chars=1000,
    )
    assert "Ship" in exact.content
    assert exact.source_id == ship.element_id


def test_cjk_evidence_is_indexed_only_when_needed(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    retrieval = RetrievalService(store, index, evidence_index)
    store.append_evidence("session-one", "项目安装依赖", now=NOW)
    evidence_index.rebuild()

    results = retrieval.search(
        SearchRequest(
            query="安装依赖",
            domain=SearchDomain.EVIDENCE,
            limit=5,
            excerpt_chars=100,
        )
    )

    assert len(results.hits) == 1
    assert "安装依赖" in results.hits[0].excerpt

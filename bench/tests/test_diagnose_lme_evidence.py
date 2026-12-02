import pytest

from bench.diagnose_lme_evidence import l_failure_layer, load_label_overrides


@pytest.mark.parametrize(
    ("classification", "expected"),
    [
        ("correct", "correct"),
        ("evidence_in_context_wrong_answer", "reader_failure"),
        ("candidate_trajectory_retrieved", "assembly_loss"),
        ("retrieval_miss", "retrieval_miss"),
        ("no_lexical_gold_evidence", "ambiguous_evidence"),
        ("unknown_diagnostic", "ambiguous_evidence"),
    ],
)
def test_l_failure_layer_mapping(
    classification: str,
    expected: str,
) -> None:
    assert l_failure_layer(classification) == expected


def test_load_label_overrides_validates_and_loads_manual_layers(
    tmp_path,
) -> None:
    path = tmp_path / "labels.json"
    path.write_text(
        """
{
  "questions": {
    "q1": {
      "l_failure_layer": "reader_failure",
      "reason": "Exact evidence is present."
    }
  }
}
""".strip(),
        encoding="utf-8",
    )

    overrides = load_label_overrides(path)

    assert overrides == {
        "q1": {
            "l_failure_layer": "reader_failure",
            "reason": "Exact evidence is present.",
        }
    }

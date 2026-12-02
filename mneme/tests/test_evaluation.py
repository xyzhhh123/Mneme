from mneme.evaluation import MemoryEvaluator


def test_controlled_release_evaluation_passes_without_harm_or_leaks() -> None:
    report = MemoryEvaluator().run()

    assert report.passed
    assert report.baseline.cases == 6
    assert report.baseline.resolved == 3
    assert report.complete.resolved == 6
    assert report.complete.rescue == 3
    assert report.complete.harm == 0
    assert report.complete.stale_hits == 0
    assert report.complete.deleted_leaks == 0
    assert report.complete.scope_leaks == 0
    assert report.complete.tokens > 0

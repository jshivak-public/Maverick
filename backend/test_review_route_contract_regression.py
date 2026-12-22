from __future__ import annotations

from pathlib import Path


def test_review_run_route_uses_bounded_safeid_converter_and_scoped_storage():
    source = (Path(__file__).with_name('review_orchestrator.py')).read_text(encoding='utf-8')

    assert '@review_orchestrator_bp.get("/review/runs/<safeid:review_run_id>")' in source
    assert '/review/runs/<review_run_id>' not in source
    assert '_RUNS[demo_scoped_key(run_id)]' in source
    assert '_RUNS.get(demo_scoped_key(review_run_id))' in source

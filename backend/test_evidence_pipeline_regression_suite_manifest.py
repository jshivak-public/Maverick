from __future__ import annotations

from pathlib import Path

from evidence_pipeline_regression_suite import (
    DETERMINISTIC_CI_NODE_IDS,
    LIVE_INTEGRATION_NODE_IDS,
    PRODUCTION_ORCHESTRATION_NODE_IDS,
)


def _file_from_node_id(node_id: str) -> str:
    return node_id.split("::", 1)[0]


def test_two_layer_manifest_points_only_to_real_behavioral_test_modules():
    backend = Path(__file__).resolve().parent
    assert DETERMINISTIC_CI_NODE_IDS
    assert PRODUCTION_ORCHESTRATION_NODE_IDS
    assert LIVE_INTEGRATION_NODE_IDS == ["test_evidence_to_schematic_live_integration.py"]
    for node_id in [*DETERMINISTIC_CI_NODE_IDS, *PRODUCTION_ORCHESTRATION_NODE_IDS, *LIVE_INTEGRATION_NODE_IDS]:
        path = backend / _file_from_node_id(node_id)
        assert path.is_file(), node_id
        assert path.name.startswith("test_")

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_explicit_graph_keeps_unaffected_nodes_visible_and_unresolved_nodes_noncurrent():
    backend_dir = Path(__file__).parent
    program = r'''
import sys
import types

stub = types.ModuleType("software_workspace")
stub.build_bindings = lambda *args, **kwargs: []
stub.derive_requirements = lambda *args, **kwargs: {}
stub.validate_project = lambda *args, **kwargs: {"ok": True, "errors": [], "warnings": []}
sys.modules["software_workspace"] = stub

from system_revision_sync import build_change_propagation_graph, resolve_change_propagation

architecture = {
    "project_id": "project_explicit_graph",
    "system_model": {
        "project_id": "project_explicit_graph",
        "system_revision_id": "sysrev_14",
        "revision": 14,
        "artifact_manifests": {},
        "artifact_dependency_graph": {"nodes": [], "edges": [], "jobs": []},
        "artifact_dispositions": [],
    },
    "artifact_statuses": {},
}
patch = {
    "id": "change_connector",
    "intent_summary": "Connector requirement changed",
    "operations": [{"op": "update_requirement", "requirement_id": "req_connector", "description": "Connector requirement changed"}],
}
statuses = {
    "requirements": {"status": "current", "source_revision": 14},
    "system_map": {"status": "current", "source_revision": 14},
    "electrical_architecture": {"status": "current", "source_revision": 14},
    "schematic": {"status": "unchanged_requires_acceptance", "source_revision": 12, "reason": "Topology remains valid after bounded review."},
    "virtual_prototype": {"status": "requires_regeneration", "source_revision": 12, "reason": "Connector placement must be regenerated."},
    "firmware_workspace": {"status": "unaffected", "source_revision": 12, "reason": "No firmware dependency changed."},
}
impact = {"affected_artifacts": [{"artifact": "schematic"}, {"artifact": "virtual_prototype"}]}
graph = build_change_propagation_graph(architecture, patch, statuses, new_revision=14, impact_analysis=impact)
nodes = {node.get("artifact_type"): node for node in graph["nodes"] if node.get("artifact_type")}
assert nodes["firmware_workspace"]["affected"] is False
assert nodes["firmware_workspace"]["status"] == "unaffected"
assert any(edge["to"] == "artifact:firmware_workspace" and edge["type"] == "evaluated_unaffected" for edge in graph["edges"])
assert nodes["schematic"]["resolution"] == "pending_acceptance"
assert nodes["virtual_prototype"]["resolution"] == "pending_regeneration"
assert graph["summary"]["complete"] is False
assert graph["summary"]["all_current"] is False

architecture["change_propagation_graph"] = graph
architecture["system_model"]["change_propagation_graph"] = graph
architecture["artifact_statuses"] = statuses
first = resolve_change_propagation(
    architecture,
    node_id="artifact:schematic",
    resolution="accepted_unchanged",
    actor="reviewer",
)
assert first["propagation_summary"]["complete"] is False
second = resolve_change_propagation(
    first["architecture"],
    node_id="artifact:virtual_prototype",
    resolution="unresolved",
    actor="reviewer",
    reason="Mechanical placement needs a physical measurement.",
)
assert second["propagation_summary"]["complete"] is True
assert second["propagation_summary"]["all_current"] is False
assert second["synchronization_status"] == "propagation_complete_with_unresolved"
'''
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout

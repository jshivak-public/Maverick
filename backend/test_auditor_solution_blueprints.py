from __future__ import annotations

import pytest

pytest.importorskip("flask")

from auditor import audit_architecture


def test_every_normalized_blocker_has_a_concrete_solution_blueprint():
    architecture = {
        "components": [
            {
                "id": "motor_driver",
                "label": "Dual brushed motor driver",
                "type": "driver",
                "category": "driver",
                "normalized_category": "driver",
                "capabilities": ["driver", "consumes_power"],
            },
            {
                "id": "smart_actuator",
                "label": "DYNAMIXEL smart servo actuator",
                "type": "actuator",
                "category": "actuator",
                "normalized_category": "actuator",
                "capabilities": ["actuator", "protocol_device", "consumes_power"],
            },
        ],
        "connections": [{
            "id": "invalid_output",
            "from": "motor_driver",
            "to": "smart_actuator",
            "kind": "power",
            "classification": "positive_power",
            "compatibility_status": "unverified",
        }],
    }
    audit = audit_architecture(architecture, design_revision=1)
    blockers = [item for item in audit["issues"] if item["severity"] == "structural_blockers"]
    assert blockers
    for issue in blockers:
        solution = issue.get("solution") or {}
        assert solution.get("recommended")
        assert solution.get("options")
        assert all(option.get("label") and option.get("summary") for option in solution["options"])

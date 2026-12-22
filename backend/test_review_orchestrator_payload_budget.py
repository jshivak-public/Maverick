from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from review_orchestrator import _compact_architecture


def test_independent_reviewer_payload_drops_derived_interface_bloat():
    architecture = {
        "title": "payload budget",
        "components": [
            {
                "id": f"c{index}",
                "label": f"component {index}",
                "typed_interfaces": [
                    {
                        "id": f"c{index}_pin_{pin}",
                        "name": f"PIN_{pin}",
                        "pin": f"P{pin}",
                        "interface_kind": "data",
                        "interface_role": "bidirectional data",
                        "direction": "bidirectional",
                        "protocol": "i2c",
                        "voltage_domain": {"nominal_v": 3.3},
                        "signal_roles": ["sda"],
                        "evidence": "x" * 4000,
                        "repair_history": ["x" * 4000],
                    }
                    for pin in range(16)
                ],
            }
            for index in range(26)
        ],
        "connections": [],
    }

    compact = _compact_architecture(architecture)
    payload = json.dumps(compact, separators=(",", ":"), default=str)

    assert len(payload) < 120000
    for component in compact["components"]:
        for interface in component.get("typed_interfaces") or []:
            assert "evidence" not in interface
            assert "repair_history" not in interface

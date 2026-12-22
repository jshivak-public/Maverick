from copy import deepcopy

import pytest

pytest.importorskip("flask")

from architecture import service
from auditor import audit_architecture


def _blocker_ids(items):
    return sorted(
        str(item.get("rule_id") or item.get("code") or item.get("id") or "")
        + "::"
        + str(item.get("subject_id") or "architecture")
        for item in (items or [])
        if isinstance(item, dict)
        and (item.get("blocking") or "structural" in str(item.get("severity") or ""))
    )


def test_auditor_and_generation_share_deterministic_preprocessing_and_blockers():
    architecture = {
        "title": "Shared authority fixture",
        "synthesis_mode": "model_authored",
        "topology_author": "maverick_generation_model",
        "components": [
            {"id": "battery", "label": "Battery", "type": "Power Source", "pins": ["VBAT", "GND"]},
            {"id": "controller", "label": "Controller", "type": "Controller", "pins": ["VIN", "GND", "TX"]},
            {"id": "receiver", "label": "Receiver", "type": "Communication", "role": "UART receiver", "pins": ["VCC", "GND", "RX"]},
        ],
        "connections": [
            {"id": "battery_controller", "from": "battery", "to": "controller", "from_pin": "VBAT", "to_pin": "VIN", "wire_kind": "power", "label": "VBAT"},
            {"id": "battery_controller_return", "from": "battery", "to": "controller", "from_pin": "GND", "to_pin": "GND", "wire_kind": "power", "label": "GND"},
            {"id": "controller_receiver", "from": "controller", "to": "receiver", "from_pin": "TX", "to_pin": "RX", "wire_kind": "data", "interface": "uart", "label": "UART TX"},
        ],
        "materials": [],
        "workflow_steps": [],
        "validation_requirements": [],
    }

    production, production_blockers = service.validate_and_gate_architecture(
        {"mode": "architecture", "architecture": deepcopy(architecture)},
        messages=[{"role": "user", "content": "Build the fixture."}],
    )
    audit = audit_architecture(deepcopy(architecture), design_revision=1)

    assert _blocker_ids(production_blockers) == _blocker_ids(audit.get("issues"))
    assert sorted(str(item.get("id")) for item in production["architecture"].get("connections", [])) == sorted(
        str(item.get("id")) for item in audit["architecture"].get("connections", [])
    )

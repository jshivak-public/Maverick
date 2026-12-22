"""Regression tests for prompt fidelity and post-gate candidate quality."""

from architecture import service
from architecture.quality_gate import evaluate_candidate_quality


def _envelope(architecture, message="test"):
    return {"mode": "architecture", "message": message, "questions": [], "architecture": architecture}


def _codes(report):
    return {item.get("code") for item in report.get("failures") or []}


def test_bluetooth_usb_c_charging_prompt_rejects_wired_usb_powered_speaker():
    result = _envelope({
        "title": "Wired mono amplified speaker",
        "summary": "A 3.5 mm source feeds a PAM8403 and one speaker from a 5 V micro-USB wall supply.",
        "materials": [
            {"id": "amp", "name": "PAM8403", "exact_part": "PAM8403 amplifier"},
            {"id": "speaker", "name": "speaker", "exact_part": "4 ohm speaker"},
        ],
        "components": [
            {"id": "source", "label": "3.5 mm source", "type": "External Interface"},
            {"id": "amp", "label": "PAM8403", "type": "Driver"},
            {"id": "speaker", "label": "Speaker", "type": "Actuator"},
        ],
        "connections": [
            {"id": "audio", "from": "source", "to": "amp", "label": "analog audio", "wire_kind": "data"},
            {"id": "out", "from": "amp", "to": "speaker", "label": "speaker output", "wire_kind": "signal"},
        ],
        "workflow_steps": [{"order": 1, "title": "Build", "connections_to_make": ["audio", "out"]}],
    })
    report = evaluate_candidate_quality(
        result,
        "make me a bluetooth speaker that is charged with usbc",
    )
    codes = _codes(report)
    assert "QUALITY.PROMPT_BLUETOOTH_MISSING" in codes
    assert "QUALITY.PROMPT_USB_C_MISSING" in codes
    assert "QUALITY.PROMPT_CHARGING_PATH_MISSING" in codes
    assert report["complete"] is False
    assert report["retry_recommended"] is True


def test_bluetooth_usb_c_charging_prompt_accepts_required_chain():
    result = _envelope({
        "title": "USB-C rechargeable Bluetooth speaker",
        "summary": "USB-C charger and protected Li-ion battery power a Bluetooth receiver, amplifier, and speaker.",
        "materials": [
            {"id": "charger", "name": "USB-C charger", "exact_part": "Adafruit BQ24074 USB-C charger"},
            {"id": "battery", "name": "Li-ion battery", "exact_part": "18650 protected cell"},
            {"id": "receiver", "name": "Bluetooth receiver", "exact_part": "MH-M18 Bluetooth receiver"},
            {"id": "amp", "name": "amplifier", "exact_part": "PAM8403 amplifier"},
            {"id": "speaker", "name": "speaker", "exact_part": "4 ohm speaker"},
        ],
        "components": [
            {"id": "charger", "label": "USB-C charger", "type": "Power Distribution", "capabilities": ["battery_charger"]},
            {"id": "battery", "label": "Li-ion battery", "type": "Power Source", "capabilities": ["provides_power"]},
            {"id": "receiver", "label": "Bluetooth receiver", "type": "Communication"},
            {"id": "amp", "label": "PAM8403 amplifier", "type": "Driver", "capabilities": ["driver"]},
            {"id": "speaker", "label": "Speaker", "type": "Actuator", "capabilities": ["actuator"]},
        ],
        "connections": [
            {"id": "charge", "from": "charger", "to": "battery", "label": "battery charging", "wire_kind": "power"},
            {"id": "audio", "from": "receiver", "to": "amp", "label": "Bluetooth analog audio", "wire_kind": "data"},
            {"id": "out", "from": "amp", "to": "speaker", "label": "speaker output", "wire_kind": "signal"},
        ],
        "workflow_steps": [{"order": 1, "title": "Build", "connections_to_make": ["charge", "audio", "out"]}],
    })
    report = evaluate_candidate_quality(
        result,
        "make me a bluetooth speaker that is charged with usbc",
    )
    assert not (_codes(report) & {
        "QUALITY.PROMPT_BLUETOOTH_MISSING",
        "QUALITY.PROMPT_USB_C_MISSING",
        "QUALITY.PROMPT_CHARGING_PATH_MISSING",
    })


def test_post_gate_unresolved_bom_choice_recommends_quality_retry():
    result = _envelope({
        "title": "CAN logger",
        "summary": "ESP32 CAN logger with microSD storage.",
        "materials": [
            {
                "id": "sd_breakout", "name": "microSD breakout", "category": "Storage",
                "quantity": 1, "required": True,
                "exact_part": "Adafruit 4682 or SparkFun DEV-13743 microSD breakout",
                "why": "Stores logs", "notes": "Use 3.3 V",
            },
            {
                "id": "controller", "name": "ESP32", "category": "Controller",
                "quantity": 1, "required": True, "exact_part": "ESP32 DevKitC V4",
                "why": "Controller", "notes": "3.3 V",
            },
        ],
        "components": [
            {"id": "controller", "label": "ESP32", "type": "Controller", "part_id": "controller"},
            {"id": "storage", "label": "microSD", "type": "Storage", "part_id": "sd_breakout"},
        ],
        "connections": [
            {"id": "spi", "from": "controller", "to": "storage", "label": "SPI SCK MOSI MISO CS", "wire_kind": "data"},
        ],
        "workflow_steps": [{"order": 1, "title": "Wire", "component_ids": ["controller", "storage"], "material_ids": ["controller", "sd_breakout"], "connections_to_make": ["spi"]}],
        "validation_requirements": [],
    })
    report = service.evaluate_quality_with_final_gate_preview(
        service.normalize_architecture_response(result),
        [],
        [{"role": "user", "content": "build me a CAN bus data logger for a car"}],
    )
    assert report["retry_recommended"] is True
    assert report["metrics"]["post_gate_structural_blocker_count"] >= 1
    assert any("Unresolved BOM choice" in item for item in report["retryable_validation_issues"])


def test_candidate_rank_prefers_fewer_post_gate_blockers():
    first_report = {
        "complete": True, "failures": [], "score": 100,
        "metrics": {"edge_kind_counts": {"signal": 2}, "structural_blocker_count": 1},
    }
    second_report = {
        "complete": True, "failures": [], "score": 96,
        "metrics": {"edge_kind_counts": {"signal": 2}, "structural_blocker_count": 0},
    }
    first = {"architecture": {"title": "blocked"}}
    second = {"architecture": {"title": "clean"}}
    selected, _, _, name = service.select_better_architecture_candidate(
        first, [], first_report, second, [], second_report,
    )
    assert selected is second
    assert name == "retry"


def test_repeated_exact_part_instances_are_not_duplicate_label_warning():
    architecture = {
        "materials": [{"id": "motor", "name": "motor", "quantity": 4}],
        "components": [
            {"id": f"motor_{index}", "label": "EMAX 2207 motor", "part_id": "motor", "quantity": 1}
            for index in range(1, 5)
        ],
        "connections": [],
    }
    issues = service.validate_graph_cardinality_generic(architecture)
    assert not any("Duplicate visual component label" in str(item) for item in issues)


def test_passive_up_to_voltage_is_rating_not_operating_domain():
    result = _envelope({
        "materials": [
            {"id": "battery", "name": "2S battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "2S LiPo", "why": "power", "notes": "8.4 V max"},
            {"id": "fuse", "name": "3 A fuse", "category": "Passive", "quantity": 1, "required": True, "exact_part": "3A fuse", "why": "protection", "notes": "up to 32 V DC"},
            {"id": "load", "name": "regulator", "category": "Regulator", "quantity": 1, "required": True, "exact_part": "5V regulator", "why": "logic power", "notes": "2.7-11.8 V input"},
        ],
        "components": [
            {"id": "battery", "label": "2S battery", "type": "Power Source", "part_id": "battery", "voltage": "7.4 V nominal, 8.4 V maximum", "interfaces": ["positive", "ground"], "pins": ["+", "-"]},
            {"id": "fuse", "label": "3 A fuse", "type": "Passive", "part_id": "fuse", "voltage": "Up to 32 V DC fuse application", "interfaces": ["in", "out"], "pins": ["A", "B"]},
            {"id": "load", "label": "5 V regulator", "type": "Regulator", "part_id": "load", "voltage": "VIN 2.7-11.8 V; VOUT 5 V", "interfaces": ["VIN", "GND", "VOUT"], "pins": ["VIN", "GND", "VOUT"]},
        ],
        "connections": [
            {"id": "p1", "from": "battery", "to": "fuse", "label": "VBAT", "wire_kind": "power", "from_pin": "+", "to_pin": "A"},
            {"id": "p2", "from": "fuse", "to": "load", "label": "VBAT_FUSED", "wire_kind": "power", "from_pin": "B", "to_pin": "VIN"},
            {"id": "g", "from": "battery", "to": "load", "label": "GND", "wire_kind": "power", "from_pin": "-", "to_pin": "GND"},
        ],
        "workflow_steps": [{"order": 1, "title": "Wire", "connections_to_make": ["p1", "p2", "g"]}],
        "validation_requirements": [],
    })
    normalized = service.normalize_architecture_response(result)
    gated = service.apply_design_gate(normalized, [], messages=[{"role": "user", "content": "build me a robot"}])
    issues = (gated.get("architecture") or {}).get("verification_items") or []
    messages = [item.get("message", "") if isinstance(item, dict) else str(item) for item in issues]
    assert not any("32.0" in message and "voltage domains" in message for message in messages)

from __future__ import annotations

from electrical_design.recovery import progressive_realization_work_queue
from electrical_design.support_synthesis import synthesize_circuit_blocks
from test_semantic_netlist_authority import _intent, _part, _revision, _role, _terminal


def _i2c_revision() -> tuple[dict, list[dict]]:
    terminals = [
        _terminal("mcu", "pt:mcu:sda", "1", "SDA", direction="bidirectional", functions=["I2C_SDA"]),
        _terminal("sensor", "pt:sensor:sda", "2", "SDA", direction="bidirectional", functions=["I2C_SDA"]),
        _terminal("mcu", "pt:mcu:scl", "3", "SCL", direction="output", functions=["I2C_SCL"]),
        _terminal("sensor", "pt:sensor:scl", "4", "SCL", direction="input", functions=["I2C_SCL"]),
    ]
    intents = [
        _intent(
            "i2c_sda",
            "mcu",
            "SDA",
            "pt:mcu:sda",
            "sensor",
            "SDA",
            "pt:sensor:sda",
            protocol="I2C",
            source_direction="bidirectional",
            target_direction="bidirectional",
        ),
        _intent(
            "i2c_scl",
            "mcu",
            "SCL",
            "pt:mcu:scl",
            "sensor",
            "SCL",
            "pt:sensor:scl",
            protocol="I2C",
            source_direction="output",
            target_direction="input",
        ),
    ]
    revision = _revision(
        parts=[_part("mcu"), _part("sensor")],
        roles=[_role("mcu", "bare_ic"), _role("sensor", "bare_ic")],
        terminals=terminals,
        intents=intents,
    )
    revision["support_ready"] = False
    revision["wiring_ready"] = True
    components = [
        {"id": "mcu", "type": "microcontroller", "implementation_class": "bare_ic"},
        {"id": "sensor", "type": "sensor", "implementation_class": "bare_ic"},
    ]
    return revision, components


def test_provisional_i2c_support_has_terminal_verification_disposition_and_is_not_resynthesized():
    revision, components = _i2c_revision()
    result = synthesize_circuit_blocks(revision, components=components)

    assert result["support_synthesis_status"] == "support_provisional"
    provisional = [
        item for item in result["support_obligations"]
        if item.get("status") == "provisional"
    ]
    assert provisional
    assert all(item.get("resolution_dispositions") == ["explicit_verification_requirement"] for item in provisional)
    assert all(item.get("terminal_resolution") is True for item in provisional)
    assert all(item.get("retryable") is False for item in provisional)

    summary = result["support_synthesis_summary"]
    assert summary["verification_required_obligation_ids"]
    assert summary["retryable_obligation_ids"] == []
    assert summary["user_decision_obligation_ids"] == []

    queue = progressive_realization_work_queue(result)
    assert [item["action"] for item in queue] == ["waiting_for_user_decision"]
    assert queue[0]["stage"] == "SUPPORT_SYNTHESIS"
    assert queue[0]["verification_required_component_ids"] == ["mcu", "sensor"]

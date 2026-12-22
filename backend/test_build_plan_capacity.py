from architecture.service import ARCHITECTURE_OUTPUT_LIMITS, derive_integration_workflow


def test_derived_build_plan_can_exceed_five_real_steps():
    components = [
        {"id": "controller", "label": "Controller", "type": "controller", "part_id": "m1"},
        {"id": "sensor", "label": "Sensor", "type": "sensor", "part_id": "m2"},
        {"id": "battery", "label": "Battery", "type": "power_source", "part_id": "m3"},
        {"id": "driver", "label": "Driver", "type": "driver", "part_id": "m4"},
        {"id": "motor", "label": "Motor", "type": "actuator", "part_id": "m5"},
        {"id": "radio", "label": "Radio", "type": "communication", "part_id": "m6"},
        {"id": "frame", "label": "Frame", "type": "mechanical_structure", "part_id": "m7"},
        {"id": "support", "label": "Support", "type": "support", "part_id": "m8"},
    ]
    materials = [{"id": f"m{index}"} for index in range(1, 9)]

    steps = derive_integration_workflow(components, [], materials)

    assert len(steps) > 5
    assert all(step.get("title") != "Macro View" for step in steps)


def test_generation_contract_allows_up_to_twelve_build_steps():
    assert "never exceed 12" in ARCHITECTURE_OUTPUT_LIMITS
    assert "Max 5 workflow_steps" not in ARCHITECTURE_OUTPUT_LIMITS

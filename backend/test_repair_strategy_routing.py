from architecture.repair_guard import (
    canonical_root_cause_set,
    closure_fixed_point,
    partition_findings_by_strategy,
    route_repair_strategy,
)


def _finding(code, **overrides):
    return {
        "rule_id": code,
        "severity": "structural_blocker",
        "blocking": True,
        "subject_id": overrides.pop("subject_id", "transport"),
        **overrides,
    }


def test_repair_routing_partitions_findings_without_sending_every_blocker_to_the_llm():
    findings = [
        _finding("POWER.MISSING_RETURN"),
        _finding("DRIVER.MISSING_OUTPUT", repair_strategy="constrained_llm"),
        _finding("TRANSPORT.INCOMPLETE_TOPOLOGY"),
        _finding("INTENT.MATERIALLY_CONSEQUENTIAL_AMBIGUITY"),
        _finding("COMPILER.UNRELATED_FUNCTION_PRESENT"),
        _finding("EVIDENCE.DATASHEET_REQUIRED", repair_strategy="not_repairable"),
    ]

    expected = [
        "deterministic",
        "constrained_llm",
        "topology_regeneration",
        "requires_user_decision",
        "compiler_defect",
        "not_repairable",
    ]
    assert [route_repair_strategy(item) for item in findings] == expected
    partitions = partition_findings_by_strategy(findings)
    assert {key: len(value) for key, value in partitions.items()} == {
        "deterministic": 1,
        "constrained_llm": 1,
        "topology_regeneration": 1,
        "requires_user_decision": 1,
        "compiler_defect": 1,
        "not_repairable": 1,
    }


def test_can_symptoms_collapse_to_one_transport_root_cause():
    findings = [
        _finding("CAN.MISSING_CANH", subject_id="host_transceiver"),
        _finding("CAN.MISSING_CANL", subject_id="mcu_transceiver"),
        _finding("CAN.MISSING_TERMINATION", subject_id="bus_termination"),
    ]
    assert canonical_root_cause_set(findings) == {"incomplete_transport:interprocessor_transport"}


def test_fixed_point_requires_both_unchanged_graph_hash_and_root_set():
    roots = {"incomplete_transport:interprocessor_transport"}
    assert closure_fixed_point("abc", roots, "abc", roots) is True
    assert closure_fixed_point("abc", roots, "def", roots) is False
    assert closure_fixed_point("abc", roots, "abc", {"driver_load_path:motor"}) is False
    assert closure_fixed_point(None, roots, "abc", roots) is False

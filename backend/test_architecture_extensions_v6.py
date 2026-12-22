from __future__ import annotations

from architecture_benchmark.manifest import build_manifest
from architecture_benchmark.reference_architecture import build_reference_architecture
from architecture.multidisciplinary_rules import validate_multidisciplinary_architecture
from domain._utils import as_list
from domain.system_model import migrate_architecture_to_system_model


def test_as_list_preserves_generator_values_instead_of_stringifying_generator():
    assert as_list(value for value in ["a", "b", "c"]) == ["a", "b", "c"]


def test_power_output_and_return_domains_share_a_real_power_stage_source():
    case = build_manifest()[0]
    model, _ = migrate_architecture_to_system_model(build_reference_architecture(case, include_extensions=True))
    domains = {item["id"]: item for item in model["power_domains"]}
    assert domains["power_load_output"]["source_component_ids"] == ["driver"]
    assert domains["power_load_return"]["source_component_ids"] == ["driver"]
    assert domains["power_load_output"]["return_reference"] == "controlled_load_return"


def test_explicit_protocol_family_suppresses_duplicate_can_network_obligation():
    case = next(case for case in build_manifest() if case["protocol"] == "can_fd")
    model, _ = migrate_architecture_to_system_model(build_reference_architecture(case, include_extensions=True))
    can_networks = [item for item in model["networks"] if str(item["protocol"]).lower().startswith("can")]
    assert len(can_networks) == 1
    assert can_networks[0]["termination"]


def test_safety_critical_context_has_complete_detection_logic_actuation_chain():
    case = next(case for case in build_manifest() if case["context"] == "automotive")
    model, _ = migrate_architecture_to_system_model(build_reference_architecture(case, include_extensions=True))
    assert model["safety_functions"]
    safety = model["safety_functions"][0]
    assert safety["detection_component_ids"]
    assert safety["logic_component_ids"]
    assert safety["actuation_component_ids"]
    issues = validate_multidisciplinary_architecture(model, context=case)
    assert not [issue for issue in issues if issue["code"].startswith("SAFETY.") and issue["blocking"]]

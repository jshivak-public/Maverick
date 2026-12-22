from __future__ import annotations

import pytest

from electrical_design.implementation_proof import evaluate_component_proof, build_implementation_proof
from electrical_design.proof_work_queue import build_proof_work_queue, EXTRACT_RATINGS
from hardware_knowledge.adapters import evidence_document_to_legacy, part_identity_to_legacy
from hardware_knowledge.facts import fact_claim_to_dict
from hardware_knowledge.models import (
    EvidenceDocument,
    FactClaim,
    FactMethod,
    FactPredicate,
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
    SourceAuthority,
)
from hardware_knowledge.proof_contracts import (
    ComponentProofClass,
    PROOF_CONTRACTS,
    ProofGate,
    classify_component,
    proof_contract_for,
)


def _identity(mode: IdentityMode, *, family="", variant=None, identifier="") -> PartIdentity:
    kwargs = {
        "mode": mode,
        "manufacturer": "Example Components",
        "canonical_manufacturer": "Example Components",
        "binding_status": IdentityBindingStatus.EXACT_BOUND,
        "authority": (
            IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
            if mode is IdentityMode.FAMILY_VARIANT
            else IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE
        ),
        "identity_evidence_refs": ("doc-main",),
        "display_name": family or identifier,
    }
    if mode is IdentityMode.EXACT_MPN:
        kwargs["mpn"] = identifier
    elif mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
        kwargs["manufacturer_product_number"] = identifier
    elif mode is IdentityMode.FAMILY_VARIANT:
        kwargs["product_family"] = family
        kwargs["variant_attributes"] = variant or {"variant": "A"}
    elif mode is IdentityMode.ORDERING_TABLE:
        kwargs["product_family"] = family or "Supervisor Family"
        kwargs["ordering_code"] = identifier
    elif mode is IdentityMode.CATALOG_SKU:
        kwargs["catalog_sku"] = identifier
    return PartIdentity(**kwargs)


def _record(
    component_id: str,
    taxonomy: str,
    identity: PartIdentity,
    facts: list[tuple[str, object, str]],
    *,
    binding="exact_product",
    hard_constraints=None,
    implementation_level="external_device",
    source_authority=SourceAuthority.MANUFACTURER,
    extraction_method=FactMethod.DETERMINISTIC_EXTRACTION,
):
    doc = EvidenceDocument(
        document_id="doc-main",
        source_id="source-main",
        content_hash="a" * 64,
        locator="https://example.invalid/device.pdf",
        source_url="https://example.invalid/device.pdf",
        source_authority=source_authority,
        manufacturer="Example Components",
        source_type="manufacturer_datasheet",
        raw_storage_reference="maverick-evidence://sha256/" + "a" * 64,
        parser_version="test-v1",
        source_attempt_id="attempt-main",
    )
    evidence_record = evidence_document_to_legacy(doc, base={
        "authority": source_authority.value.casefold(),
        "identity_binding": binding,
        "verified_domain": source_authority is SourceAuthority.MANUFACTURER,
        "document_authorship_verified": source_authority is SourceAuthority.MANUFACTURER,
    })
    record = {
        "component_id": component_id,
        "taxonomy": taxonomy,
        "implementation_level": implementation_level,
        **part_identity_to_legacy(identity),
        "evidence_records": [evidence_record],
        "fact_claims": [],
        "component_requirement": {
            "requirement_id": f"req-{component_id}",
            "component_id": component_id,
            "role": taxonomy,
            "taxonomy": taxonomy,
            "quantity": 1,
            "hard_constraints": hard_constraints or [],
            "soft_constraints": [],
            "required_proof": [],
            "preferred_candidates": [],
            "selection_policy": "REQUIREMENT_ONLY",
        },
    }
    for index, (predicate, value, unit) in enumerate(facts):
        claim = FactClaim(
            fact_id=f"fact-{index}-{predicate}",
            subject_id=component_id,
            predicate=predicate,
            value=value,
            unit=unit,
            evidence_document_id=doc.document_id,
            source_authority=source_authority,
            extraction_method=extraction_method,
            confidence=0.95,
            timestamp="2026-08-27T00:00:00Z",
            version="test-v1",
        )
        record["fact_claims"].append(fact_claim_to_dict(claim))
    return record


def _status(proof, gate):
    return proof["gates"][gate.value]["status"]


def test_registry_contains_all_requested_component_classes():
    requested = {
        "MCU", "IC", "REGULATOR", "SENSOR", "BATTERY", "MOTOR", "ESC",
        "PREBUILT_MODULE", "RADIO_MODULE", "CONNECTOR", "PASSIVE",
        "PROTECTION_DEVICE", "DISPLAY", "CAMERA", "OTHER_EXTERNAL_DEVICE",
    }
    assert {item.value for item in PROOF_CONTRACTS} == requested


def test_family_variant_motor_is_exact_without_traditional_mpn():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="V22 Family", variant={"kv": 2550})
    record = _record("motor", "brushless_dc_motor", identity, [
        (FactPredicate.MOTOR_KV.value, 2550, "KV"),
        (FactPredicate.RATED_SERIES_CELLS.value, [3, 4], "cells"),
        (FactPredicate.PEAK_CURRENT_A.value, 38, "A"),
    ], binding="product_family_variant")
    proof = evaluate_component_proof(record)
    assert record.get("mpn") in (None, "")
    assert proof["component_proof_class"] == "MOTOR"
    assert proof["identity_mode"] == "FAMILY_VARIANT"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"
    assert proof["complete"] is True


def test_numeric_manufacturer_product_number_esc_passes_without_mpn():
    identity = _identity(IdentityMode.MANUFACTURER_PRODUCT_NUMBER, identifier="30902063")
    record = _record("esc", "electronic_speed_controller", identity, [
        (FactPredicate.RATED_SERIES_CELLS.value, [3, 6], "cells"),
        (FactPredicate.CONTINUOUS_CURRENT_A.value, 60, "A"),
        (FactPredicate.CHANNEL_COUNT.value, 4, "channels"),
        (FactPredicate.PROTOCOL_COMPATIBILITY.value, "DShot", ""),
    ])
    proof = evaluate_component_proof(record)
    assert record["manufacturer_product_number"] == "30902063"
    assert record.get("mpn") in (None, "")
    assert proof["component_proof_class"] == "ESC"
    assert _status(proof, ProofGate.SCHEMATIC_CONTRACT_READY) == "PASS"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"
    assert _status(proof, ProofGate.PHYSICAL_TERMINALS_READY) == "UNKNOWN"


def test_ordering_table_supervisor_is_valid_ic_identity():
    identity = _identity(IdentityMode.ORDERING_TABLE, family="Voltage Supervisor", identifier="SUP-42A")
    record = _record("supervisor", "voltage_supervisor", identity, [
        (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, 1.6, "V"),
        (FactPredicate.SUPPLY_VOLTAGE_MAX_V.value, 5.5, "V"),
        (FactPredicate.PACKAGE.value, "SOT-23-5", ""),
    ], implementation_level="bare_ic")
    proof = evaluate_component_proof(record)
    assert classify_component(record) is ComponentProofClass.IC
    assert "ORDERING_TABLE" in proof["accepted_identity_modes"]
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"


def test_exact_mpn_mcu_uses_supply_package_and_required_digital_interfaces():
    identity = _identity(IdentityMode.EXACT_MPN, identifier="MCU-1234-QFP")
    record = _record("mcu", "microcontroller", identity, [
        (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, 1.8, "V"),
        (FactPredicate.SUPPLY_VOLTAGE_MAX_V.value, 3.6, "V"),
        (FactPredicate.PACKAGE.value, "LQFP64", ""),
        (FactPredicate.UART_SUPPORTED.value, True, ""),
        (FactPredicate.SPI_SUPPORTED.value, True, ""),
        (FactPredicate.PIN_FUNCTION.value, {"pin": "1", "function": "VDD"}, ""),
    ], implementation_level="bare_ic", hard_constraints=[{
        "constraint_id": "required-buses",
        "field": "interfaces",
        "operator": "CONTAINS",
        "expected": ["UART", "SPI"],
    }])
    proof = evaluate_component_proof(record)
    assert proof["component_proof_class"] == "MCU"
    assert proof["identity_mode"] == "EXACT_MPN"
    assert proof["check_statuses"]["constraint:required-buses"] == "PASS"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"
    assert _status(proof, ProofGate.PHYSICAL_TERMINALS_READY) == "PASS"


def test_mcu_family_variant_is_insufficient_not_authoritative_failure():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="MCU Family", variant={"flash_kb": 512})
    record = _record("mcu", "microcontroller", identity, [
        (FactPredicate.SUPPLY_VOLTAGE_MIN_V.value, 1.8, "V"),
        (FactPredicate.SUPPLY_VOLTAGE_MAX_V.value, 3.6, "V"),
        (FactPredicate.PACKAGE.value, "LQFP64", ""),
    ], binding="product_family_variant", implementation_level="bare_ic")
    proof = evaluate_component_proof(record)
    assert proof["check_statuses"]["identity:exact_identity"] == "UNKNOWN"
    assert _status(proof, ProofGate.IDENTITY_READY) == "UNKNOWN"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "UNKNOWN"


def test_missing_motor_current_is_unknown_and_targets_rating_extraction():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="Motor Family", variant={"kv": 2450})
    record = _record("motor", "brushless_dc_motor", identity, [
        (FactPredicate.MOTOR_KV.value, 2450, "KV"),
        (FactPredicate.RATED_SERIES_CELLS.value, 4, "cells"),
    ], binding="product_family_variant")
    proof = evaluate_component_proof(record)
    assert proof["status"] == "UNKNOWN"
    assert FactPredicate.PEAK_CURRENT_A.value in proof["missing_fact_predicates"]
    record["implementation_proof"] = proof
    queue = build_proof_work_queue({"id": "motor", "taxonomy": "brushless_dc_motor", "component_requirement": record["component_requirement"]}, record, include_downstream=False)
    assert queue
    assert queue[0]["task_type"] == EXTRACT_RATINGS
    assert any(item in queue[0].get("requested_fact_predicates", []) for item in ("peak_current_a", "continuous_current_a"))


def test_authoritative_motor_kv_contradiction_is_fail():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="Motor Family", variant={"kv": 2800})
    record = _record("motor", "brushless_dc_motor", identity, [
        (FactPredicate.MOTOR_KV.value, 2800, "KV"),
        (FactPredicate.RATED_SERIES_CELLS.value, 4, "cells"),
        (FactPredicate.PEAK_CURRENT_A.value, 40, "A"),
    ], binding="product_family_variant", hard_constraints=[{
        "constraint_id": "kv-max",
        "field": "motor_kv",
        "operator": "LTE",
        "expected": 2700,
        "unit": "KV",
    }])
    proof = evaluate_component_proof(record)
    assert proof["check_statuses"]["constraint:kv-max"] == "FAIL"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "FAIL"
    assert proof["complete"] is False


def test_timeout_without_fact_is_unknown_not_fail():
    identity = _identity(IdentityMode.MANUFACTURER_PRODUCT_NUMBER, identifier="ESC-100")
    record = {
        "component_id": "esc",
        "taxonomy": "electronic_speed_controller",
        "implementation_level": "external_device",
        **part_identity_to_legacy(identity),
        "proof_semantics_version": "component_contract_v1",
        "source_attempts": [{"attempt_id": "a", "status": "TIMEOUT"}],
    }
    proof = evaluate_component_proof(record)
    assert proof["status"] == "UNKNOWN"
    assert not proof["failed"]


def test_model_source_fact_cannot_create_pass():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="Motor Family", variant={"kv": 2500})
    record = _record("motor", "brushless_dc_motor", identity, [
        (FactPredicate.MOTOR_KV.value, 2500, "KV"),
        (FactPredicate.RATED_SERIES_CELLS.value, 4, "cells"),
        (FactPredicate.PEAK_CURRENT_A.value, 35, "A"),
    ], binding="product_family_variant", source_authority=SourceAuthority.MODEL, extraction_method=FactMethod.LLM_EXTRACTION)
    proof = evaluate_component_proof(record)
    assert proof["authoritative_fact_count"] == 0
    assert proof["status"] == "UNKNOWN"


def test_llm_extraction_from_manufacturer_document_is_evaluated_by_deterministic_rule():
    identity = _identity(IdentityMode.FAMILY_VARIANT, family="Motor Family", variant={"kv": 2500})
    record = _record("motor", "brushless_dc_motor", identity, [
        (FactPredicate.MOTOR_KV.value, 2500, "KV"),
        (FactPredicate.RATED_SERIES_CELLS.value, 4, "cells"),
        (FactPredicate.PEAK_CURRENT_A.value, 35, "A"),
    ], binding="product_family_variant", extraction_method=FactMethod.LLM_EXTRACTION)
    proof = evaluate_component_proof(record)
    assert proof["status"] == "PASS"
    assert proof["proof_results"]
    assert all(item["evaluation_method"] == "DETERMINISTIC_RULE" for item in proof["proof_results"])


def test_esc_and_mcu_do_not_share_universal_fact_contract():
    esc = proof_contract_for(ComponentProofClass.ESC)
    mcu = proof_contract_for(ComponentProofClass.MCU)
    assert {item.requirement_id for item in esc.required_engineering_facts} != {item.requirement_id for item in mcu.required_engineering_facts}
    assert "EXACT_MPN" in {item.value for item in mcu.accepted_identity_modes}
    assert IdentityMode.FAMILY_VARIANT not in mcu.accepted_identity_modes


def test_battery_contract_requires_battery_specific_facts():
    identity = _identity(IdentityMode.MANUFACTURER_PRODUCT_NUMBER, identifier="BAT-4S-2200")
    record = _record("battery", "battery", identity, [
        (FactPredicate.BATTERY_CHEMISTRY.value, "LiPo", ""),
        (FactPredicate.RATED_SERIES_CELLS.value, 4, "cells"),
        (FactPredicate.CAPACITY_MAH.value, 2200, "mAh"),
        (FactPredicate.DISCHARGE_C.value, 75, "C"),
    ])
    proof = evaluate_component_proof(record)
    assert proof["component_proof_class"] == "BATTERY"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"
    assert _status(proof, ProofGate.PHYSICAL_TERMINALS_READY) == "UNKNOWN"


def test_connector_bom_can_be_identity_ready_while_physical_terminals_are_unknown():
    identity = _identity(IdentityMode.EXACT_MPN, identifier="CONN-01")
    record = _record("connector", "connector", identity, [], implementation_level="connector")
    proof = evaluate_component_proof(record)
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "PASS"
    assert _status(proof, ProofGate.PHYSICAL_TERMINALS_READY) == "UNKNOWN"


def test_passive_bom_requires_package_fact():
    identity = _identity(IdentityMode.EXACT_MPN, identifier="R-100")
    record = _record("r1", "resistor", identity, [], implementation_level="discrete_component")
    proof = evaluate_component_proof(record)
    assert proof["component_proof_class"] == "PASSIVE"
    assert _status(proof, ProofGate.BOM_VERIFICATION_READY) == "UNKNOWN"
    record = _record("r1", "resistor", identity, [(FactPredicate.PACKAGE.value, "0603", "")], implementation_level="discrete_component")
    assert _status(evaluate_component_proof(record), ProofGate.BOM_VERIFICATION_READY) == "PASS"


def test_build_implementation_proof_uses_typed_contract_when_immutable_document_present():
    identity = _identity(IdentityMode.MANUFACTURER_PRODUCT_NUMBER, identifier="ESC-200")
    record = _record("esc", "esc", identity, [
        (FactPredicate.RATED_SERIES_CELLS.value, [3, 6], "cells"),
        (FactPredicate.CONTINUOUS_CURRENT_A.value, 45, "A"),
        (FactPredicate.CHANNEL_COUNT.value, 4, "channels"),
        (FactPredicate.PROTOCOL_COMPATIBILITY.value, "PWM", ""),
    ])
    proof = build_implementation_proof(record)
    assert proof["proof_semantics_version"] == "component_contract_v1"
    assert proof["status"] == "PASS"

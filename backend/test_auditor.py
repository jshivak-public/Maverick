from __future__ import annotations

from copy import deepcopy

import pytest

from auditor import (
    OPERATION_TYPES,
    audit_architecture,
    classify_issue,
    collect_evidence_records,
    execute_operation,
    resolve_safe_issues,
    validate_operation,
)
from architecture.electronic_engine import run_electronic_engine
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype
from architecture_test_fixtures.mutations import compile_mutation
from main import app


def spec_with(**criteria):
    return next(spec for spec in ARCHETYPE_SPECS if all(getattr(spec, key) == value for key, value in criteria.items()))


def missing_sda_case():
    return compile_mutation(spec_with(mutation="missing_sda")).architecture


def canonical_i2c():
    return compile_archetype(spec_with(name="I2C sensor hub"))


def base_operation(kind, revision=1, **extra):
    return {
        "operation_id": f"test_{kind}",
        "operation": kind,
        "reason": "Test bounded auditor operation.",
        "rule_ids": ["TEST.RULE"],
        "evidence_ids": [],
        "expected_design_revision": revision,
        "confidence": 0.99,
        "approval_required": False,
        "expected_result": {"test": True},
        **extra,
    }


def test_issue_classification_contract():
    assert classify_issue({"severity": "build_time_test", "repairability": "needs_build_test"}) == "requires_physical_test"
    assert classify_issue({"message": "Choose a battery chemistry", "severity": "verification"}) == "requires_user_decision"
    assert classify_issue({"repairability": "needs_lookup", "required_fields": ["pinout"]}) == "repairable_after_lookup"
    assert classify_issue({"repairability": "deterministic"}, has_operation=True) == "automatically_repairable"


def test_operation_schema_validation_and_supported_contract():
    assert len(OPERATION_TYPES) == 12
    assert validate_operation({})
    operation = base_operation(
        "connect_pins",
        from_component_id="a",
        from_pin_id="a_pin",
        to_component_id="b",
        to_pin_id="b_pin",
        net_id="signal",
    )
    assert validate_operation(operation) == []


def test_revision_mismatch_rejected():
    architecture = canonical_i2c()
    operation = base_operation("mark_requires_build_test", revision=4, test={"title": "Measure current"})
    result = execute_operation(architecture, operation, design_revision=3, issue_category="requires_physical_test")
    assert result["rejected"] is True
    assert "Revision mismatch" in result["reason"]


def test_missing_sda_is_detected_and_connected_transactionally():
    architecture = missing_sda_case()
    audit = audit_architecture(architecture, design_revision=17)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    assert issue["category"] == "automatically_repairable"
    assert issue["proposed_operations"][0]["operation"] == "connect_pins"
    result = execute_operation(
        audit["architecture"],
        issue["proposed_operations"][0],
        design_revision=17,
        issue_category=issue["category"],
    )
    assert result["committed"] is True
    assert result["design_revision_after"] == 18
    assert "I2C.MISSING_SDA" not in {item["rule_id"] for item in result["validation_after"]["issues"]}
    assert result["diff"]


def test_disconnect_net_rolls_back_when_required_path_is_removed():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    connection_id = architecture["connections"][0]["id"]
    operation = base_operation("disconnect_net", connection_id=connection_id)
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["rejected"] is True
    assert result["design_revision_after"] == 1
    assert any(connection["id"] == connection_id for connection in result["architecture"]["connections"])


def test_add_component_preserves_unrelated_data():
    architecture = canonical_i2c()
    architecture["user_note"] = "keep me"
    operation = base_operation(
        "add_component",
        component={
            "id": "optional_mount",
            "label": "Optional mounting bracket",
            "type": "Mechanical Structure",
            "category": "Mechanical Structure",
            "required": False,
            "optional": True,
            "active": False,
            "render_in_graph": False,
            "typed_interfaces": [],
        },
    )
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["committed"] is True
    assert result["architecture"]["user_note"] == "keep me"
    assert any(component["id"] == "optional_mount" for component in result["architecture"]["components"])


def test_replace_component_preserves_stable_id():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][0]
    replacement = deepcopy(target)
    replacement["label"] = "Replacement source"
    operation = base_operation("replace_component", component_id=target["id"], replacement=replacement)
    result = execute_operation(architecture, operation, design_revision=1, user_approved=True)
    assert result["committed"] is True
    assert next(component for component in result["architecture"]["components"] if component["id"] == target["id"])["label"] == "Replacement source"


def test_update_component_property():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][0]
    operation = base_operation(
        "update_component_property",
        component_id=target["id"],
        property="description",
        value="Auditor-updated description",
    )
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["committed"] is True
    updated = next(component for component in result["architecture"]["components"] if component["id"] == target["id"])
    assert updated["description"] == "Auditor-updated description"


def test_add_support_network_requires_structured_components_and_connections():
    invalid = base_operation("add_support_network", components=[], connections=[])
    assert "structured_components_and_connections_required" in validate_operation(invalid)


def test_add_support_network_commits_structured_non_live_support():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    source = architecture["components"][0]
    operation = base_operation(
        "add_support_network",
        components=[{
            "id": "support_test_point",
            "label": "Optional test point",
            "type": "Support",
            "category": "Support",
            "optional": True,
            "required": False,
            "active": False,
            "render_in_graph": False,
            "typed_interfaces": [{
                "id": "support_test_point_pin",
                "name": "test point",
                "interface_kind": "mechanical",
                "direction": "passive",
            }],
        }],
        connections=[{
            "id": "support_test_point_mount",
            "from": source["id"],
            "to": "support_test_point",
            "kind": "mechanical",
            "primary_kind": "mechanical",
            "wire_kind": "mechanical",
            "classification": "mechanical",
        }],
    )
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["committed"] is True
    assert any(component["id"] == "support_test_point" for component in result["architecture"]["components"])


def test_set_component_value():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][-1]
    operation = base_operation("set_component_value", component_id=target["id"], value="4.7 kOhm")
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["committed"] is True
    updated = next(component for component in result["architecture"]["components"] if component["id"] == target["id"])
    assert updated["value"] == "4.7 kOhm"


def test_attach_evidence_and_evidence_quality():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][0]
    operation = base_operation(
        "attach_evidence",
        target_type="component",
        target_id=target["id"],
        evidence={
            "evidence_id": "manufacturer_page_7",
            "source_type": "manufacturer_datasheet",
            "title": "Datasheet page 7",
            "page": 7,
        },
    )
    result = execute_operation(architecture, operation, design_revision=1)
    assert result["committed"] is True
    records = collect_evidence_records(result["architecture"])
    # Attached evidence remains on the exact target even if it is not projected into legacy evidence fields.
    updated = next(component for component in result["architecture"]["components"] if component["id"] == target["id"])
    assert updated["attached_evidence"][0]["evidence_id"] == "manufacturer_page_7"


def test_mark_requires_build_test():
    architecture = canonical_i2c()
    operation = base_operation(
        "mark_requires_build_test",
        issue_id="THERMAL.TEST:driver",
        test={"title": "Measure driver case temperature", "subject_id": "controller"},
    )
    result = execute_operation(architecture, operation, design_revision=1, issue_category="requires_physical_test")
    assert result["committed"] is True
    assert any(test.get("source") == "maverick_auditor" for test in result["architecture"]["build_time_tests"])


def test_false_positive_dismissal_is_revision_scoped():
    architecture = canonical_i2c()
    operation = base_operation(
        "dismiss_issue",
        issue_id="TEST.FALSE_POSITIVE:controller",
        explanation="The graph condition is proven not to apply by evidence page 4.",
        evidence_ids=["evidence_page_4"],
    )
    result = execute_operation(
        architecture,
        operation,
        design_revision=1,
        issue_category="not_applicable_or_false_positive",
    )
    assert result["committed"] is True
    dismissal = result["architecture"]["auditor_dismissals"][0]
    assert dismissal["design_revision"] == 1
    assert dismissal["explanation"]


def test_evidence_required_repair_rejected_without_evidence():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][0]
    operation = base_operation(
        "update_component_property",
        component_id=target["id"],
        property="voltage",
        value="3.3 V",
    )
    result = execute_operation(
        architecture,
        operation,
        design_revision=1,
        issue_category="repairable_after_lookup",
    )
    assert result["rejected"] is True
    assert "no qualifying" in result["reason"]


def test_evidence_backed_repair_accepted():
    architecture = run_electronic_engine(canonical_i2c())["architecture"]
    target = architecture["components"][0]
    evidence = {
        "evidence_id": "source_voltage_page_2",
        "source_type": "manufacturer_datasheet",
        "title": "Source datasheet",
        "page": 2,
    }
    operation = base_operation(
        "update_component_property",
        component_id=target["id"],
        property="description",
        value="Verified by manufacturer documentation",
        evidence_ids=["source_voltage_page_2"],
    )
    result = execute_operation(
        architecture,
        operation,
        design_revision=1,
        issue_category="repairable_after_lookup",
        available_evidence=[evidence],
    )
    assert result["committed"] is True


def test_resolve_safe_sequentially_revalidates_and_persists_run():
    result = resolve_safe_issues(missing_sda_case(), design_revision=7, auditor_run_id="audit_sequence")
    assert result["issue_counts_before"]["structural_blockers"] == 1
    assert result["issue_counts_after"]["structural_blockers"] == 0
    assert result["updated_revision"] == 8
    assert result["architecture"]["auditor_runs"][-1]["auditor_run_id"] == "audit_sequence"
    assert result["operation_results"][0]["validation_before"]
    assert result["operation_results"][0]["validation_after"]


def test_same_auditor_run_is_idempotent():
    first = resolve_safe_issues(missing_sda_case(), design_revision=3, auditor_run_id="audit_idempotent")
    second = resolve_safe_issues(missing_sda_case(), design_revision=3, auditor_run_id="audit_idempotent")
    assert second["updated_revision"] == first["updated_revision"]
    assert second["operation_results"] == first["operation_results"]


def test_same_operation_id_is_idempotent():
    audit = audit_architecture(missing_sda_case(), design_revision=1)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    operation = issue["proposed_operations"][0]
    first = execute_operation(audit["architecture"], operation, design_revision=1, issue_category=issue["category"])
    operation2 = deepcopy(operation)
    operation2["expected_design_revision"] = 2
    second = execute_operation(first["architecture"], operation2, design_revision=2, issue_category=issue["category"])
    assert second["committed"] is True
    assert second["idempotent"] is True
    assert second["design_revision_after"] == 2


def test_audit_preserves_user_data_and_returns_lookup_and_physical_items():
    architecture = missing_sda_case()
    architecture["user_authored_metadata"] = {"owner": "jim"}
    audit = audit_architecture(architecture, design_revision=9)
    assert audit["architecture"]["user_authored_metadata"] == {"owner": "jim"}
    assert audit["lookup_requests"]
    assert audit["physical_test_requirements"]


def test_architecture_revision_is_written_after_commit():
    result = resolve_safe_issues(missing_sda_case(), design_revision=11, auditor_run_id="revision_sync")
    assert result["architecture"]["architecture_revision"] == 12


def test_full_generation_audit_repair_revalidation_path():
    architecture = missing_sda_case()
    before = run_electronic_engine(architecture)
    assert before["status"] == "needs_structural_fix"
    audit = audit_architecture(architecture, design_revision=1)
    resolved = resolve_safe_issues(
        audit["architecture"],
        design_revision=1,
        open_issues=audit["issues"],
        selected_operation_ids=audit["selected_safe_operation_ids"],
        auditor_run_id="production_path",
    )
    assert resolved["after_validation"]["status"] != "needs_structural_fix"
    assert resolved["remaining_issues"]
    assert resolved["architecture"]["auditor_operation_history"]


def test_auditor_http_endpoints_real_production_app():
    client = app.test_client()
    response = client.post("/api/auditor/run", json={"architecture": missing_sda_case(), "design_revision": 1})
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["issues"]
    resolve = client.post("/api/auditor/resolve-safe", json={
        "architecture": body["architecture"],
        "design_revision": 1,
        "open_issues": body["issues"],
        "selected_operation_ids": body["selected_safe_operation_ids"],
        "auditor_run_id": "http_path",
    })
    assert resolve.status_code == 200
    resolved = resolve.get_json()
    assert resolved["issue_counts_after"]["structural_blockers"] == 0
    read = client.get("/api/auditor/runs/http_path")
    assert read.status_code == 200
    assert read.get_json()["auditor_run_id"] == "http_path"


def test_bounded_llm_proposal_uses_normalized_issue_graph_slice_and_requires_approval(monkeypatch):
    import auditor as auditor_module

    audit = audit_architecture(missing_sda_case(), design_revision=17)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    deterministic = issue["proposed_operations"][0]
    model_operation = {
        "operation": "connect_pins",
        "from_component_id": deterministic["from_component_id"],
        "from_pin_id": deterministic["from_pin_id"],
        "to_component_id": deterministic["to_component_id"],
        "to_pin_id": deterministic["to_pin_id"],
        "net_id": deterministic["net_id"],
        "reason": "Connect the exact existing SDA endpoints.",
        "confidence": 0.98,
        "expected_result": {"rule_removed": "I2C.MISSING_SDA"},
        "evidence_ids": [],
    }
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: __import__("json").dumps({"operation": model_operation, "reason": "bounded"}),
    )
    result = auditor_module.propose_bounded_llm_operation(
        audit["architecture"], issue, design_revision=17,
    )
    assert result["operation"]["operation"] == "connect_pins"
    assert result["operation"]["approval_required"] is True
    assert result["operation"]["expected_design_revision"] == 17
    assert result["graph_slice"]["components"]


def test_bounded_llm_proposal_rejects_invented_evidence(monkeypatch):
    import auditor as auditor_module

    audit = audit_architecture(missing_sda_case(), design_revision=2)
    issue = next(item for item in audit["issues"] if item["rule_id"] == "I2C.MISSING_SDA")
    deterministic = issue["proposed_operations"][0]
    invented = {
        **deterministic,
        "operation_id": "invented_evidence_proposal",
        "evidence_ids": ["not_a_real_evidence_id"],
    }
    monkeypatch.setattr(
        auditor_module,
        "call_llm_json",
        lambda *args, **kwargs: __import__("json").dumps({"operation": invented}),
    )
    result = auditor_module.propose_bounded_llm_operation(
        audit["architecture"], issue, design_revision=2,
    )
    assert result["operation"] is None
    assert "unknown_evidence_id" in result["rejected_reasons"]


def test_persisted_auditor_run_history_is_compact_but_live_results_remain_complete():
    result = resolve_safe_issues(missing_sda_case(), design_revision=21, auditor_run_id="compact_history")
    live = result["operation_results"][0]
    persisted = result["architecture"]["auditor_runs"][-1]["operations"][0]
    assert live["architecture"]
    assert live["validation_before"]
    assert "architecture" not in persisted
    assert persisted["validation_before"]["issue_counts"]["structural_blockers"] == 1
    assert persisted["validation_after"]["issue_counts"]["structural_blockers"] == 0

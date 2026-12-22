"""Regression coverage for the exact architecture normalization/design-gate path.

The lower-level electronic engine has its own 75-archetype matrix.  These tests
deliberately pass the same fixtures through the compatibility normalization
used by the HTTP route and then through the final design gate so adapter or
display-contract regressions cannot hide behind lower-level green tests.
"""

from __future__ import annotations

from dataclasses import dataclass
import json

import pytest

from chatbot_backend import apply_design_gate, normalize_architecture_response
from architecture.electronic_model import graph_fingerprint
from architecture_test_fixtures.catalog import ARCHETYPE_BY_SLUG, ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype
from architecture_test_fixtures.mutations import MutationCase, compile_mutation
from test_architecture_validation import iphone_speaker_architecture


PUBLIC_BUCKETS = (
    "structural_blockers",
    "verification_items",
    "build_time_tests",
    "advisories",
    "informational",
)
STRUCTURED_BUCKETS = PUBLIC_BUCKETS + (
    "retryable_generation_failures",
    "schema_failures",
    "internally_repairable_issues",
)
NONBLOCKING_STATUSES = {
    "needs_verification",
    "ready_for_build_checks",
    "buildable_draft",
}


@dataclass(frozen=True)
class ProductionCase:
    slug: str
    architecture: dict
    mutation: MutationCase | None = None


def _envelope(architecture, questions=None):
    return {
        "mode": "architecture",
        "message": "Production-path regression fixture.",
        "questions": list(questions or []),
        "architecture": architecture,
    }


def _run_production_path(architecture, questions=None):
    normalized = normalize_architecture_response(_envelope(architecture, questions))
    return apply_design_gate(normalized, [])


def _architecture(result):
    architecture = result.get("architecture")
    assert isinstance(architecture, dict)
    return architecture


def _rule_id(issue):
    if not isinstance(issue, dict):
        return ""
    return str(issue.get("rule_id") or issue.get("id") or "")


def _issue_ids(architecture, bucket="structural_blockers"):
    return {
        _rule_id(issue)
        for issue in architecture.get(bucket, [])
        if isinstance(issue, dict)
    }


def _semantic_issue_key(issue):
    return (
        _rule_id(issue),
        str(issue.get("subject_type") or ""),
        str(issue.get("subject_id") or ""),
        tuple(sorted(str(value) for value in issue.get("connection_ids") or [])),
        tuple(sorted(str(value) for value in issue.get("interface_ids") or [])),
        tuple(sorted(str(value) for value in issue.get("net_ids") or [])),
    )


def _case_by_slug(cases, slug):
    return next(case for case in cases if case.slug == slug)


def _mutation_by_fault(cases, fault):
    return next(case for case in cases if case.mutation and case.mutation.fault == fault)


@pytest.fixture(scope="module")
def production_cases():
    assert len(ARCHETYPE_SPECS) == 75
    canonical = []
    mutations = []
    for spec in ARCHETYPE_SPECS:
        canonical.append(ProductionCase(
            slug=spec.slug,
            architecture=_architecture(_run_production_path(compile_archetype(spec))),
        ))
        mutation = compile_mutation(spec)
        mutations.append(ProductionCase(
            slug=spec.slug,
            architecture=_architecture(_run_production_path(mutation.architecture)),
            mutation=mutation,
        ))
    assert len(canonical) == len(mutations) == 75
    return canonical, mutations


def test_all_75_canonical_fixtures_remain_nonblocking_through_production_path(production_cases):
    canonical, _ = production_cases
    failures = []
    for case in canonical:
        blockers = case.architecture.get("structural_blockers") or []
        status = case.architecture.get("design_status")
        if blockers or status not in NONBLOCKING_STATUSES:
            failures.append({
                "slug": case.slug,
                "status": status,
                "blockers": [
                    _rule_id(issue) or str(issue)
                    for issue in blockers
                ],
            })
    assert not failures, json.dumps(failures, indent=2)


def test_all_75_mutations_emit_the_expected_rule_and_blocking_status(production_cases):
    _, mutations = production_cases
    failures = []
    for production_case in mutations:
        mutation = production_case.mutation
        expected = mutation.expectation
        issues = production_case.architecture.get(expected.bucket) or []
        matches = [issue for issue in issues if _rule_id(issue) == expected.rule_id]
        status = production_case.architecture.get("design_status")
        if not matches or status != "needs_structural_fix":
            failures.append({
                "case": mutation.id,
                "expected_rule": expected.rule_id,
                "expected_bucket": expected.bucket,
                "status": status,
                "actual": {
                    bucket: [
                        _rule_id(issue)
                        for issue in production_case.architecture.get(bucket, [])
                        if isinstance(issue, dict)
                    ]
                    for bucket in PUBLIC_BUCKETS
                },
            })
    assert not failures, json.dumps(failures, indent=2)


def test_public_issue_buckets_are_structured_only_and_have_no_duplicates(production_cases):
    canonical, mutations = production_cases
    failures = []
    for case in canonical + mutations:
        architecture = case.architecture
        public_key_buckets = {}
        for bucket in STRUCTURED_BUCKETS:
            issues = architecture.get(bucket) or []
            legacy = [str(issue) for issue in issues if not isinstance(issue, dict)]
            if legacy:
                failures.append(f"{case.slug}:{bucket}: {len(legacy)} legacy values")
                continue

            keys = [_semantic_issue_key(issue) for issue in issues]
            if len(keys) != len(set(keys)):
                failures.append(f"{case.slug}:{bucket}: duplicate semantic issue keys")
            if bucket in PUBLIC_BUCKETS:
                for key in keys:
                    previous_bucket = public_key_buckets.setdefault(key, bucket)
                    if previous_bucket != bucket:
                        failures.append(
                            f"{case.slug}:{key[0]}: duplicated across {previous_bucket}/{bucket}"
                        )

        validation_issues = architecture.get("validation_issues") or []
        if any(not isinstance(issue, dict) for issue in validation_issues):
            failures.append(f"{case.slug}:validation_issues: contains legacy values")
        semantic_keys = [
            _semantic_issue_key(issue)
            for issue in validation_issues
            if isinstance(issue, dict)
        ]
        if len(semantic_keys) != len(set(semantic_keys)):
            failures.append(f"{case.slug}:validation_issues: contains semantic duplicates")
    assert not failures, "\n".join(failures[:80])


def test_issue_counts_and_validation_report_match_authoritative_buckets(production_cases):
    canonical, mutations = production_cases
    failures = []
    for case in canonical + mutations:
        architecture = case.architecture
        counts = architecture.get("issue_counts") or {}
        expected_counts = {
            bucket: len(architecture.get(bucket) or [])
            for bucket in PUBLIC_BUCKETS
        }
        report = architecture.get("validation_report") or {}
        expected_fingerprint = graph_fingerprint(architecture)
        if architecture.get("graph_fingerprint") != expected_fingerprint:
            failures.append(f"{case.slug}: architecture graph fingerprint is stale")
        if report.get("graph_fingerprint") != expected_fingerprint:
            failures.append(f"{case.slug}: validation report graph fingerprint diverged")
        if counts != expected_counts:
            failures.append(f"{case.slug}: counts {counts!r} != {expected_counts!r}")
        for bucket in PUBLIC_BUCKETS:
            if report.get(bucket) != architecture.get(bucket):
                failures.append(f"{case.slug}: report bucket {bucket} diverged")
        if report.get("issue_counts") != expected_counts:
            failures.append(f"{case.slug}: report counts diverged")
        if report.get("status") != architecture.get("design_status"):
            failures.append(f"{case.slug}: report status diverged")
        if report.get("issues") != architecture.get("validation_issues"):
            failures.append(f"{case.slug}: report issues diverged")
        if architecture.get("informational_items") != architecture.get("informational"):
            failures.append(f"{case.slug}: informational alias diverged")
    assert not failures, "\n".join(failures[:80])


def test_validation_report_and_display_graph_preserve_live_graph_identity(production_cases):
    canonical, mutations = production_cases
    failures = []
    for case in canonical + mutations:
        architecture = case.architecture
        components = {
            str(component.get("id")): component
            for component in architecture.get("components") or []
        }
        connections = {
            str(connection.get("id")): connection
            for connection in architecture.get("connections") or []
        }
        interface_owners = {
            str(interface.get("id")): component_id
            for component_id, component in components.items()
            for interface in component.get("typed_interfaces") or []
        }
        for connection_id, connection in connections.items():
            source_id = str(connection.get("source_component_id") or connection.get("from") or "")
            target_id = str(connection.get("target_component_id") or connection.get("to") or "")
            if source_id not in components or target_id not in components:
                failures.append(f"{case.slug}:{connection_id}: stale component endpoint")
                continue
            source_interface = str(connection.get("source_interface_id") or "")
            target_interface = str(connection.get("target_interface_id") or "")
            if source_interface and interface_owners.get(source_interface) != source_id:
                failures.append(f"{case.slug}:{connection_id}: source interface owner mismatch")
            if target_interface and not connection.get("target_net_id") and interface_owners.get(target_interface) != target_id:
                failures.append(f"{case.slug}:{connection_id}: target interface owner mismatch")

        display_graph = architecture.get("display_graph") or {}
        display_nodes = {
            str(node.get("id")): node for node in display_graph.get("nodes") or []
        }
        if not set(display_nodes).issubset(components):
            failures.append(f"{case.slug}: display graph contains a stale node")
        for edge in display_graph.get("edges") or []:
            edge_id = str(edge.get("id") or "")
            source_id = str(edge.get("from") or edge.get("source_component_id") or "")
            target_id = str(edge.get("to") or edge.get("target_component_id") or "")
            if edge_id not in connections:
                failures.append(f"{case.slug}:{edge_id}: display edge is not a live connection")
            if source_id not in display_nodes or target_id not in display_nodes:
                failures.append(f"{case.slug}:{edge_id}: display edge has a hidden/stale endpoint")

        diagnostics = display_graph.get("diagnostics") or {}
        if diagnostics.get("structural_blockers") != architecture.get("structural_blockers"):
            failures.append(f"{case.slug}: display diagnostics blockers diverged")
    assert not failures, "\n".join(failures[:80])


def test_can_power_converter_preserves_input_output_domains(production_cases):
    canonical, _ = production_cases
    architecture = _case_by_slug(canonical, "can_telemetry_logger").architecture
    regulator = next(component for component in architecture["components"] if component["id"] == "regulator")
    assert "power_conversion" in regulator.get("capabilities", [])
    false_converter_blockers = [
        issue for issue in architecture["structural_blockers"]
        if isinstance(issue, dict)
        and (
            issue.get("subject_id") == "protected_to_regulator"
            or "regulator" in (issue.get("affected_ids") or [])
        )
        and _rule_id(issue) in {
            "POWER.VOLTAGE_INCOMPATIBLE",
            "CAN.MISSING_TX",
            "CAN.MISSING_RX",
            "CAN.MISSING_CANH",
            "CAN.MISSING_CANL",
        }
    ]
    assert false_converter_blockers == []


def test_i2c_pullup_power_edges_do_not_turn_the_fuse_into_an_i2c_device(production_cases):
    canonical, _ = production_cases
    architecture = _case_by_slug(canonical, "i2c_sensor_hub").architecture
    assert any(component["id"] == "i2c_pullups" for component in architecture["components"])
    false_protocol_blockers = [
        issue for issue in architecture["structural_blockers"]
        if isinstance(issue, dict)
        and issue.get("subject_id") in {"fuse", "i2c_pullups"}
        and _rule_id(issue) in {"I2C.MISSING_SDA", "I2C.MISSING_SCL"}
    ]
    assert false_protocol_blockers == []
    assert "I2C.MISSING_PULLUPS" not in _issue_ids(architecture)


def test_microsd_missing_sck_remains_a_structural_blocker(production_cases):
    _, mutations = production_cases
    architecture = _case_by_slug(mutations, "spi_microsd_sensor_logger").architecture
    assert "SPI.MISSING_SCK" in _issue_ids(architecture)
    assert architecture["design_status"] == "needs_structural_fix"


def test_reed_switch_remains_a_passive_dry_contact(production_cases):
    canonical, _ = production_cases
    architecture = _case_by_slug(canonical, "door_occupancy_indicator").architecture
    endpoint = next(component for component in architecture["components"] if component["id"] == "endpoint")
    assert {"dry_contact", "passive"} <= set(endpoint.get("capabilities") or [])
    assert not {"consumes_power", "requires_positive_supply"} & set(endpoint.get("capabilities") or [])
    assert not any(
        isinstance(issue, dict)
        and _rule_id(issue) == "POWER.MISSING_POSITIVE"
        and issue.get("subject_id") == "endpoint"
        for issue in architecture["validation_issues"]
    )


def test_blade_fuse_never_triggers_motion_or_mechanical_load_rules(production_cases):
    canonical, _ = production_cases
    architecture = _case_by_slug(canonical, "can_telemetry_logger").architecture
    fuse = next(component for component in architecture["components"] if component["id"] == "fuse")
    assert {"overcurrent_protection", "power_distribution"} <= set(fuse.get("capabilities") or [])
    fuse_issues = [
        issue for issue in architecture["validation_issues"]
        if isinstance(issue, dict)
        and (
            issue.get("subject_id") == "fuse"
            or "fuse" in (issue.get("affected_ids") or [])
        )
    ]
    assert not any(
        any(token in f"{issue.get('category', '')} {issue.get('message', '')}".lower()
            for token in ("moving", "motion", "rotating", "mechanical load"))
        for issue in fuse_issues
    )


def test_speaker_enclosure_stays_mechanical_and_out_of_electrical_paths():
    architecture = _architecture(_run_production_path(iphone_speaker_architecture()))
    enclosure = next(component for component in architecture["components"] if component["id"] == "speaker_enclosure")
    assert enclosure.get("mechanical_only") is True
    assert enclosure.get("active") is False
    assert {"mechanical_structure", "passive"} <= set(enclosure.get("capabilities") or [])
    enclosure_edges = [
        connection for connection in architecture["connections"]
        if "speaker_enclosure" in {
            connection.get("source_component_id"), connection.get("target_component_id")
        }
    ]
    assert enclosure_edges
    assert all(connection.get("classification") == "mechanical" for connection in enclosure_edges)
    assert not any(
        isinstance(issue, dict)
        and issue.get("subject_id") == "speaker_enclosure"
        and _rule_id(issue).startswith(("POWER.", "DRIVER."))
        for issue in architecture["validation_issues"]
    )


def test_optional_preference_question_does_not_change_buildability():
    question = {
        "question": "Would you prefer a black or white speaker enclosure?",
        "question_type": "optional_preference_question",
    }
    result = _run_production_path(iphone_speaker_architecture(), [question])
    architecture = _architecture(result)
    assert architecture["structural_blockers"] == []
    assert architecture["design_status"] in NONBLOCKING_STATUSES
    assert result["question_details"][0]["question_type"] == "optional_preference_question"
    assert result["question_details"][0]["blocks_buildability"] is False


@pytest.mark.parametrize(
    ("fault", "rule_id"),
    [
        ("driver_missing_power", "DRIVER.MISSING_POWER"),
        ("driver_missing_control", "DRIVER.MISSING_CONTROL"),
        ("driver_missing_output", "DRIVER.MISSING_OUTPUT"),
    ],
)
def test_driver_power_control_and_output_rules_survive_production_path(production_cases, fault, rule_id):
    _, mutations = production_cases
    architecture = _mutation_by_fault(mutations, fault).architecture
    assert rule_id in _issue_ids(architecture)
    assert architecture["design_status"] == "needs_structural_fix"

from copy import deepcopy

import auditor


def _normalized_issue(rule_id, subject_id):
    return {
        "issue_id": f"issue_{rule_id.lower().replace('.', '_')}_{subject_id}",
        "rule_id": rule_id,
        "severity": "structural_blockers",
        "blocking": True,
        "category": "automatically_repairable",
        "subject_type": "component",
        "subject_id": subject_id,
        "subject_ids": [subject_id],
        "message": f"{rule_id} for {subject_id}",
        "raw_issue": {
            "rule_id": rule_id,
            "subject_id": subject_id,
            "affected_ids": [subject_id, "battery"],
        },
    }


def test_component_integration_findings_share_one_repair_group():
    issues = [
        _normalized_issue("GRAPH.ISOLATED_LIVE_COMPONENT", "wifi_module"),
        _normalized_issue("POWER.MISSING_POSITIVE", "wifi_module"),
        _normalized_issue("POWER.MISSING_RETURN", "wifi_module"),
    ]
    architecture = {"components": [{"id": "wifi_module", "label": "Wi-Fi 6 module"}]}

    auditor._annotate_issue_repair_groups(issues, architecture)

    assert len({item["repair_group_id"] for item in issues}) == 1
    assert all(item["repair_group_family"] == "component_integration" for item in issues)
    assert all(item["related_issue_count"] == 3 for item in issues)
    assert auditor._group_structural_issues(issues) == [issues]


def test_relevant_graph_slice_is_bounded_to_local_neighbors():
    components = [{"id": f"c{index}", "label": f"Component {index}"} for index in range(30)]
    connections = [
        {"id": f"e{index}", "from": f"c{index}", "to": f"c{index + 1}", "protocol": "control"}
        for index in range(29)
    ]
    issue = _normalized_issue("GRAPH.ISOLATED_LIVE_COMPONENT", "c0")
    issue["raw_issue"]["affected_ids"] = ["c0"]

    graph_slice = auditor._relevant_graph_slice(issue, {"components": components, "connections": connections})

    assert {item["id"] for item in graph_slice["components"]} == {"c0", "c1"}
    assert [item["id"] for item in graph_slice["connections"]] == ["e0"]
    assert graph_slice["slice_limits"]["scope"] == "explicit targets plus one-hop neighbors"


def _operation():
    return {
        "operation_id": "root_cause_patch_1",
        "operation": "update_component_property",
        "reason": "Complete the component integration transaction.",
        "rule_ids": ["POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"],
        "evidence_ids": [],
        "expected_design_revision": 1,
        "confidence": 0.8,
        "approval_required": False,
        "expected_result": {"revalidate": True},
        "issue_category": "automatically_repairable",
        "component_id": "wifi_module",
        "property": "notes",
        "value": "integrated",
    }


def test_execute_operation_rolls_back_partial_root_cause_repair(monkeypatch):
    positive = _normalized_issue("POWER.MISSING_POSITIVE", "wifi_module")
    returned = _normalized_issue("POWER.MISSING_RETURN", "wifi_module")
    architecture = {"components": [{"id": "wifi_module", "notes": ""}], "connections": []}

    def fake_engine(candidate):
        fixed = bool(candidate.get("partial_fix"))
        issues = [returned] if fixed else [positive, returned]
        return {
            "architecture": deepcopy(candidate),
            "issues": issues,
            "structural_blockers": issues,
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "issue_counts": {
                "structural_blockers": len(issues),
                "verification_items": 0,
                "build_time_tests": 0,
                "advisories": 0,
                "informational": 0,
            },
        }

    def fake_mutation(candidate, operation):
        candidate["partial_fix"] = True
        return candidate, "Applied only half of the integration."

    monkeypatch.setattr(auditor, "run_electronic_engine", fake_engine)
    monkeypatch.setattr(auditor, "_apply_operation_mutation", fake_mutation)
    monkeypatch.setattr(auditor, "_refresh_multidisciplinary_map", lambda value: deepcopy(dict(value)))

    result = auditor.execute_operation(
        architecture,
        _operation(),
        design_revision=1,
        target_issue=positive,
        target_issues=[positive, returned],
        require_issue_resolution=True,
    )

    assert result["committed"] is False
    assert result["rejected"] is True
    assert "targeted root-cause finding" in result["reason"]
    assert result["design_revision_after"] == 1


def test_bulk_resolution_repairs_root_cause_groups_not_individual_findings(monkeypatch):
    wifi_issues = [
        _normalized_issue("GRAPH.ISOLATED_LIVE_COMPONENT", "wifi_module"),
        _normalized_issue("POWER.MISSING_POSITIVE", "wifi_module"),
        _normalized_issue("POWER.MISSING_RETURN", "wifi_module"),
    ]
    sensor_issues = [
        _normalized_issue("GRAPH.ISOLATED_LIVE_COMPONENT", "battery_sensor"),
        _normalized_issue("POWER.MISSING_POSITIVE", "battery_sensor"),
        _normalized_issue("POWER.MISSING_RETURN", "battery_sensor"),
    ]
    all_issues = wifi_issues + sensor_issues
    auditor._annotate_issue_repair_groups(all_issues, {
        "components": [
            {"id": "wifi_module", "label": "Wi-Fi module"},
            {"id": "battery_sensor", "label": "Battery sensor"},
        ]
    })

    def fake_audit(architecture, **kwargs):
        resolved = set(architecture.get("resolved_subjects") or [])
        issues = [deepcopy(item) for item in all_issues if item["subject_id"] not in resolved]
        counts = {
            "structural_blockers": len(issues),
            "verification_items": 0,
            "build_time_tests": 0,
            "advisories": 0,
            "informational": 0,
        }
        validation = {
            "architecture": deepcopy(dict(architecture)),
            "issues": issues,
            "structural_blockers": issues,
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "issue_counts": counts,
        }
        return {
            "architecture": deepcopy(dict(architecture)),
            "issues": issues,
            "operations": [],
            "validation": validation,
            "validation_counts": counts,
            "lookup_requests": [],
            "user_decisions": [],
            "physical_test_requirements": [],
            "evidence_records": [],
        }

    proposed_clusters = []

    def fake_propose(architecture, issue, **kwargs):
        cluster = kwargs.get("related_issues") or [issue]
        proposed_clusters.append([item["issue_id"] for item in cluster])
        return {
            "operation": {
                **_operation(),
                "operation_id": f"repair_{issue['subject_id']}",
                "expected_design_revision": kwargs["design_revision"],
                "subject_id": issue["subject_id"],
            },
            "reason": "Atomic root-cause repair prepared.",
            "rejected_reasons": [],
        }

    def fake_execute(architecture, operation, **kwargs):
        target_issues = kwargs.get("target_issues") or []
        assert len(target_issues) == 3
        subject = target_issues[0]["subject_id"]
        candidate = deepcopy(dict(architecture))
        candidate["resolved_subjects"] = [*candidate.get("resolved_subjects", []), subject]
        after = fake_audit(candidate)["validation"]
        before = fake_audit(architecture)["validation"]
        return {
            "committed": True,
            "rejected": False,
            "reason": "Committed complete component integration.",
            "operation": deepcopy(dict(operation)),
            "architecture": candidate,
            "design_revision_before": kwargs["design_revision"],
            "design_revision_after": kwargs["design_revision"] + 1,
            "validation_before": before,
            "validation_after": after,
            "comparison": {},
            "diff": [],
        }

    monkeypatch.setattr(auditor, "audit_architecture", fake_audit)
    monkeypatch.setattr(auditor, "propose_bounded_llm_operation", fake_propose)
    monkeypatch.setattr(auditor, "execute_operation", fake_execute)

    result = auditor.resolve_safe_issues(
        {"components": [], "connections": []},
        design_revision=1,
        open_issues=all_issues,
        allow_model_assist=True,
    )

    assert sorted(len(cluster) for cluster in proposed_clusters) == [3, 3]
    assert result["resolved_blocker_count"] == 6
    assert result["resolved_repair_group_count"] == 2
    assert result["final_repair_group_count"] == 0
    assert result["final_blocker_count"] == 0


def test_generation_routes_validator_marked_topology_blockers_into_bounded_repair():
    from architecture import service

    issue = {
        "rule_id": "GRAPH.ISOLATED_LIVE_COMPONENT",
        "severity": "structural_blocker",
        "blocking": True,
        "repairability": "constrained_llm",
        "subject_id": "wifi_module",
        "message": "Required live component Wi-Fi module is electrically isolated.",
    }

    assert service.issue_internally_repairable(issue) is True
    classified = service.classify_architecture_issues([issue])
    assert classified["repairable_by_llm"] == [issue]
    assert classified["blocked_needs_lookup_or_user_review"] == []

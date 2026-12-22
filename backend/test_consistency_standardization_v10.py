"""Regression tests for the removal of prompt-specific architecture profiles.

The filename is retained so copying this cumulative replacement over v10 also
replaces the old profile-based tests.
"""

from architecture.model_contract import evaluate_model_contract, normalize_model_contract
from architecture.quality_gate import evaluate_candidate_quality


def _contract():
    raw = {
        "contract_id": "custom_greenhouse_plan",
        "scope_summary": "A model-selected greenhouse controller scope.",
        "assumptions": [],
        "requirements": [
            {
                "id": "environment_observer",
                "description": "observe the environment",
                "required": True,
                "minimum_quantity": 1,
                "acceptance_evidence": "one live component performs observation",
            },
            {
                "id": "decision_stage",
                "description": "make the control decision",
                "required": True,
                "minimum_quantity": 1,
                "acceptance_evidence": "one live component implements decision logic",
            },
            {
                "id": "physical_effect",
                "description": "change the physical environment",
                "required": True,
                "minimum_quantity": 2,
                "acceptance_evidence": "two independently represented output instances",
            },
        ],
        "relationships": [
            {
                "id": "observation_to_decision",
                "description": "observations reach the decision stage",
                "required": True,
                "from_requirement_ids": ["environment_observer"],
                "to_requirement_ids": ["decision_stage"],
                "minimum_count": 1,
                "directional": True,
                "acceptance_evidence": "a live connection maps the two functions",
            },
            {
                "id": "decision_to_effect",
                "description": "the decision stage commands both physical effects",
                "required": True,
                "from_requirement_ids": ["decision_stage"],
                "to_requirement_ids": ["physical_effect"],
                "minimum_count": 2,
                "directional": True,
                "acceptance_evidence": "two live command/output relationships",
            },
        ],
        "constraints": [],
        "verification_targets": [],
        "open_questions": [],
    }
    contract, errors = normalize_model_contract(raw, "make an original greenhouse device")
    assert errors == []
    return contract


def _architecture():
    return {
        "components": [
            {"id": "observer", "quantity": 1, "requirement_ids": ["environment_observer"]},
            {"id": "decision", "quantity": 1, "requirement_ids": ["decision_stage"]},
            {"id": "effect_a", "quantity": 1, "requirement_ids": ["physical_effect"]},
            {"id": "effect_b", "quantity": 1, "requirement_ids": ["physical_effect"]},
        ],
        "connections": [
            {"id": "sense", "from": "observer", "to": "decision", "relationship_ids": ["observation_to_decision"]},
            {"id": "act_a", "from": "decision", "to": "effect_a", "relationship_ids": ["decision_to_effect"]},
            {"id": "act_b", "from": "decision", "to": "effect_b", "relationship_ids": ["decision_to_effect"]},
        ],
    }


def test_model_contract_is_request_authored_and_domain_agnostic():
    failures, metrics = evaluate_model_contract(_architecture(), _contract())
    assert failures == []
    assert metrics["contract_present"] is True
    assert metrics["covered_requirement_ids"] == [
        "decision_stage", "environment_observer", "physical_effect"
    ]


def test_model_contract_rejects_missing_quantity_and_relationship():
    architecture = _architecture()
    architecture["components"] = architecture["components"][:-1]
    architecture["connections"] = architecture["connections"][:-1]
    failures, _ = evaluate_model_contract(architecture, _contract())
    codes = {item["code"] for item in failures}
    assert "QUALITY.MODEL_REQUIREMENT_PHYSICAL_EFFECT_MISSING" in codes
    assert "QUALITY.MODEL_RELATIONSHIP_DECISION_TO_EFFECT_MISSING" in codes


def test_ground_only_graph_is_rejected_without_project_profile():
    candidate = {
        "architecture": {
            "title": "Unspecified hardware",
            "summary": "Two parts",
            "materials": [{"id": "a", "name": "A"}],
            "components": [
                {"id": "a", "label": "A", "type": "Power Source"},
                {"id": "b", "label": "B", "type": "Actuator"},
            ],
            "connections": [
                {"id": "gnd", "from": "a", "to": "b", "label": "GND", "wire_kind": "power"},
            ],
            "workflow_steps": [{"title": "Assemble", "connections_to_make": ["gnd"]}],
        }
    }
    report = evaluate_candidate_quality(candidate, user_prompt="make something", issues=[])
    assert report["complete"] is False
    assert "QUALITY.GROUND_ONLY_GRAPH" in {item["code"] for item in report["failures"]}


def test_unknown_contract_ids_are_not_accepted():
    architecture = _architecture()
    architecture["components"][0]["requirement_ids"] = ["invented_requirement"]
    failures, _ = evaluate_model_contract(architecture, _contract())
    codes = {item["code"] for item in failures}
    assert "QUALITY.UNKNOWN_MODEL_REQUIREMENT_IDS" in codes

from __future__ import annotations

import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

try:
    import flask  # noqa: F401
except ModuleNotFoundError:  # Allows this focused regression to run in minimal CI images.
    flask = types.ModuleType("flask")

    class _Blueprint:
        def __init__(self, *_args, **_kwargs):
            pass

        def route(self, *_args, **_kwargs):
            return lambda fn: fn

        def post(self, *_args, **_kwargs):
            return lambda fn: fn

        def get(self, *_args, **_kwargs):
            return lambda fn: fn

    class _Response:
        def __init__(self, *_args, **_kwargs):
            pass

    flask.Blueprint = _Blueprint
    flask.Response = _Response
    flask.jsonify = lambda payload=None, **kwargs: payload if payload is not None else kwargs
    flask.request = types.SimpleNamespace(method="GET", get_json=lambda **_kwargs: {})
    flask.stream_with_context = lambda fn: fn
    sys.modules["flask"] = flask

try:
    import werkzeug.utils  # noqa: F401
except ModuleNotFoundError:
    werkzeug = types.ModuleType("werkzeug")
    werkzeug_utils = types.ModuleType("werkzeug.utils")
    werkzeug_utils.secure_filename = lambda value: str(value).replace("/", "_").replace("\\", "_")
    werkzeug.utils = werkzeug_utils
    sys.modules["werkzeug"] = werkzeug
    sys.modules["werkzeug.utils"] = werkzeug_utils

BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import schematic_auditor
import schematic_compiler
import schematic_generation
import review_orchestrator


class SchematicFirstPassAuditorReliabilityRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.architecture = json.loads(
            (BACKEND / "fixtures" / "rover_first_pass_auditor_regression_raw.json").read_text(encoding="utf-8")
        )

    def test_named_quantity_hardware_and_fail_safe_path_compile_on_first_pass(self):
        plan = schematic_compiler.compile_architecture_schematic(self.architecture)
        compiled = plan["compiled_architecture"]

        self.assertEqual([], schematic_compiler.compiler_issues(plan, compiled))
        self.assertEqual([], schematic_generation.architecture_blockers_for_schematic(compiled))

        ids = {component["id"] for component in compiled["components"]}
        self.assertTrue({"motor_drivers_1", "motor_drivers_2"}.issubset(ids))
        self.assertTrue({f"range_sensors_{index}" for index in range(1, 5)}.issubset(ids))
        self.assertTrue({f"drive_motors_{index}" for index in range(1, 5)}.issubset(ids))
        self.assertIn("compiler_fail_safe_watchdog", ids)

        endpoint_pairs = {
            (edge.get("from"), edge.get("from_pin"), edge.get("to"), edge.get("to_pin"))
            for edge in compiled["connections"]
        }
        self.assertIn(
            ("compiler_fail_safe_watchdog", "SAFE_OUT", "motor_contactor_module", "A1"),
            endpoint_pairs,
        )
        for index in range(1, 5):
            sensor = f"range_sensors_{index}"
            self.assertTrue(any(edge.get("to") == sensor and edge.get("to_pin") == "VIN" for edge in compiled["connections"]))
            self.assertTrue(any(edge.get("to") == sensor and edge.get("to_pin") == "GND" for edge in compiled["connections"]))

    def test_compiler_reviewer_cannot_reopen_clean_graph_with_unsupported_blockers(self):
        plan = schematic_compiler.compile_architecture_schematic(self.architecture)
        compiled = plan["compiled_architecture"]
        fake_review = {
            "verdict": "architecture_change_required",
            "summary": "Missing drive, obstacle sensing, and fail-safe stop.",
            "blocking_issues": [
                {"code": "REQUIREMENT.DRIVE_CONTROL", "subject_id": "drive", "message": "No motor drive exists."},
                {"code": "REQUIREMENT.OBSTACLE_DETECTION", "subject_id": "sensing", "message": "No ToF sensors exist."},
                {"code": "REQUIREMENT.FAIL_SAFE_STOP", "subject_id": "safety", "message": "No watchdog exists."},
            ],
        }
        with patch.object(schematic_compiler.sg, "call_llm_json", return_value=fake_review):
            reviewed, result = schematic_compiler.review_compiled_schematic(plan, compiled, max_cycles=1)
        self.assertTrue(result["approved"])
        self.assertEqual("pass", result["verdict"])
        self.assertEqual([], result["remaining_issues"])
        self.assertEqual("complete", reviewed["generation_status"])

    def test_post_layout_reviewer_uses_canonical_architecture_and_does_not_reopen_clean_audit(self):
        state = {
            "schematicRevision": 1,
            "architectureSourceRevision": 1,
            "sourceGraph": {"nodes": [], "edges": []},
            "schematicParts": [],
            "traces": [],
        }
        clean_audit = {
            "issues": [],
            "operations": [],
            "validation_counts": {"structural_blockers": 0, "verification_items": 0, "advisories": 0},
            "schematic_fingerprint": "clean",
        }
        fake_review = {
            "verdict": "architecture_change_required",
            "summary": "Canonical source is empty.",
            "blocking_issues": [
                {"rule_id": "TRACEABILITY.ARCHITECTURE_SOURCE", "subject_id": "artifact.architecture_source", "message": "No source."}
            ],
        }
        with patch.object(review_orchestrator.schematic_auditor, "_audit", return_value=clean_audit), patch.object(
            review_orchestrator, "_fresh_review_call", return_value=fake_review
        ):
            result = review_orchestrator.orchestrate_schematic_review(
                state,
                architecture=self.architecture,
                user_requirements="Indoor rover",
                max_cycles=1,
            )
        self.assertTrue(result["approved"])
        self.assertEqual("pass", result["verdict"])
        compact = review_orchestrator._compact_schematic(result["schematic_state"])
        self.assertGreater(len(compact["architecture_source"].get("components", [])), 0)
        self.assertEqual([], result["reviewer_blockers"])

    def test_compiler_safe_patch_releases_in_one_review_cycle(self):
        plan = {"parts": [], "nets": [], "generation_status": "partial"}
        issue = {
            "code": "SCHEMATIC.TEST_BLOCKER",
            "subject_id": "N1",
            "message": "A bounded deterministic compiler issue remains.",
            "blocking": True,
        }
        operation = {
            "operation_id": "fix_n1",
            "operation": "update_net_label",
            "net_id": "N1",
            "label": "GND_COMMON",
        }

        def issues(current, _architecture):
            return [] if current.get("fixed") else [issue]

        def apply(current, selected):
            self.assertEqual("fix_n1", selected["operation_id"])
            current["fixed"] = True
            return True

        fake_review = {
            "verdict": "safe_patch",
            "summary": "Apply the bounded net repair.",
            "blocking_issues": [issue],
            "operation_ids": ["fix_n1"],
        }
        with patch.object(schematic_compiler, "compiler_issues", side_effect=issues), patch.object(
            schematic_compiler, "available_compiler_operations", return_value=[operation]
        ), patch.object(schematic_compiler, "apply_compiler_operation", side_effect=apply), patch.object(
            schematic_compiler, "_refresh_diagnostics", return_value=None
        ), patch.object(schematic_compiler.sg, "call_llm_json", return_value=fake_review):
            reviewed, result = schematic_compiler.review_compiled_schematic(
                plan, {}, max_cycles=1
            )

        self.assertTrue(result["approved"])
        self.assertEqual("pass", result["verdict"])
        self.assertEqual([], result["remaining_issues"])
        self.assertEqual("complete", reviewed["generation_status"])
        self.assertEqual("safe_patch_cleared_authoritative_compiler_issues", result["cycles"][0]["stopping_reason"])

    def test_auditor_rolls_back_a_noop_that_leaves_selected_blocker(self):
        issue = {
            "id": "issue_missing_return",
            "issue_id": "issue_missing_return",
            "rule_id": "SCHEMATIC.RETURN_UNCONNECTED",
            "code": "SCHEMATIC.RETURN_UNCONNECTED",
            "severity": "structural_blockers",
            "subject_id": "driver_left",
            "message": "Return is missing.",
        }
        validation = {
            "issues": [issue],
            "counts": {"structural_blockers": 1, "verification": 0, "advisory": 0},
        }
        operation = {
            "operation_id": "noop_sync",
            "operation": "synchronize_from_architecture",
            "reason": "Synchronize",
            "rule_ids": ["SCHEMATIC.RETURN_UNCONNECTED"],
            "evidence_ids": [],
            "expected_schematic_revision": 1,
            "architecture_source_revision": 1,
            "confidence": 1.0,
            "approval_required": False,
            "expected_result": {},
            "issue_id": "issue_missing_return",
            "issue_category": "automatically_repairable",
        }
        state = {"schematicRevision": 1, "architectureSourceRevision": 1, "schematicParts": [], "traces": []}
        with patch.object(schematic_auditor, "validate_schematic_state", return_value=validation), patch.object(
            schematic_auditor, "patch_program_from_auditor_operation", return_value=None
        ):
            result = schematic_auditor._execute_operation(state, operation, 1, 1, {}, user_approved=True)
        self.assertFalse(result["committed"])
        self.assertEqual("rolled_back", result["status"])
        self.assertTrue(result["target_issue_persisted"])


if __name__ == "__main__":
    unittest.main()

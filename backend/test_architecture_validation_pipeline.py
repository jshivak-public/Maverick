import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from architecture.display_contract import build_display_graph
from architecture.graph_cleanup import component_display_kind
from architecture.normalize import (
    is_support_material,
    normalize_selected_status,
    normalized_item_quantity,
    parse_explicit_quantity,
    requires_exact_bom_identity,
)
from architecture.validate import (
    build_validation_report,
    collect_uncertainty_issues,
    deduplicate_issues,
    evaluate_power_budget,
    make_issue,
    validate_bom_semantics,
)


class NormalizationSemanticsTests(unittest.TestCase):
    def test_external_equipment_status_is_computed_before_use(self):
        items = [
            {"name": "User-supplied amplifier", "category": "Driver", "required": True},
            {"name": "Existing vehicle CAN network", "category": "External Interface", "required": True},
            {"name": "User-owned laptop", "category": "Communication", "required": True},
        ]
        for item in items:
            self.assertEqual("external", normalize_selected_status(None, item))
        self.assertEqual(
            "optional",
            normalize_selected_status("selected", {"name": "Grill cloth", "required": False}),
        )

    def test_dimension_text_never_becomes_quantity(self):
        dimensions = [
            "30x30 cm grill cloth",
            "100x50 mm enclosure",
            "24x24 inch MDF sheet",
            "20x20 mounting pattern",
            "30.5x30.5 mm flight-controller pattern",
            "5x4.3 propeller",
        ]
        for text in dimensions:
            self.assertIsNone(parse_explicit_quantity(text), text)
            self.assertEqual(1, normalized_item_quantity({"name": text, "quantity": 1}), text)

    def test_clear_count_syntax_is_parsed(self):
        examples = {
            "4x motors": 4,
            "4 x motors": 4,
            "qty 4": 4,
            "quantity: 4": 4,
            "pack of 10": 10,
            "set of 2": 2,
        }
        for text, expected in examples.items():
            self.assertEqual(expected, parse_explicit_quantity(text), text)

    def test_support_materials_are_not_live_loads_or_exact_bom_parts(self):
        speaker_wire = {"name": "16 AWG speaker wire", "category": "Actuator"}
        motor_mount = {"name": "Aluminum motor mount", "category": "Actuator"}
        fuse = {"name": "Inline 5A fuse", "category": "Passive"}
        power_switch = {"name": "Inline power switch", "category": "Support"}
        self.assertTrue(is_support_material(speaker_wire))
        self.assertTrue(is_support_material(motor_mount))
        self.assertEqual("support", component_display_kind(speaker_wire))
        self.assertEqual("support", component_display_kind(motor_mount))
        self.assertEqual("power_distribution", component_display_kind(fuse))
        self.assertEqual("power_distribution", component_display_kind(power_switch))
        self.assertFalse(requires_exact_bom_identity({
            "name": "24x24 inch MDF sheet", "category": "Mechanical Structure", "required": True,
        }))
        self.assertTrue(requires_exact_bom_identity({
            "name": "CAN transceiver module", "category": "Communication", "required": True,
        }))


class StructuredIssueTests(unittest.TestCase):
    def test_exact_buckets_and_statuses(self):
        blocker = make_issue(
            "missing_endpoint", "structural_blocker", "graph", "connection", "edge_1",
            "Missing endpoint for edge_1.",
        )
        verification = make_issue(
            "pinout", "verification", "interface", "component", "sensor",
            "Confirm the breakout pinout.", required_fields=["pinout"],
        )
        advisory = make_issue(
            "ventilation", "advisory", "thermal", "component", "case",
            "Optional ventilation may improve sustained performance.",
        )
        informational = make_issue(
            "external", "informational", "external", "component", "phone",
            "Phone is external/user-supplied equipment.",
        )
        report = build_validation_report([blocker, verification, advisory, informational])
        self.assertEqual(
            {"structural_blockers", "verification_items", "advisories", "informational"},
            set(report["issue_counts"]),
        )
        self.assertEqual("needs_structural_fix", report["status"])
        self.assertEqual("needs_verification", build_validation_report([verification, advisory])["status"])
        self.assertEqual("buildable_draft", build_validation_report([advisory, informational])["status"])

    def test_dedup_uses_subject_category_and_required_fields(self):
        precise = make_issue(
            "external_load_compatibility", "verification", "electrical_compatibility",
            "component", "external_amp",
            "Confirm the user-supplied amplifier supports a 4 ohm load.",
            required_fields=["minimum_load_ohms"], evidence=["speaker impedance: 4 ohm"],
        )
        duplicate = make_issue(
            "amplifier_rating", "verification", "electrical_compatibility",
            "component", "external_amp", "External amplifier load rating must be confirmed.",
            required_fields=["minimum_load_ohms"],
        )
        generic = make_issue(
            "generated_text_contains_unresolved_uncertainty", "verification",
            "uncertainty", "component", "external_amp",
            "Generated text contains unresolved uncertainty.",
        )
        other_subject = make_issue(
            "driver_rating", "verification", "electrical_compatibility",
            "component", "driver_board", "Driver load rating must be confirmed.",
            required_fields=["minimum_load_ohms"],
        )
        deduped = deduplicate_issues([duplicate, precise, generic, other_subject])
        self.assertEqual(2, len(deduped))
        self.assertEqual({"external_amp", "driver_board"}, {issue["subject_id"] for issue in deduped})
        self.assertTrue(next(issue for issue in deduped if issue["subject_id"] == "external_amp")["evidence"])

    def test_structured_uncertainty_suppresses_free_text_fallback(self):
        architecture = {
            "components": [{
                "id": "vtx",
                "label": "Video transmitter",
                "notes": "May vary; verify before use.",
                "uncertainty": [{
                    "field": "input_voltage_v",
                    "issue": "Confirm the selected VTX input-voltage variant.",
                    "evidence": "Variant-specific product listing",
                }],
            }]
        }
        issues = collect_uncertainty_issues(architecture)
        self.assertEqual(1, len(issues))
        self.assertEqual(["input_voltage_v"], issues[0]["required_fields"])

    def test_external_optional_and_selected_bom_semantics(self):
        architecture = {"materials": [
            {
                "id": "amp", "name": "User-supplied amplifier", "category": "Driver",
                "required": True, "selected_status": "external", "alternatives": ["Amp A", "Amp B"],
            },
            {
                "id": "cloth", "name": "30x30 cm grill cloth", "category": "Support",
                "required": False, "selected_status": "optional",
            },
            {
                "id": "controller", "name": "Controller", "category": "Controller",
                "required": True, "alternatives": ["ESP32", "RP2040"],
            },
        ]}
        report = build_validation_report(validate_bom_semantics(architecture))
        self.assertEqual(1, len(report["structural_blockers"]))
        self.assertEqual("controller", report["structural_blockers"][0]["subject_id"])
        self.assertEqual({"amp", "cloth"}, {item["subject_id"] for item in report["informational"]})


class DisplayGraphCleanupTests(unittest.TestCase):
    def test_optional_hidden_component_never_blocks_as_isolated(self):
        architecture = {
            "components": [
                {"id": "controller", "label": "Controller", "type": "Controller"},
                {
                    "id": "cloth", "label": "Optional grill cloth", "type": "Support",
                    "required": False, "selected_status": "optional", "render_in_graph": False,
                },
            ],
            "connections": [],
        }
        graph = build_display_graph(architecture)
        self.assertEqual(["controller"], [node["id"] for node in graph["nodes"]])
        self.assertEqual([], graph["diagnostics"]["structural_blockers"])

    def test_mechanical_structure_gets_mechanical_interface(self):
        graph = build_display_graph({
            "components": [{
                "id": "case", "label": "MDF enclosure", "type": "Actuator",
                "interfaces": [], "pins": [],
            }],
            "connections": [],
        })
        node = graph["nodes"][0]
        self.assertEqual("mechanical_structure", node["display_kind"])
        self.assertEqual(["mechanical_mount"], node["interfaces"])

    def test_external_source_self_loop_is_repaired(self):
        graph = build_display_graph({
            "components": [
                {
                    "id": "iphone_external", "label": "User-owned iPhone",
                    "type": "Communication", "selected_status": "external",
                },
                {
                    "id": "bluetooth", "label": "Bluetooth receiver",
                    "type": "Communication",
                },
            ],
            "connections": [{
                "id": "a2dp", "from": "bluetooth", "to": "bluetooth",
                "label": "WIRELESS_A2DP", "wire_kind": "data",
                "description": "iPhone connects to the Bluetooth receiver over A2DP.",
            }],
        })
        edge = next(edge for edge in graph["edges"] if edge["id"] == "a2dp")
        self.assertEqual(("iphone_external", "bluetooth"), (edge["from"], edge["to"]))
        self.assertTrue(edge["repaired_self_loop"])
        self.assertEqual([], graph["diagnostics"]["structural_blockers"])

    def test_ambiguous_self_loop_remains_structural_blocker(self):
        graph = build_display_graph({
            "components": [
                {"id": "source_a", "label": "Source A", "type": "Connector"},
                {"id": "source_b", "label": "Source B", "type": "Connector"},
                {"id": "processor", "label": "Processor", "type": "Controller"},
            ],
            "connections": [{
                "id": "ambiguous", "from": "processor", "to": "processor",
                "label": "data", "wire_kind": "data", "description": "External data enters processor.",
            }],
        })
        self.assertTrue(any(
            "Invalid self-loop" in issue
            for issue in graph["diagnostics"]["structural_blockers"]
        ))


class PowerBudgetTests(unittest.TestCase):
    def test_multiple_logic_boards_do_not_warn_when_budget_has_margin(self):
        regulator = {"id": "bec", "continuous_rating_a": 1.0}
        loads = [
            {"id": "controller", "known_current_a": 0.2},
            {"id": "sensor", "known_current_a": 0.15},
            {"id": "radio", "known_current_a": 0.1},
        ]
        self.assertEqual([], evaluate_power_budget(regulator, loads))

    def test_known_overload_blocks_and_estimated_margin_needs_verification(self):
        regulator = {"id": "bec", "continuous_rating_a": 1.0}
        overload = evaluate_power_budget(regulator, [{"id": "load", "known_current_a": 1.1}])
        self.assertEqual("structural_blocker", overload[0]["severity"])
        near = evaluate_power_budget(regulator, [{"id": "load", "estimated_current_a": 0.85}])
        self.assertEqual("verification", near[0]["severity"])
        self.assertEqual("regulator_margin_needs_verification", near[0]["id"])

    def test_unknown_load_current_creates_specific_verification(self):
        issues = evaluate_power_budget(
            {"id": "bec", "continuous_rating_a": 3.0},
            [{"id": "flight_controller", "name": "Flight controller"}],
        )
        self.assertEqual(1, len(issues))
        self.assertEqual("regulator_load_current_unknown", issues[0]["id"])


if __name__ == "__main__":
    unittest.main()

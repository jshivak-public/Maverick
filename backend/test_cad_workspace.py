import io
import json
import zipfile
from copy import deepcopy

from flask import Flask

import cad_workspace
from architecture.cad_model import (
    apply_cad_operations,
    build_cad_export_zip,
    derive_cad_model,
    fusion360_python,
    normalize_cad_model,
    openscad_source,
    validate_cad_model,
)
from architecture.virtual_prototype import derive_virtual_prototype


def architecture_fixture():
    return {
        "title": "Indoor delivery rover",
        "components": [
            {"id": "chassis_component", "label": "Chassis", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "wheel_component", "label": "Drive wheel", "type": "Mechanical Load", "layer": "mechanical", "quantity": 2},
        ],
        "materials": [],
        "system_map": {
            "nodes": [
                {"id": "req_payload", "domain": "requirements", "label": "Carry 20 lb", "related_component_ids": ["chassis_component"]},
            ],
            "relationships": [],
        },
    }


def prototype_fixture():
    return {
        "version": 1,
        "units": "mm",
        "assembly": {"id": "root_assembly", "name": "Indoor rover"},
        "parts": [
            {
                "id": "chassis",
                "name": "Chassis plate",
                "category": "structure",
                "primitive": "box",
                "parent_id": "root_assembly",
                "transform_space": "world",
                "dimensions": {"x": 400, "y": 300, "z": 20},
                "transform": {"position": {"x": 0, "y": 0, "z": 0}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "source_component_ids": ["chassis_component"],
                "requirement_ids": ["req_payload"],
                "visible": True,
            },
            {
                "id": "wheel_left",
                "name": "Left wheel",
                "category": "wheel",
                "primitive": "cylinder",
                "parent_id": "chassis",
                "transform_space": "local",
                "dimensions": {"x": 100, "y": 35, "z": 100},
                "transform": {"position": {"x": -150, "y": 0, "z": -30}, "rotation": {"x": 90, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "source_component_ids": ["wheel_component"],
                "requirement_ids": [],
                "visible": True,
            },
        ],
    }


def app_client():
    app = Flask(__name__)
    app.register_blueprint(cad_workspace.cad_workspace_bp, url_prefix="/api")
    return app.test_client()


def test_virtual_prototype_derives_named_cad_program():
    derived = derive_virtual_prototype(architecture_fixture())
    model = derived["cad_model"]
    assert model["kernel"] == "maverick_parametric_ir"
    assert model["design_mode"] == "parametric"
    assert len(model["parameters"]) == len(derived["parts"]) * 3
    assert len(model["bodies"]) == len(derived["parts"])
    assert validate_cad_model(model, derived)["valid"] is True


def test_shared_architecture_lineage_does_not_merge_physical_bodies():
    prototype = prototype_fixture()
    prototype["parts"].append({**deepcopy(prototype["parts"][1]), "id": "wheel_right", "name": "Right wheel", "transform": {**prototype["parts"][1]["transform"], "position": {"x": 150, "y": 0, "z": -30}}})
    model = derive_cad_model(prototype)
    wheel_bodies = [body for body in model["bodies"] if body["component_id"] == "wheel_component"]
    assert {body["part_id"] for body in wheel_bodies} == {"wheel_left", "wheel_right"}
    assert len({body["id"] for body in wheel_bodies}) == 2


def test_parameter_patch_updates_geometry_revision_and_history_transactionally():
    prototype = prototype_fixture()
    prototype["cad_model"] = derive_cad_model(prototype)
    architecture_before = deepcopy(architecture_fixture())
    updated, result = apply_cad_operations(
        prototype,
        [{"op": "set_parameter", "parameter_id": "param_chassis_x", "value": 450}],
        intent_summary="Widen payload deck",
    )
    assert result["applied"] is True
    assert result["validation"]["valid"] is True
    assert updated["parts"][0]["dimensions"]["x"] == 450
    assert next(item for item in updated["cad_model"]["parameters"] if item["id"] == "param_chassis_x")["value"] == 450
    assert updated["cad_model"]["revision"] == 2
    assert updated["cad_model"]["history"][-1]["intent_summary"] == "Widen payload deck"
    assert architecture_fixture() == architecture_before


def test_hole_feature_is_typed_traceable_and_exported_to_both_targets():
    prototype = prototype_fixture()
    prototype["cad_model"] = derive_cad_model(prototype)
    updated, result = apply_cad_operations(
        prototype,
        [{
            "op": "add_feature",
            "feature": {
                "id": "chassis_mount_hole",
                "name": "Controller mounting hole",
                "type": "hole",
                "body_id": "body_chassis",
                "part_id": "chassis",
                "parameters": {"diameter_mm": 3.2, "depth_mm": 24, "position": {"x": 25, "y": 20, "z": 0}},
                "source_component_ids": ["chassis_component"],
                "source_requirement_ids": ["req_payload"],
            },
        }],
        intent_summary="Add controller mounting hole",
    )
    assert result["applied"] is True
    feature = next(item for item in updated["cad_model"]["features"] if item["id"] == "chassis_mount_hole")
    assert feature["type"] == "hole"
    assert feature["source_component_ids"] == ["chassis_component"]
    fusion = fusion360_python(updated)
    scad = openscad_source(updated)
    assert "addDistanceDimension" in fusion
    assert "parameter_by_part_axis" in fusion
    assert "apply_hole" in fusion
    compile(fusion, "<maverick_fusion360.py>", "exec")
    assert "difference()" in scad
    assert "cylinder(d=3.2" in scad


def test_export_zip_contains_editable_sources_canonical_ir_and_validation():
    prototype = prototype_fixture()
    prototype["cad_model"] = derive_cad_model(prototype)
    archive = zipfile.ZipFile(io.BytesIO(build_cad_export_zip(prototype)))
    assert set(archive.namelist()) == {
        "maverick-cad.json",
        "fusion360/maverick_fusion360.py",
        "openscad/model.scad",
        "validation.json",
        "README_CAD.txt",
    }
    canonical = json.loads(archive.read("maverick-cad.json"))
    assert canonical["cad_model"]["capabilities"]["named_parameters"] is True
    assert json.loads(archive.read("validation.json"))["valid"] is True
    assert "Native B-Rep" in archive.read("README_CAD.txt").decode()


def test_cad_routes_derive_validate_query_apply_and_export():
    client = app_client()
    prototype = prototype_fixture()
    derived = client.post("/api/virtual-prototype/cad/derive", json={"virtual_prototype": prototype})
    assert derived.status_code == 200
    current = derived.get_json()["virtual_prototype"]
    validation = client.post("/api/virtual-prototype/cad/validate", json={"virtual_prototype": current})
    assert validation.status_code == 200
    assert validation.get_json()["validation"]["valid"] is True
    query = client.post("/api/virtual-prototype/cad/query", json={"virtual_prototype": current, "part_id": "chassis"})
    assert query.status_code == 200
    assert query.get_json()["summary"]["parameter_count"] == 6
    assert len(query.get_json()["parameters"]) == 3
    applied = client.post("/api/virtual-prototype/cad/patch/apply", json={
        "virtual_prototype": current,
        "base_cad_revision": 1,
        "intent_summary": "Widen chassis",
        "operations": [{"op": "set_parameter", "parameter_id": "param_chassis_x", "value": 425}],
    })
    assert applied.status_code == 200
    assert applied.get_json()["virtual_prototype"]["parts"][0]["dimensions"]["x"] == 425
    exported = client.post("/api/virtual-prototype/cad/export", json={"virtual_prototype": applied.get_json()["virtual_prototype"]})
    assert exported.status_code == 200
    assert exported.mimetype == "application/zip"


def test_cad_agent_returns_reviewable_safe_patch_without_applying(monkeypatch):
    prototype = prototype_fixture()
    prototype["cad_model"] = derive_cad_model(prototype)
    monkeypatch.setattr(cad_workspace, "call_llm_json", lambda **kwargs: {
        "verdict": "safe_patch",
        "intent_summary": "Increase chassis width",
        "operations": [{"op": "set_parameter", "parameter_id": "param_chassis_x", "value": 430}],
        "line_explanations": [{"operation_index": 0, "why": "Payload clearance", "architecture_sources": ["req_payload"]}],
        "warnings": [],
    })
    response = app_client().post("/api/virtual-prototype/cad/patch/propose", json={
        "architecture": architecture_fixture(),
        "virtual_prototype": prototype,
        "user_request": "Make the payload tray wider",
    })
    body = response.get_json()
    assert response.status_code == 200
    assert body["verdict"] == "safe_patch"
    assert body["proposal"]["base_cad_revision"] == 1
    assert body["proposal"]["operations"][0]["op"] == "set_parameter"
    assert prototype["parts"][0]["dimensions"]["x"] == 400


def test_cad_agent_escalates_fundamental_change_to_architecture(monkeypatch):
    prototype = prototype_fixture()
    prototype["cad_model"] = derive_cad_model(prototype)
    monkeypatch.setattr(cad_workspace, "call_llm_json", lambda **kwargs: {
        "verdict": "architecture_change_required",
        "intent_summary": "Add a third drive motor",
        "operations": [],
        "line_explanations": [],
        "architecture_change_proposal": {
            "title": "Add a third motor channel",
            "reason": "The authoritative architecture has only two motor channels.",
            "changes": [{"op": "add_component", "component_id": "third_motor"}],
            "requirement_effects": {"cost": "+$80"},
            "affected_artifacts": ["architecture", "schematic", "virtual_prototype", "software_workspace"],
        },
        "warnings": [],
    })
    response = app_client().post("/api/virtual-prototype/cad/patch/propose", json={
        "architecture": architecture_fixture(),
        "virtual_prototype": prototype,
        "user_request": "Add a third powered wheel",
    })
    body = response.get_json()
    assert response.status_code == 200
    assert body["verdict"] == "architecture_change_required"
    assert body["proposal"]["operations"] == []
    assert body["proposal"]["architecture_change_proposal"]["affected_artifacts"] == ["architecture", "schematic", "virtual_prototype", "software_workspace"]


def test_duplicate_model_parameter_symbols_are_repaired_without_blocking_cad_generation():
    prototype = prototype_fixture()
    raw = derive_cad_model(prototype)
    raw["parameters"].extend([
        {
            "id": "param_chassis_width",
            "name": "chassis_width",
            "symbol": "chassis_width",
            "label": "Overall chassis width",
            "value": 425,
            "unit": "mm",
            "target": {"kind": "part_dimension", "part_id": "chassis", "axis": "y"},
        },
        {
            "id": "param_chassis_width_secondary",
            "name": "chassis_width",
            "symbol": "chassis_width",
            "label": "Service envelope width",
            "value": 440,
            "unit": "mm",
            "target": {"kind": "part_dimension", "part_id": "chassis", "axis": "x"},
        },
    ])

    normalized = normalize_cad_model(raw, prototype)
    symbols = [item["symbol"] for item in normalized["parameters"]]
    assert all(symbols)
    assert len(symbols) == len(set(symbols))
    assert validate_cad_model(normalized, prototype)["valid"] is True
    repairs = [item for item in normalized["history"] if item.get("kind") == "normalize_parameter_symbols"]
    assert repairs and repairs[-1]["renames"]

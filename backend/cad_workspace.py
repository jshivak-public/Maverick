"""CAD-adjacent workspace API for Maverick Virtual Prototype.

Each agent request is stateless. The model proposes a bounded typed feature/parameter patch;
the deterministic patch engine applies it only after user approval.
"""
from __future__ import annotations

import io
import json
import re
from typing import Any, Dict, Mapping

from flask import Blueprint, jsonify, request, send_file

from architecture.cad_model import (
    CAD_FEATURE_TYPES,
    CAD_PATCH_OPS,
    apply_cad_operations,
    build_cad_export_zip,
    derive_cad_model,
    normalize_cad_model,
    validate_cad_model,
)
from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, parse_json_from_llm

cad_workspace_bp = Blueprint("cad_workspace", __name__)

CAD_AGENT_SYSTEM_PROMPT = r"""
You are Maverick's fresh CAD reviewer/feature agent. You have no memory outside the JSON supplied
in this request. Architecture is authoritative. The Virtual Prototype and cad_model are derived
artifacts that may be safely refined only when user requirements and architecture identities remain
unchanged.

Return exactly one JSON object using one verdict:

1. Safe CAD patch:
{
  "verdict":"safe_patch",
  "intent_summary":"...",
  "operations":[...],
  "line_explanations":[
    {"operation_index":0,"why":"...","architecture_sources":["component_or_requirement_id"]}
  ],
  "warnings":[]
}

2. No change required:
{"verdict":"pass","intent_summary":"...","operations":[],"line_explanations":[],"warnings":[]}

3. Fundamental architecture change required:
{
  "verdict":"architecture_change_required",
  "intent_summary":"...",
  "operations":[],
  "line_explanations":[],
  "architecture_change_proposal":{
    "title":"...","reason":"...","changes":[],"requirement_effects":{},
    "affected_artifacts":["architecture","schematic","virtual_prototype","software_workspace"]
  },
  "warnings":[]
}

Safe operation vocabulary:
- set_parameter {parameter_id|name, value, expression?}
- set_part_dimensions {part_id, dimensions:{x?,y?,z?}}
- move_part {part_id, position:{x,y,z}}
- rotate_part {part_id, rotation:{x,y,z}}
- set_material {body_id, material}
- add_feature {feature:{id,name,type,body_id,part_id,parameters,description,source_component_ids,source_requirement_ids}}
- update_feature {feature_id, updates:{name?,description?,parameters?}}
- suppress_feature {feature_id, suppressed:true|false}
- rename_body {body_id,name}
- add_joint {joint:{id,name,type,parent_part_id,child_part_id,origin,axis,limits}}

Supported feature types:
primitive_box, primitive_cylinder, primitive_sphere, primitive_cone, primitive_ring,
primitive_capsule, sketch, extrude, revolve, sweep, loft, hole, fillet, chamfer, shell,
pattern_rectangular, pattern_circular, boolean_join, boolean_cut, boolean_intersect, transform.

Rules:
- Prefer named parameter changes over replacing whole geometry.
- Preserve stable part, body, feature, architecture component, and requirement IDs.
- Never delete a canonical part or silently change required payload, budget, voltage, interfaces,
  major component choice, topology, or manufacturing intent. Escalate those as architecture changes.
- Do not output code, scripts, meshes, vertices, arbitrary Python, Fusion API calls, or OpenSCAD.
- Do not guess topology indices for fillets/chamfers. Store bounded feature intent and explain that
  native CAD edge selection requires visual review after export.
- A feature must reference an existing body and part. A parameter value must be finite; dimensions
  must remain positive. Keep operations under 24.
"""


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _slug(value: Any, fallback: str = "maverick-cad") -> str:
    token = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return token[:72] or fallback


def _parse(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        parsed = parse_json_from_llm(raw)
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _compact_architecture(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "assumptions": _list(architecture.get("assumptions"))[:20],
        "components": [
            {key: item.get(key) for key in ("id", "label", "type", "layer", "role", "part_id", "voltage", "interfaces", "pins", "quantity", "constraints", "verification_status") if item.get(key) is not None}
            for item in _list(architecture.get("components")) if isinstance(item, Mapping)
        ][:80],
        "materials": [
            {key: item.get(key) for key in ("id", "name", "category", "quantity", "exact_part", "why", "notes") if item.get(key) is not None}
            for item in _list(architecture.get("materials")) if isinstance(item, Mapping)
        ][:80],
        "validation_requirements": _list(architecture.get("validation_requirements"))[:30],
        "system_map": _dict(architecture.get("system_map")),
    }


def _compact_prototype(prototype: Mapping[str, Any]) -> Dict[str, Any]:
    model = normalize_cad_model(prototype.get("cad_model"), prototype)
    return {
        "version": prototype.get("version"),
        "units": prototype.get("units"),
        "assembly": prototype.get("assembly"),
        "parts": _list(prototype.get("parts"))[:80],
        "functional_regions": _list(prototype.get("functional_regions"))[:20],
        "cad_model": model,
    }


@cad_workspace_bp.post("/virtual-prototype/cad/derive")
def derive_cad_workspace():
    try:
        payload = request.get_json(silent=True) or {}
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        if not _list(prototype.get("parts")):
            return jsonify({"ok": False, "error": "A generated Virtual Prototype is required before creating the CAD workspace."}), 400
        output = dict(prototype)
        output["cad_model"] = normalize_cad_model(prototype.get("cad_model") or derive_cad_model(prototype), prototype)
        validation = validate_cad_model(output["cad_model"], output)
        return jsonify({"ok": validation["valid"], "virtual_prototype": output, "cad_model": output["cad_model"], "validation": validation})
    except Exception as error:
        log_backend_exception("CAD workspace derive", error)
        return jsonify(frontend_safe_error("Maverick could not create the CAD workspace.", "cad_workspace_derive_failed")), 500


@cad_workspace_bp.post("/virtual-prototype/cad/patch/propose")
def propose_cad_patch():
    try:
        payload = request.get_json(silent=True) or {}
        architecture = _dict(payload.get("architecture"))
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        user_request = str(payload.get("user_request") or "").strip()
        if not user_request:
            return jsonify({"ok": False, "error": "Describe the CAD change you want to make."}), 400
        if not _list(prototype.get("parts")):
            return jsonify({"ok": False, "error": "Generate a Virtual Prototype before proposing CAD changes."}), 400
        model = normalize_cad_model(prototype.get("cad_model"), prototype)
        validation = validate_cad_model(model, prototype)
        prompt = "\n\n".join([
            "USER CAD REQUEST:\n" + user_request,
            "AUTHORITATIVE ARCHITECTURE:\n" + json.dumps(_compact_architecture(architecture), ensure_ascii=False, separators=(",", ":")),
            "CURRENT VIRTUAL PROTOTYPE AND CAD PROGRAM:\n" + json.dumps(_compact_prototype({**prototype, "cad_model": model}), ensure_ascii=False, separators=(",", ":")),
            "DETERMINISTIC CAD VALIDATION:\n" + json.dumps(validation, ensure_ascii=False, separators=(",", ":")),
            "Propose the smallest bounded editable change. Explain every operation and cite architecture component or requirement IDs where available.",
        ])
        raw = call_llm_json(
            system_prompt=CAD_AGENT_SYSTEM_PROMPT,
            user_prompt=prompt,
            temperature=0.0,
            max_tokens=6000,
            purpose="virtual_prototype_cad_patch_proposal",
        )
        result = _parse(raw)
        verdict = str(result.get("verdict") or "")
        if verdict not in {"pass", "safe_patch", "architecture_change_required"}:
            return jsonify({"ok": False, "error": "The CAD agent returned an invalid verdict."}), 502
        operations = [dict(item) for item in _list(result.get("operations")) if isinstance(item, Mapping)][:24]
        invalid_ops = [str(item.get("op") or "") for item in operations if str(item.get("op") or "") not in CAD_PATCH_OPS]
        invalid_features = [
            str(_dict(item.get("feature")).get("type") or "")
            for item in operations if item.get("op") == "add_feature" and str(_dict(item.get("feature")).get("type") or "") not in CAD_FEATURE_TYPES
        ]
        if invalid_ops or invalid_features:
            return jsonify({"ok": False, "error": "The CAD agent proposed unsupported operations.", "invalid_operations": invalid_ops, "invalid_features": invalid_features}), 502
        return jsonify({
            "ok": True,
            "verdict": verdict,
            "proposal": {
                "intent_summary": str(result.get("intent_summary") or user_request),
                "operations": operations,
                "line_explanations": [dict(item) for item in _list(result.get("line_explanations")) if isinstance(item, Mapping)][:40],
                "warnings": _list(result.get("warnings"))[:20],
                "architecture_change_proposal": _dict(result.get("architecture_change_proposal")),
                "base_cad_revision": model.get("revision", 1),
            },
            "validation": validation,
        })
    except Exception as error:
        log_backend_exception("CAD patch proposal", error)
        return jsonify(frontend_safe_error("The CAD agent could not propose this change. The existing prototype was left unchanged.", "cad_patch_proposal_failed")), 500


@cad_workspace_bp.post("/virtual-prototype/cad/patch/apply")
def apply_cad_patch():
    try:
        payload = request.get_json(silent=True) or {}
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        operations = [dict(item) for item in _list(payload.get("operations")) if isinstance(item, Mapping)]
        base_revision = int(payload.get("base_cad_revision") or 0)
        current_model = normalize_cad_model(prototype.get("cad_model"), prototype)
        current_revision = int(current_model.get("revision") or 1)
        if base_revision and base_revision != current_revision:
            return jsonify({
                "ok": False,
                "error": f"CAD revision changed from {base_revision} to {current_revision}. Regenerate the proposal before applying it.",
                "code": "CAD.REVISION_CONFLICT",
            }), 409
        next_prototype, result = apply_cad_operations(prototype, operations, intent_summary=str(payload.get("intent_summary") or "CAD patch"))
        if not result.get("validation", {}).get("valid"):
            return jsonify({"ok": False, "error": "The proposed CAD patch failed deterministic validation.", "result": result}), 422
        return jsonify({"ok": bool(result.get("applied")), "virtual_prototype": next_prototype, "result": result})
    except Exception as error:
        log_backend_exception("CAD patch apply", error)
        return jsonify(frontend_safe_error("Maverick could not apply the CAD patch. The existing prototype was left unchanged.", "cad_patch_apply_failed")), 500


@cad_workspace_bp.post("/virtual-prototype/cad/validate")
def validate_cad_workspace():
    try:
        payload = request.get_json(silent=True) or {}
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        model = normalize_cad_model(prototype.get("cad_model"), prototype)
        return jsonify({"ok": True, "cad_model": model, "validation": validate_cad_model(model, prototype)})
    except Exception as error:
        log_backend_exception("CAD workspace validate", error)
        return jsonify(frontend_safe_error("Maverick could not validate the CAD workspace.", "cad_workspace_validation_failed")), 500


@cad_workspace_bp.post("/virtual-prototype/cad/query")
def query_cad_workspace():
    try:
        payload = request.get_json(silent=True) or {}
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        model = normalize_cad_model(prototype.get("cad_model"), prototype)
        selected_part_id = str(payload.get("part_id") or "")
        selected_body = next((body for body in model["bodies"] if body.get("part_id") == selected_part_id), None)
        features = [feature for feature in model["features"] if not selected_body or feature.get("body_id") == selected_body.get("id")]
        parameters = [
            parameter for parameter in model["parameters"]
            if not selected_part_id or _dict(parameter.get("target")).get("part_id") == selected_part_id
        ]
        validation = validate_cad_model(model, prototype)
        return jsonify({
            "ok": True,
            "summary": {
                "revision": model.get("revision", 1),
                "parameter_count": len(model["parameters"]),
                "body_count": len(model["bodies"]),
                "feature_count": len(model["features"]),
                "joint_count": len(model["joints"]),
                "native_kernel": False,
            },
            "selected_body": selected_body,
            "parameters": parameters,
            "features": features,
            "validation": validation,
        })
    except Exception as error:
        log_backend_exception("CAD workspace query", error)
        return jsonify(frontend_safe_error("Maverick could not inspect the CAD workspace.", "cad_workspace_query_failed")), 500


@cad_workspace_bp.post("/virtual-prototype/cad/export")
def export_cad_workspace():
    try:
        payload = request.get_json(silent=True) or {}
        prototype = _dict(payload.get("virtual_prototype") or payload.get("prototype"))
        if not _list(prototype.get("parts")):
            return jsonify({"ok": False, "error": "Generate a Virtual Prototype before exporting CAD."}), 400
        model = normalize_cad_model(prototype.get("cad_model"), prototype)
        validation = validate_cad_model(model, prototype)
        if not validation.get("valid"):
            return jsonify({"ok": False, "error": "CAD export is blocked by deterministic validation errors.", "validation": validation}), 422
        output = {**prototype, "cad_model": model}
        archive = build_cad_export_zip(output)
        assembly_name = _dict(prototype.get("assembly")).get("name") or "maverick-cad"
        filename = f"{_slug(assembly_name)}-cad.zip"
        return send_file(io.BytesIO(archive), mimetype="application/zip", as_attachment=True, download_name=filename)
    except Exception as error:
        log_backend_exception("CAD workspace export", error)
        return jsonify(frontend_safe_error("Maverick could not export the CAD workspace.", "cad_workspace_export_failed")), 500

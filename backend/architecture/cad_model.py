"""Parametric CAD-adjacent intermediate representation for Maverick Virtual Prototype.

The canonical system model owns physical parameters and component traceability.
``cad_model`` is a derived, editable program attached to Virtual Prototype.  It captures named parameters, bodies, feature history, and assembly joints
without pretending Maverick owns a production B-Rep kernel.  Exporters turn the same typed IR
into editable Fusion 360 Python and OpenSCAD projects.
"""
from __future__ import annotations

from copy import deepcopy
import io
import json
import math
import re
import textwrap
import zipfile
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

CAD_MODEL_VERSION = 1
CAD_MODEL_UNITS = "mm"
CAD_MAX_PARAMETERS = 320
CAD_MAX_BODIES = 120
CAD_MAX_FEATURES = 480
CAD_MAX_JOINTS = 160

CAD_FEATURE_TYPES = frozenset({
    "primitive_box", "primitive_cylinder", "primitive_sphere", "primitive_cone",
    "primitive_ring", "primitive_capsule", "sketch", "extrude", "revolve", "sweep",
    "loft", "hole", "fillet", "chamfer", "shell", "pattern_rectangular",
    "pattern_circular", "boolean_join", "boolean_cut", "boolean_intersect", "transform",
})
CAD_JOINT_TYPES = frozenset({"fixed", "rigid", "revolute", "slider", "cylindrical", "planar"})
CAD_PATCH_OPS = frozenset({
    "set_parameter", "set_part_dimensions", "move_part", "rotate_part", "set_material",
    "add_feature", "update_feature", "suppress_feature", "rename_body", "add_joint",
})


def _list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _dict(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _slug(value: Any, fallback: str = "item") -> str:
    token = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return token or fallback


def _symbol(value: Any, fallback: str = "p") -> str:
    token = re.sub(r"[^A-Za-z0-9_]+", "_", str(value or "").strip()).strip("_")
    if not token:
        token = fallback
    if token[0].isdigit():
        token = f"p_{token}"
    return token[:96]


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _positive(value: Any, default: float = 1.0) -> float:
    number = _finite(value, default)
    return number if number > 0 else default


def _vector(value: Any, default: Mapping[str, float] | None = None) -> Dict[str, float]:
    source = _dict(value)
    fallback = dict(default or {"x": 0.0, "y": 0.0, "z": 0.0})
    return {axis: _finite(source.get(axis), _finite(fallback.get(axis))) for axis in ("x", "y", "z")}


def _unique_strings(values: Any, limit: int = 80) -> List[str]:
    output: List[str] = []
    seen = set()
    for value in _list(values):
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        output.append(text)
        if len(output) >= limit:
            break
    return output


def _part_lookup(prototype: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        str(part.get("id")): dict(part)
        for part in _list(prototype.get("parts"))
        if isinstance(part, Mapping) and part.get("id")
    }


def _base_feature_type(primitive: str) -> str:
    primitive = str(primitive or "box").lower()
    if primitive in {"cylinder", "motor", "wheel"}:
        return "primitive_cylinder"
    if primitive == "sphere":
        return "primitive_sphere"
    if primitive == "cone":
        return "primitive_cone"
    if primitive == "ring":
        return "primitive_ring"
    if primitive == "capsule":
        return "primitive_capsule"
    return "primitive_box"


def _parameter(part: Mapping[str, Any], axis: str) -> Dict[str, Any]:
    part_id = str(part.get("id") or "part")
    dimensions = _dict(part.get("dimensions"))
    label = {"x": "Width", "y": "Depth", "z": "Height"}[axis]
    return {
        "id": f"param_{part_id}_{axis}",
        "name": f"{part_id}_{label.lower()}",
        # Symbols are execution identifiers, not display labels.  Tie the
        # deterministic base symbol to the stable part/axis identity so a model
        # may also define a human-friendly parameter such as ``chassis_width``
        # without colliding with the derived X/Y/Z dimension parameters.
        "symbol": _symbol(f"{part_id}_{axis}"),
        "label": f"{part.get('name') or part_id} {label}",
        "value": round(_positive(dimensions.get(axis), 1.0), 6),
        "unit": "mm",
        "expression": "",
        "locked": False,
        "target": {"kind": "part_dimension", "part_id": part_id, "axis": axis},
        "source_component_ids": _unique_strings(part.get("source_component_ids")),
        "source_requirement_ids": _unique_strings(part.get("requirement_ids")),
        "description": f"Parametric {axis.upper()} dimension for {part.get('name') or part_id}.",
    }


def derive_cad_model(prototype: Mapping[str, Any]) -> Dict[str, Any]:
    parts = [dict(item) for item in _list(prototype.get("parts")) if isinstance(item, Mapping) and item.get("id")]
    parameters: List[Dict[str, Any]] = []
    bodies: List[Dict[str, Any]] = []
    features: List[Dict[str, Any]] = []
    joints: List[Dict[str, Any]] = []

    for part in parts[:CAD_MAX_BODIES]:
        part_id = str(part.get("id"))
        body_id = f"body_{part_id}"
        base_feature_id = f"feature_{part_id}_base"
        transform_feature_id = f"feature_{part_id}_transform"
        parameters.extend(_parameter(part, axis) for axis in ("x", "y", "z"))
        bodies.append({
            "id": body_id,
            "name": str(part.get("name") or part_id),
            "part_id": part_id,
            "component_id": (_unique_strings(part.get("source_component_ids")) or [""])[0],
            "material": str(_dict(part.get("metadata")).get("material") or ""),
            "feature_ids": [base_feature_id, transform_feature_id],
            "visible": part.get("visible") is not False,
            "solid": True,
        })
        features.append({
            "id": base_feature_id,
            "name": f"Base {part.get('primitive') or 'solid'}",
            "type": _base_feature_type(str(part.get("primitive") or "box")),
            "body_id": body_id,
            "part_id": part_id,
            "suppressed": False,
            "parameters": {
                "width_parameter_id": f"param_{part_id}_x",
                "depth_parameter_id": f"param_{part_id}_y",
                "height_parameter_id": f"param_{part_id}_z",
                "primitive": str(part.get("primitive") or "box"),
            },
            "source_component_ids": _unique_strings(part.get("source_component_ids")),
            "source_requirement_ids": _unique_strings(part.get("requirement_ids")),
            "description": "Deterministic base solid derived from the architecture-linked Virtual Prototype part.",
        })
        features.append({
            "id": transform_feature_id,
            "name": "Assembly placement",
            "type": "transform",
            "body_id": body_id,
            "part_id": part_id,
            "suppressed": False,
            "parameters": {
                "position": _vector(_dict(part.get("transform")).get("position")),
                "rotation_deg": _vector(_dict(part.get("transform")).get("rotation")),
                "parent_id": str(part.get("parent_id") or "root_assembly"),
                "transform_space": str(part.get("transform_space") or "world"),
            },
            "source_component_ids": _unique_strings(part.get("source_component_ids")),
            "source_requirement_ids": _unique_strings(part.get("requirement_ids")),
            "description": "Assembly occurrence transform; geometry remains editable in the exported CAD system.",
        })
        parent_id = str(part.get("parent_id") or "root_assembly")
        if parent_id != "root_assembly":
            joints.append({
                "id": f"joint_{parent_id}_{part_id}",
                "name": f"{parent_id} to {part_id}",
                "type": "rigid",
                "parent_part_id": parent_id,
                "child_part_id": part_id,
                "origin": _vector(_dict(part.get("transform")).get("position")),
                "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
                "limits": {},
                "source": "prototype_parent",
            })

    return {
        "version": CAD_MODEL_VERSION,
        "units": CAD_MODEL_UNITS,
        "kernel": "maverick_parametric_ir",
        "design_mode": "parametric",
        "parameters": parameters[:CAD_MAX_PARAMETERS],
        "sketches": [],
        "bodies": bodies[:CAD_MAX_BODIES],
        "features": features[:CAD_MAX_FEATURES],
        "joints": joints[:CAD_MAX_JOINTS],
        "exports": {
            "fusion360_python": True,
            "openscad": True,
            "maverick_cad_json": True,
            "step": False,
            "native_brep": False,
        },
        "capabilities": {
            "named_parameters": True,
            "feature_history": True,
            "assembly_joints": True,
            "typed_agent_patches": True,
            "native_kernel": False,
        },
        "revision": max(1, int(_finite(_dict(prototype.get("cad_model")).get("revision"), 1))),
        "history": [],
    }


def _normalize_parameter(item: Mapping[str, Any], index: int, part_ids: set[str]) -> Dict[str, Any] | None:
    target = _dict(item.get("target"))
    part_id = str(target.get("part_id") or "")
    axis = str(target.get("axis") or "")
    if target.get("kind") == "part_dimension" and (part_id not in part_ids or axis not in {"x", "y", "z"}):
        return None
    unit = str(item.get("unit") or "mm")
    value = _finite(item.get("value"), 0.0)
    if unit == "mm" and target.get("kind") == "part_dimension":
        value = _positive(value, 1.0)
    parameter_id = _slug(item.get("id"), f"param_{index + 1}")
    return {
        **dict(item),
        "id": parameter_id,
        "name": str(item.get("name") or parameter_id),
        "symbol": _symbol(item.get("symbol") or item.get("name") or parameter_id),
        "label": str(item.get("label") or item.get("name") or parameter_id),
        "value": value,
        "unit": unit,
        "expression": str(item.get("expression") or ""),
        "locked": bool(item.get("locked")),
        "target": target,
        "source_component_ids": _unique_strings(item.get("source_component_ids")),
        "source_requirement_ids": _unique_strings(item.get("source_requirement_ids")),
        "description": str(item.get("description") or ""),
    }


def normalize_cad_model(
    raw: Any,
    prototype: Mapping[str, Any],
    *,
    include_derived_defaults: bool = True,
) -> Dict[str, Any]:
    """Normalize a declarative CAD model.

    ``include_derived_defaults`` preserves the historical behavior used by
    architecture synchronization and legacy imports. Explicit AI Virtual
    Prototype generation disables it so the backend validates the model's CAD
    program instead of silently synthesizing missing bodies, features, joints,
    or parameters.
    """
    derived = derive_cad_model(prototype) if include_derived_defaults else {
        # AI-only generation must not synthesize geometry, but the normalizer
        # still needs a complete empty CAD document to merge model-authored
        # fields safely. Keep metadata defaults separate from geometry defaults.
        "version": CAD_MODEL_VERSION,
        "units": CAD_MODEL_UNITS,
        "kernel": "maverick_parametric_ir",
        "design_mode": "parametric",
        "parameters": [],
        "sketches": [],
        "bodies": [],
        "features": [],
        "joints": [],
        "exports": {
            "fusion360_python": True,
            "openscad": True,
            "maverick_cad_json": True,
            "step": False,
            "native_brep": False,
        },
        "capabilities": {
            "named_parameters": True,
            "feature_history": True,
            "assembly_joints": True,
            "typed_agent_patches": True,
            "native_kernel": False,
        },
        "revision": 1,
        "history": [],
    }
    source = _dict(raw)
    if not source:
        return derived
    parts = _part_lookup(prototype)
    part_ids = set(parts)

    parameter_map = {item["id"]: item for item in derived["parameters"]}
    for index, item in enumerate(_list(source.get("parameters"))[:CAD_MAX_PARAMETERS]):
        if not isinstance(item, Mapping):
            continue
        normalized = _normalize_parameter(item, index, part_ids)
        if normalized:
            parameter_map[normalized["id"]] = normalized

    body_map = {item["id"]: item for item in derived["bodies"]}
    for index, item in enumerate(_list(source.get("bodies"))[:CAD_MAX_BODIES]):
        if not isinstance(item, Mapping):
            continue
        part_id = str(item.get("part_id") or "")
        if part_id not in part_ids:
            continue
        body_id = _slug(item.get("id"), f"body_{part_id or index + 1}")
        body_map[body_id] = {
            **dict(item),
            "id": body_id,
            "name": str(item.get("name") or parts[part_id].get("name") or body_id),
            "part_id": part_id,
            "component_id": str(item.get("component_id") or ""),
            "material": str(item.get("material") or ""),
            "feature_ids": _unique_strings(item.get("feature_ids"), 100),
            "visible": item.get("visible") is not False,
            "solid": item.get("solid") is not False,
        }

    body_ids = set(body_map)
    feature_map = {item["id"]: item for item in derived["features"]}
    for index, item in enumerate(_list(source.get("features"))[:CAD_MAX_FEATURES]):
        if not isinstance(item, Mapping):
            continue
        feature_type = str(item.get("type") or "")
        body_id = str(item.get("body_id") or "")
        part_id = str(item.get("part_id") or "")
        if feature_type not in CAD_FEATURE_TYPES or body_id not in body_ids or part_id not in part_ids:
            continue
        feature_id = _slug(item.get("id"), f"feature_{index + 1}")
        feature_map[feature_id] = {
            **dict(item),
            "id": feature_id,
            "name": str(item.get("name") or feature_type.replace("_", " ").title()),
            "type": feature_type,
            "body_id": body_id,
            "part_id": part_id,
            "suppressed": bool(item.get("suppressed")),
            "parameters": _dict(item.get("parameters")),
            "source_component_ids": _unique_strings(item.get("source_component_ids")),
            "source_requirement_ids": _unique_strings(item.get("source_requirement_ids")),
            "description": str(item.get("description") or ""),
        }

    joints: List[Dict[str, Any]] = []
    joint_ids = set()
    for index, item in enumerate([*derived["joints"], *_list(source.get("joints"))][:CAD_MAX_JOINTS * 2]):
        if not isinstance(item, Mapping):
            continue
        parent_id = str(item.get("parent_part_id") or "root_assembly")
        child_id = str(item.get("child_part_id") or "")
        if child_id not in part_ids or (parent_id != "root_assembly" and parent_id not in part_ids):
            continue
        joint_type = str(item.get("type") or "rigid")
        if joint_type not in CAD_JOINT_TYPES:
            joint_type = "rigid"
        joint_id = _slug(item.get("id"), f"joint_{index + 1}")
        if joint_id in joint_ids:
            continue
        joint_ids.add(joint_id)
        joints.append({
            **dict(item),
            "id": joint_id,
            "name": str(item.get("name") or joint_id),
            "type": joint_type,
            "parent_part_id": parent_id,
            "child_part_id": child_id,
            "origin": _vector(item.get("origin")),
            "axis": _vector(item.get("axis"), {"x": 0.0, "y": 0.0, "z": 1.0}),
            "limits": _dict(item.get("limits")),
        })
        if len(joints) >= CAD_MAX_JOINTS:
            break

    feature_ids = set(feature_map)
    for body in body_map.values():
        body["feature_ids"] = [feature_id for feature_id in body.get("feature_ids", []) if feature_id in feature_ids]
        for feature in feature_map.values():
            if feature.get("body_id") == body["id"] and feature["id"] not in body["feature_ids"]:
                body["feature_ids"].append(feature["id"])

    # Model-authored parameter names may legitimately collide with deterministic
    # base-dimension names.  A symbol collision is representational and can be
    # repaired without changing geometry or parameter IDs.  Preserve the first
    # requested symbol, then derive stable suffixes from each parameter ID.
    normalized_parameters = list(parameter_map.values())[:CAD_MAX_PARAMETERS]
    used_symbols: set[str] = set()
    symbol_renames: List[Dict[str, str]] = []
    for parameter in normalized_parameters:
        requested = _symbol(parameter.get("symbol") or parameter.get("name") or parameter.get("id"))
        candidate = requested
        if candidate in used_symbols:
            stable_suffix = _symbol(parameter.get("id") or "parameter")
            candidate = _symbol(f"{requested}_{stable_suffix}")
            ordinal = 2
            while candidate in used_symbols:
                candidate = _symbol(f"{requested}_{stable_suffix}_{ordinal}")
                ordinal += 1
        if candidate != requested:
            symbol_renames.append({
                "parameter_id": str(parameter.get("id") or ""),
                "from": requested,
                "to": candidate,
            })
            parameter["symbol_alias"] = requested
            parameter["symbol_repaired"] = True
        parameter["symbol"] = candidate
        used_symbols.add(candidate)

    history = [dict(item) for item in _list(source.get("history")) if isinstance(item, Mapping)][-40:]
    if symbol_renames:
        history.append({
            "kind": "normalize_parameter_symbols",
            "summary": "Resolved duplicate CAD parameter symbols deterministically.",
            "renames": symbol_renames,
        })
        history = history[-40:]

    return {
        "version": CAD_MODEL_VERSION,
        "units": CAD_MODEL_UNITS,
        "kernel": "maverick_parametric_ir",
        "design_mode": "parametric",
        "parameters": normalized_parameters,
        "sketches": [dict(item) for item in _list(source.get("sketches")) if isinstance(item, Mapping)][:120],
        "bodies": list(body_map.values())[:CAD_MAX_BODIES],
        "features": list(feature_map.values())[:CAD_MAX_FEATURES],
        "joints": joints,
        "exports": {**derived["exports"], **_dict(source.get("exports")), "native_brep": False},
        "capabilities": {**derived["capabilities"], **_dict(source.get("capabilities")), "native_kernel": False},
        "revision": max(1, int(_finite(source.get("revision"), 1))),
        "history": history,
    }


def validate_cad_model(model: Any, prototype: Mapping[str, Any]) -> Dict[str, Any]:
    source = _dict(model)
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []
    if int(_finite(source.get("version"), 0)) != CAD_MODEL_VERSION:
        errors.append({"code": "CAD.UNSUPPORTED_VERSION", "message": "Unsupported Maverick CAD model version."})
    if source.get("units") != CAD_MODEL_UNITS:
        errors.append({"code": "CAD.INVALID_UNITS", "message": "Maverick CAD model units must be millimeters."})
    parts = _part_lookup(prototype)
    part_ids = set(parts)

    parameter_ids = set()
    symbols = set()
    for item in _list(source.get("parameters")):
        if not isinstance(item, Mapping):
            errors.append({"code": "CAD.INVALID_PARAMETER", "message": "Every CAD parameter must be an object."})
            continue
        parameter_id = str(item.get("id") or "")
        if not parameter_id or parameter_id in parameter_ids:
            errors.append({"code": "CAD.DUPLICATE_PARAMETER", "parameter_id": parameter_id, "message": "CAD parameter IDs must be unique."})
        parameter_ids.add(parameter_id)
        symbol = str(item.get("symbol") or "")
        if not symbol or symbol in symbols:
            errors.append({"code": "CAD.DUPLICATE_SYMBOL", "parameter_id": parameter_id, "message": "CAD parameter symbols must be unique and non-empty."})
        symbols.add(symbol)
        if not math.isfinite(_finite(item.get("value"), math.nan)):
            errors.append({"code": "CAD.NONFINITE_PARAMETER", "parameter_id": parameter_id, "message": "CAD parameter value must be finite."})
        target = _dict(item.get("target"))
        if target.get("kind") == "part_dimension":
            if str(target.get("part_id") or "") not in part_ids or str(target.get("axis") or "") not in {"x", "y", "z"}:
                errors.append({"code": "CAD.INVALID_PARAMETER_TARGET", "parameter_id": parameter_id, "message": "Dimension parameter target is invalid."})
            elif _finite(item.get("value"), 0.0) <= 0:
                errors.append({"code": "CAD.NONPOSITIVE_DIMENSION", "parameter_id": parameter_id, "message": "CAD dimensions must be positive."})

    body_ids = set()
    for body in _list(source.get("bodies")):
        if not isinstance(body, Mapping):
            errors.append({"code": "CAD.INVALID_BODY", "message": "Every CAD body must be an object."})
            continue
        body_id = str(body.get("id") or "")
        if not body_id or body_id in body_ids:
            errors.append({"code": "CAD.DUPLICATE_BODY", "body_id": body_id, "message": "CAD body IDs must be unique."})
        body_ids.add(body_id)
        if str(body.get("part_id") or "") not in part_ids:
            errors.append({"code": "CAD.MISSING_PART", "body_id": body_id, "message": "CAD body must reference a Virtual Prototype part."})

    feature_ids = set()
    for feature in _list(source.get("features")):
        if not isinstance(feature, Mapping):
            errors.append({"code": "CAD.INVALID_FEATURE", "message": "Every CAD feature must be an object."})
            continue
        feature_id = str(feature.get("id") or "")
        if not feature_id or feature_id in feature_ids:
            errors.append({"code": "CAD.DUPLICATE_FEATURE", "feature_id": feature_id, "message": "CAD feature IDs must be unique."})
        feature_ids.add(feature_id)
        if feature.get("type") not in CAD_FEATURE_TYPES:
            errors.append({"code": "CAD.INVALID_FEATURE_TYPE", "feature_id": feature_id, "message": f"Unsupported CAD feature type {feature.get('type')}."})
        if str(feature.get("body_id") or "") not in body_ids:
            errors.append({"code": "CAD.MISSING_BODY", "feature_id": feature_id, "message": "CAD feature references a missing body."})
        if str(feature.get("part_id") or "") not in part_ids:
            errors.append({"code": "CAD.MISSING_FEATURE_PART", "feature_id": feature_id, "message": "CAD feature references a missing part."})
        if feature.get("type") in {"fillet", "chamfer", "shell", "loft", "sweep"}:
            advisories.append({"code": "CAD.EXPORT_KERNEL_REVIEW", "feature_id": feature_id, "message": "Advanced feature selection should be visually reviewed after export into a native CAD kernel."})

    for body in _list(source.get("bodies")):
        if not isinstance(body, Mapping):
            continue
        missing = [value for value in _unique_strings(body.get("feature_ids")) if value not in feature_ids]
        if missing:
            errors.append({"code": "CAD.BODY_FEATURE_MISSING", "body_id": body.get("id"), "feature_ids": missing, "message": "CAD body references missing timeline features."})

    for joint in _list(source.get("joints")):
        if not isinstance(joint, Mapping):
            errors.append({"code": "CAD.INVALID_JOINT", "message": "Every CAD joint must be an object."})
            continue
        if joint.get("type") not in CAD_JOINT_TYPES:
            errors.append({"code": "CAD.INVALID_JOINT_TYPE", "joint_id": joint.get("id"), "message": "Unsupported CAD joint type."})
        parent_id = str(joint.get("parent_part_id") or "root_assembly")
        child_id = str(joint.get("child_part_id") or "")
        if child_id not in part_ids or (parent_id != "root_assembly" and parent_id not in part_ids):
            errors.append({"code": "CAD.INVALID_JOINT_PART", "joint_id": joint.get("id"), "message": "CAD joint references a missing part."})

    if not source.get("capabilities", {}).get("native_kernel"):
        advisories.append({
            "code": "CAD.NO_NATIVE_BREP_KERNEL",
            "message": "Maverick stores an editable parametric program and exports it to native CAD; in-browser geometry remains a preview rather than a production B-Rep.",
        })
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "advisories": advisories,
        "counts": {"errors": len(errors), "warnings": len(warnings), "advisories": len(advisories)},
    }


def _sync_parameter(model: Dict[str, Any], part_id: str, axis: str, value: float) -> None:
    for parameter in model.get("parameters", []):
        target = _dict(parameter.get("target"))
        if target.get("kind") == "part_dimension" and target.get("part_id") == part_id and target.get("axis") == axis:
            parameter["value"] = round(float(value), 6)
            parameter["expression"] = ""


def _part_mutable(prototype: Dict[str, Any], part_id: str) -> Dict[str, Any] | None:
    for part in prototype.get("parts", []):
        if isinstance(part, dict) and str(part.get("id") or "") == part_id:
            return part
    return None


def apply_cad_operations(prototype: Mapping[str, Any], operations: Sequence[Mapping[str, Any]], *, intent_summary: str = "") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    next_prototype = deepcopy(dict(prototype))
    next_prototype["cad_model"] = normalize_cad_model(next_prototype.get("cad_model"), next_prototype)
    model = next_prototype["cad_model"]
    changed_paths: List[str] = []
    rejected: List[Dict[str, Any]] = []

    for index, raw in enumerate(list(operations)[:40]):
        op = _dict(raw)
        op_name = str(op.get("op") or "")
        if op_name not in CAD_PATCH_OPS:
            rejected.append({"index": index, "reason": "unsupported_operation", "operation": op_name})
            continue
        if op_name == "set_parameter":
            parameter_id = str(op.get("parameter_id") or "")
            parameter_name = str(op.get("name") or "")
            parameter = next((item for item in model["parameters"] if item.get("id") == parameter_id or (parameter_name and item.get("name") == parameter_name)), None)
            if not parameter or parameter.get("locked"):
                rejected.append({"index": index, "reason": "parameter_missing_or_locked", "operation": op_name})
                continue
            value = _finite(op.get("value"), math.nan)
            target = _dict(parameter.get("target"))
            if not math.isfinite(value) or (target.get("kind") == "part_dimension" and value <= 0):
                rejected.append({"index": index, "reason": "invalid_parameter_value", "operation": op_name})
                continue
            parameter["value"] = round(value, 6)
            parameter["expression"] = str(op.get("expression") or "")
            if target.get("kind") == "part_dimension":
                part = _part_mutable(next_prototype, str(target.get("part_id") or ""))
                axis = str(target.get("axis") or "")
                if part and axis in {"x", "y", "z"}:
                    part.setdefault("dimensions", {})[axis] = value
                    changed_paths.append(f"parts.{part['id']}.dimensions.{axis}")
            changed_paths.append(f"cad_model.parameters.{parameter['id']}.value")
        elif op_name == "set_part_dimensions":
            part_id = str(op.get("part_id") or "")
            part = _part_mutable(next_prototype, part_id)
            dimensions = _dict(op.get("dimensions"))
            if not part or not dimensions:
                rejected.append({"index": index, "reason": "missing_part_or_dimensions", "operation": op_name})
                continue
            for axis in ("x", "y", "z"):
                if axis not in dimensions:
                    continue
                value = _finite(dimensions.get(axis), -1.0)
                if value <= 0:
                    rejected.append({"index": index, "reason": f"invalid_{axis}_dimension", "operation": op_name})
                    break
                part.setdefault("dimensions", {})[axis] = value
                _sync_parameter(model, part_id, axis, value)
                changed_paths.extend([f"parts.{part_id}.dimensions.{axis}", f"cad_model.parameters.param_{part_id}_{axis}.value"])
        elif op_name in {"move_part", "rotate_part"}:
            part_id = str(op.get("part_id") or "")
            part = _part_mutable(next_prototype, part_id)
            vector_key = "position" if op_name == "move_part" else "rotation"
            values = _vector(op.get(vector_key) or op.get("value"))
            if not part:
                rejected.append({"index": index, "reason": "missing_part", "operation": op_name})
                continue
            part.setdefault("transform", {}).setdefault(vector_key, {}).update(values)
            for feature in model["features"]:
                if feature.get("part_id") == part_id and feature.get("type") == "transform":
                    feature.setdefault("parameters", {})["position" if vector_key == "position" else "rotation_deg"] = values
            changed_paths.append(f"parts.{part_id}.transform.{vector_key}")
        elif op_name == "set_material":
            body_id = str(op.get("body_id") or "")
            body = next((item for item in model["bodies"] if item.get("id") == body_id), None)
            if not body:
                rejected.append({"index": index, "reason": "missing_body", "operation": op_name})
                continue
            body["material"] = str(op.get("material") or "")
            changed_paths.append(f"cad_model.bodies.{body_id}.material")
        elif op_name in {"add_feature", "update_feature", "suppress_feature"}:
            if op_name == "add_feature":
                feature = _dict(op.get("feature"))
                feature_type = str(feature.get("type") or "")
                body_id = str(feature.get("body_id") or "")
                body = next((item for item in model["bodies"] if item.get("id") == body_id), None)
                part_id = str(feature.get("part_id") or (body or {}).get("part_id") or "")
                if feature_type not in CAD_FEATURE_TYPES or not body or not _part_mutable(next_prototype, part_id):
                    rejected.append({"index": index, "reason": "invalid_feature", "operation": op_name})
                    continue
                feature_id = _slug(feature.get("id"), f"feature_{body_id}_{len(model['features']) + 1}")
                if any(item.get("id") == feature_id for item in model["features"]):
                    rejected.append({"index": index, "reason": "duplicate_feature_id", "operation": op_name})
                    continue
                normalized = {
                    "id": feature_id,
                    "name": str(feature.get("name") or feature_type.replace("_", " ").title()),
                    "type": feature_type,
                    "body_id": body_id,
                    "part_id": part_id,
                    "suppressed": False,
                    "parameters": _dict(feature.get("parameters")),
                    "source_component_ids": _unique_strings(feature.get("source_component_ids") or _part_mutable(next_prototype, part_id).get("source_component_ids")),
                    "source_requirement_ids": _unique_strings(feature.get("source_requirement_ids") or _part_mutable(next_prototype, part_id).get("requirement_ids")),
                    "description": str(feature.get("description") or ""),
                }
                model["features"].append(normalized)
                body.setdefault("feature_ids", []).append(feature_id)
                changed_paths.append(f"cad_model.features.{feature_id}")
            else:
                feature_id = str(op.get("feature_id") or "")
                feature = next((item for item in model["features"] if item.get("id") == feature_id), None)
                if not feature:
                    rejected.append({"index": index, "reason": "missing_feature", "operation": op_name})
                    continue
                if op_name == "suppress_feature":
                    feature["suppressed"] = bool(op.get("suppressed", True))
                else:
                    updates = _dict(op.get("updates"))
                    for key in ("name", "description", "parameters"):
                        if key in updates:
                            feature[key] = _dict(updates[key]) if key == "parameters" else str(updates[key])
                changed_paths.append(f"cad_model.features.{feature_id}")
        elif op_name == "rename_body":
            body_id = str(op.get("body_id") or "")
            body = next((item for item in model["bodies"] if item.get("id") == body_id), None)
            name = str(op.get("name") or "").strip()
            if not body or not name:
                rejected.append({"index": index, "reason": "missing_body_or_name", "operation": op_name})
                continue
            body["name"] = name[:120]
            changed_paths.append(f"cad_model.bodies.{body_id}.name")
        elif op_name == "add_joint":
            joint = _dict(op.get("joint"))
            parent_id = str(joint.get("parent_part_id") or "root_assembly")
            child_id = str(joint.get("child_part_id") or "")
            part_ids = set(_part_lookup(next_prototype))
            joint_type = str(joint.get("type") or "rigid")
            if child_id not in part_ids or (parent_id != "root_assembly" and parent_id not in part_ids) or joint_type not in CAD_JOINT_TYPES:
                rejected.append({"index": index, "reason": "invalid_joint", "operation": op_name})
                continue
            joint_id = _slug(joint.get("id"), f"joint_{parent_id}_{child_id}_{len(model['joints']) + 1}")
            if any(item.get("id") == joint_id for item in model["joints"]):
                rejected.append({"index": index, "reason": "duplicate_joint_id", "operation": op_name})
                continue
            model["joints"].append({
                "id": joint_id,
                "name": str(joint.get("name") or joint_id),
                "type": joint_type,
                "parent_part_id": parent_id,
                "child_part_id": child_id,
                "origin": _vector(joint.get("origin")),
                "axis": _vector(joint.get("axis"), {"x": 0.0, "y": 0.0, "z": 1.0}),
                "limits": _dict(joint.get("limits")),
                "source": "cad_agent",
            })
            changed_paths.append(f"cad_model.joints.{joint_id}")

    model["revision"] = max(1, int(_finite(model.get("revision"), 1))) + (1 if changed_paths else 0)
    if changed_paths:
        model.setdefault("history", []).append({
            "revision": model["revision"],
            "intent_summary": str(intent_summary or "CAD patch")[:240],
            "changed_paths": changed_paths[:100],
        })
        model["history"] = model["history"][-40:]
    validation = validate_cad_model(model, next_prototype)
    return next_prototype, {
        "applied": bool(changed_paths) and validation["valid"],
        "changed_paths": changed_paths,
        "rejected_operations": rejected,
        "validation": validation,
        "revision": model["revision"],
    }


def _py(value: Any) -> str:
    return repr(value)


def fusion360_python(prototype: Mapping[str, Any]) -> str:
    model = normalize_cad_model(_dict(prototype).get("cad_model"), prototype)
    parameters = {item["id"]: item for item in model["parameters"]}
    parts = _part_lookup(prototype)
    extra_features = [
        feature for feature in model["features"]
        if not feature.get("suppressed") and feature.get("type") not in {"primitive_box", "primitive_cylinder", "primitive_sphere", "primitive_cone", "primitive_ring", "primitive_capsule", "transform"}
    ]
    payload = json.dumps({"cad_model": model, "parts": list(parts.values())}, ensure_ascii=False, separators=(",", ":"))
    lines = [
        '"""Generated by Maverick CAD Workspace. Run as a Fusion 360 Python script/add-in.',
        "The script creates editable components, sketches, extrusions, named parameters, and assembly occurrences.",
        'Advanced edge selections are intentionally emitted as reviewable TODOs instead of unsafe guessed indices."""',
        "import adsk.core, adsk.fusion, math, json, traceback",
        f"MAVERICK_PAYLOAD = json.loads({_py(payload)})",
        "",
        "def mm(value):",
        "    return adsk.core.ValueInput.createByString(f'{float(value)} mm')",
        "",
        "def deg(value):",
        "    return float(value) * math.pi / 180.0",
        "",
        "def _set_expression(dimension, expression):",
        "    if dimension and dimension.parameter: dimension.parameter.expression = expression",
        "",
        "def create_box(comp, name, width_expr, depth_expr, height_expr, width, depth):",
        "    sketch = comp.sketches.add(comp.xYConstructionPlane)",
        "    sketch.name = f'{name} sketch'",
        "    rectangle = sketch.sketchCurves.sketchLines.addCenterPointRectangle(adsk.core.Point3D.create(0, 0, 0), adsk.core.Point3D.create(width / 20.0, depth / 20.0, 0))",
        "    horizontal = max((rectangle.item(i) for i in range(rectangle.count)), key=lambda line: abs(line.endSketchPoint.geometry.x - line.startSketchPoint.geometry.x))",
        "    vertical = max((rectangle.item(i) for i in range(rectangle.count)), key=lambda line: abs(line.endSketchPoint.geometry.y - line.startSketchPoint.geometry.y))",
        "    h_dim = sketch.sketchDimensions.addDistanceDimension(horizontal.startSketchPoint, horizontal.endSketchPoint, adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation, adsk.core.Point3D.create(0, -depth / 15.0, 0))",
        "    v_dim = sketch.sketchDimensions.addDistanceDimension(vertical.startSketchPoint, vertical.endSketchPoint, adsk.fusion.DimensionOrientations.VerticalDimensionOrientation, adsk.core.Point3D.create(-width / 15.0, 0, 0))",
        "    _set_expression(h_dim, width_expr); _set_expression(v_dim, depth_expr)",
        "    if sketch.profiles.count == 0: raise RuntimeError(f'No profile for {name}')",
        "    ext_input = comp.features.extrudeFeatures.createInput(sketch.profiles.item(0), adsk.fusion.FeatureOperations.NewBodyFeatureOperation)",
        "    ext_input.setSymmetricExtent(adsk.core.ValueInput.createByString(height_expr), True)",
        "    feature = comp.features.extrudeFeatures.add(ext_input)",
        "    feature.name = f'{name} base'",
        "    feature.bodies.item(0).name = name",
        "    return feature.bodies.item(0)",
        "",
        "def create_cylinder(comp, name, diameter_expr, height_expr, diameter):",
        "    sketch = comp.sketches.add(comp.xYConstructionPlane)",
        "    sketch.name = f'{name} sketch'",
        "    circle = sketch.sketchCurves.sketchCircles.addByCenterRadius(adsk.core.Point3D.create(0, 0, 0), diameter / 20.0)",
        "    diameter_dim = sketch.sketchDimensions.addDiameterDimension(circle, adsk.core.Point3D.create(diameter / 12.0, 0, 0))",
        "    _set_expression(diameter_dim, diameter_expr)",
        "    ext_input = comp.features.extrudeFeatures.createInput(sketch.profiles.item(0), adsk.fusion.FeatureOperations.NewBodyFeatureOperation)",
        "    ext_input.setSymmetricExtent(adsk.core.ValueInput.createByString(height_expr), True)",
        "    feature = comp.features.extrudeFeatures.add(ext_input)",
        "    feature.name = f'{name} base'",
        "    feature.bodies.item(0).name = name",
        "    return feature.bodies.item(0)",
        "",
        "def create_ring(comp, name, outer_expr, inner_expr, height_expr, outer_diameter):",
        "    sketch = comp.sketches.add(comp.xYConstructionPlane)",
        "    circles = sketch.sketchCurves.sketchCircles",
        "    outer = circles.addByCenterRadius(adsk.core.Point3D.create(0, 0, 0), outer_diameter / 20.0)",
        "    inner = circles.addByCenterRadius(adsk.core.Point3D.create(0, 0, 0), outer_diameter * 0.35 / 20.0)",
        "    _set_expression(sketch.sketchDimensions.addDiameterDimension(outer, adsk.core.Point3D.create(outer_diameter / 12.0, 0, 0)), outer_expr)",
        "    _set_expression(sketch.sketchDimensions.addDiameterDimension(inner, adsk.core.Point3D.create(outer_diameter / 20.0, 0, 0)), inner_expr)",
        "    profile = min((sketch.profiles.item(i) for i in range(sketch.profiles.count)), key=lambda p: p.areaProperties().area)",
        "    ext_input = comp.features.extrudeFeatures.createInput(profile, adsk.fusion.FeatureOperations.NewBodyFeatureOperation)",
        "    ext_input.setSymmetricExtent(adsk.core.ValueInput.createByString(height_expr), True)",
        "    feature = comp.features.extrudeFeatures.add(ext_input)",
        "    feature.bodies.item(0).name = name",
        "    return feature.bodies.item(0)",
        "",
        "def apply_hole(comp, feature):",
        "    params = feature.get('parameters', {}); position = params.get('position', {})",
        "    diameter = float(params.get('diameter_mm', 3.0)); depth = float(params.get('depth_mm', 1000.0))",
        "    sketch = comp.sketches.add(comp.xYConstructionPlane); sketch.name = feature.get('name', 'Hole sketch')",
        "    sketch.sketchCurves.sketchCircles.addByCenterRadius(adsk.core.Point3D.create(float(position.get('x',0))/10.0, float(position.get('y',0))/10.0, 0), diameter/20.0)",
        "    if sketch.profiles.count == 0: raise RuntimeError(f\"No hole profile for {feature.get('id')}\")",
        "    cut_input = comp.features.extrudeFeatures.createInput(sketch.profiles.item(0), adsk.fusion.FeatureOperations.CutFeatureOperation)",
        "    cut_input.setSymmetricExtent(mm(depth), True)",
        "    cut = comp.features.extrudeFeatures.add(cut_input); cut.name = feature.get('name', 'Maverick hole')",
        "    return cut",
        "",
        "def transform_occurrence(occurrence, transform):",
        "    p = transform.get('position', {})",
        "    r = transform.get('rotation', {})",
        "    matrix = adsk.core.Matrix3D.create()",
        "    matrix.translation = adsk.core.Vector3D.create(float(p.get('x', 0)) / 10.0, float(p.get('y', 0)) / 10.0, float(p.get('z', 0)) / 10.0)",
        "    # Apply rotations around world origin before translation; review nontrivial assembly axes visually.",
        "    for axis, angle in ((adsk.core.Vector3D.create(1,0,0), r.get('x',0)), (adsk.core.Vector3D.create(0,1,0), r.get('y',0)), (adsk.core.Vector3D.create(0,0,1), r.get('z',0))):",
        "        if abs(float(angle)) > 1e-9:",
        "            rot = adsk.core.Matrix3D.create(); rot.setToRotation(deg(angle), axis, adsk.core.Point3D.create(0,0,0)); matrix.transformBy(rot)",
        "    occurrence.transform = matrix",
        "",
        "def run(context):",
        "    app = adsk.core.Application.get(); ui = app.userInterface",
        "    try:",
        "        design = adsk.fusion.Design.cast(app.activeProduct)",
        "        if not design: raise RuntimeError('Open or create a Fusion design first')",
        "        root = design.rootComponent",
        "        user_params = design.userParameters",
        "        for parameter in MAVERICK_PAYLOAD['cad_model']['parameters']:",
        "            symbol = parameter['symbol']; expression = parameter.get('expression') or f\"{parameter['value']} {parameter.get('unit','mm')}\"",
        "            existing = user_params.itemByName(symbol)",
        "            if existing: existing.expression = expression",
        "            else: user_params.add(symbol, adsk.core.ValueInput.createByString(expression), parameter.get('unit','mm'), parameter.get('description',''))",
        "        body_by_part = {}; component_by_part = {}",
        "        parameter_by_part_axis = {}",
        "        for parameter in MAVERICK_PAYLOAD['cad_model']['parameters']:",
        "            target = parameter.get('target', {})",
        "            if target.get('kind') == 'part_dimension': parameter_by_part_axis[(target.get('part_id'), target.get('axis'))] = parameter['symbol']",
        "        for part in MAVERICK_PAYLOAD['parts']:",
        "            occurrence = root.occurrences.addNewComponent(adsk.core.Matrix3D.create())",
        "            comp = occurrence.component; comp.name = part.get('name') or part['id']",
        "            d = part.get('dimensions', {}); primitive = part.get('primitive', 'box'); pid = part['id']",
        "            x_expr = parameter_by_part_axis.get((pid,'x'), f\"{float(d.get('x',1))} mm\")",
        "            y_expr = parameter_by_part_axis.get((pid,'y'), f\"{float(d.get('y',1))} mm\")",
        "            z_expr = parameter_by_part_axis.get((pid,'z'), f\"{float(d.get('z',1))} mm\")",
        "            if primitive in ('cylinder','motor','wheel'):",
        "                diameter_expr = x_expr if float(d.get('x',1)) >= float(d.get('z',1)) else z_expr",
        "                body = create_cylinder(comp, comp.name, diameter_expr, y_expr, max(float(d.get('x',1)), float(d.get('z',1))))",
        "            elif primitive == 'ring':",
        "                outer_expr = x_expr if float(d.get('x',1)) >= float(d.get('z',1)) else z_expr",
        "                body = create_ring(comp, comp.name, outer_expr, f'({outer_expr}) * 0.35', y_expr, max(float(d.get('x',1)), float(d.get('z',1))))",
        "            else: body = create_box(comp, comp.name, x_expr, y_expr, z_expr, float(d.get('x',1)), float(d.get('y',1)))",
        "            transform_occurrence(occurrence, part.get('transform', {})); body_by_part[pid] = body; component_by_part[pid] = comp",
        "        # Apply topology-stable feature types directly; retain advanced selection intent for review.",
        f"        advanced_features = {_py(extra_features)}",
        "        deferred = []",
        "        for feature in advanced_features:",
        "            if feature.get('type') == 'hole' and feature.get('part_id') in component_by_part: apply_hole(component_by_part[feature['part_id']], feature)",
        "            else: deferred.append(feature); print('Maverick feature review:', feature['id'], feature['type'], feature.get('parameters', {}))",
        "        print(f\"Maverick created {len(body_by_part)} editable parametric components, applied {len(advanced_features)-len(deferred)} stable features, and retained {len(deferred)} topology-review instructions.\")",
        "    except Exception:",
        "        if ui: ui.messageBox('Maverick CAD export failed:\\n' + traceback.format_exc())",
        "        raise",
        "",
    ]
    return "\n".join(lines)


def openscad_source(prototype: Mapping[str, Any]) -> str:
    model = normalize_cad_model(_dict(prototype).get("cad_model"), prototype)
    parts = [dict(item) for item in _list(prototype.get("parts")) if isinstance(item, Mapping)]
    lines = [
        "// Generated by Maverick CAD Workspace",
        "// Editable parametric preview. Export the accompanying Fusion 360 script for a native feature timeline.",
        "$fn = 64;",
        "",
    ]
    for parameter in model["parameters"]:
        lines.append(f"{_symbol(parameter['symbol'])} = {float(parameter['value']):.6g}; // {parameter.get('label','')}")
    lines.extend(["", "module rounded_box(size=[10,10,10], r=2) {", "  minkowski() { cube([max(0.01,size[0]-2*r), max(0.01,size[1]-2*r), max(0.01,size[2]-2*r)], center=true); sphere(r=r); }", "}", ""])
    feature_by_part: Dict[str, List[Mapping[str, Any]]] = {}
    for feature in model["features"]:
        if not feature.get("suppressed"):
            feature_by_part.setdefault(str(feature.get("part_id") or ""), []).append(feature)
    for part in parts:
        part_id = str(part.get("id") or "part")
        safe = _symbol(part_id)
        d = _dict(part.get("dimensions"))
        px, py, pz = (f"{safe}_{name}" for name in ("width", "depth", "height"))
        primitive = str(part.get("primitive") or "box")
        lines.append(f"module part_{safe}() {{")
        holes = [f for f in feature_by_part.get(part_id, []) if f.get("type") == "hole"]
        if holes:
            lines.append("  difference() {")
            indent = "    "
        else:
            indent = "  "
        if primitive in {"cylinder", "motor", "wheel"}:
            lines.append(f"{indent}rotate([90,0,0]) cylinder(d=max({px},{pz}), h={py}, center=true);")
        elif primitive == "ring":
            lines.append(f"{indent}rotate([90,0,0]) difference() {{ cylinder(d=max({px},{pz}), h={py}, center=true); cylinder(d=max({px},{pz})*0.35, h={py}+1, center=true); }}")
        elif primitive == "sphere":
            lines.append(f"{indent}scale([{px}/2,{py}/2,{pz}/2]) sphere(r=1);")
        elif primitive == "cone":
            lines.append(f"{indent}cylinder(d1={px}, d2=max(0.1,{px}*0.25), h={pz}, center=true);")
        elif primitive == "rounded_box":
            lines.append(f"{indent}rounded_box([{px},{py},{pz}], min(4,min({px},{py},{pz})/8));")
        else:
            lines.append(f"{indent}cube([{px},{py},{pz}], center=true);")
        for feature in holes:
            p = _dict(feature.get("parameters")); pos = _vector(p.get("position")); diameter = _positive(p.get("diameter_mm"), 3.0); depth = _positive(p.get("depth_mm"), max(_positive(d.get("z"), 1.0), 1.0) + 2)
            lines.append(f"    translate([{pos['x']:.6g},{pos['y']:.6g},{pos['z']:.6g}]) cylinder(d={diameter:.6g}, h={depth:.6g}, center=true);")
        if holes:
            lines.append("  }")
        lines.append("}")
        transform = _dict(part.get("transform")); position = _vector(transform.get("position")); rotation = _vector(transform.get("rotation"))
        lines.append(f"translate([{position['x']:.6g},{position['y']:.6g},{position['z']:.6g}]) rotate([{rotation['x']:.6g},{rotation['y']:.6g},{rotation['z']:.6g}]) part_{safe}();")
        lines.append("")
    return "\n".join(lines)


def build_cad_export_zip(prototype: Mapping[str, Any]) -> bytes:
    normalized = deepcopy(dict(prototype))
    normalized["cad_model"] = normalize_cad_model(normalized.get("cad_model"), normalized)
    validation = validate_cad_model(normalized["cad_model"], normalized)
    readme = textwrap.dedent(f"""
        Maverick CAD Workspace Export
        =============================

        This package contains an editable parametric CAD program derived from the canonical
        Maverick Architecture and Virtual Prototype.

        Files
        -----
        - maverick-cad.json: canonical Maverick CAD IR with parameters, bodies, feature history, and joints.
        - fusion360/maverick_fusion360.py: Fusion 360 Python script that creates editable components,
          sketches, extrusions, user parameters, and assembly transforms.
        - openscad/model.scad: editable OpenSCAD representation for rapid iteration and mesh export.
        - validation.json: deterministic CAD validation results.

        Important boundary
        ------------------
        Maverick is CAD-adjacent in-browser: it owns the parametric program, architecture traceability,
        patch review, and export. Native B-Rep regeneration and topology-specific edge selection occur
        in the destination CAD kernel. Review advanced fillet/chamfer/shell selections after export.

        CAD revision: {normalized['cad_model'].get('revision', 1)}
        Validation: {'PASS' if validation.get('valid') else 'BLOCKED'}
    """).strip() + "\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("maverick-cad.json", json.dumps(normalized, indent=2, ensure_ascii=False))
        archive.writestr("fusion360/maverick_fusion360.py", fusion360_python(normalized))
        archive.writestr("openscad/model.scad", openscad_source(normalized))
        archive.writestr("validation.json", json.dumps(validation, indent=2, ensure_ascii=False))
        archive.writestr("README_CAD.txt", readme)
    return buffer.getvalue()

from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_file, stream_with_context

from domain.system_model import migrate_architecture_to_system_model
from architecture.canonical_access import canonical_generation_allowed, canonical_gate_failure, downstream_conversion_projection
from llm import call_llm_json, parse_json_from_llm

software_workspace_bp = Blueprint("software_workspace", __name__)

REQUIRED_PROJECT_FILES = ("maverick-system.json",)
FIRMWARE_MODEL_VERSION = 1
MAX_CANONICAL_FILES = 24
MAX_CANONICAL_FILE_CHARS = 120_000


def _mark_firmware_workspace_draft(workspace: dict, source_architecture: dict, conversion_authority: str) -> dict:
    """Downgrade a generated firmware projection derived from a blocked architecture.

    The files remain visible/editable, but both the workspace and its embedded
    Maverick manifest must state that the artifact is a draft and cannot be
    promoted as the current canonical firmware revision.
    """
    workspace = deepcopy(_dict(workspace))
    workspace["artifact_type"] = "firmware_draft_model"
    workspace["generation_mode"] = "working_architecture_draft"
    workspace["canonical_status"] = "draft"
    workspace["preview_only"] = True
    workspace["can_commit"] = False
    workspace["artifact_conversion_authority"] = conversion_authority
    workspace["source_architecture_blockers"] = deepcopy(_list(source_architecture.get("structural_blockers")))
    files = _dict(workspace.get("files"))
    manifest_text = files.get("maverick-system.json")
    if manifest_text:
        try:
            manifest = json.loads(str(manifest_text))
            if isinstance(manifest, dict):
                manifest["artifact_type"] = "firmware_draft_model"
                manifest["generation_mode"] = "working_architecture_draft"
                manifest["canonical_status"] = "draft"
                manifest["can_commit"] = False
                manifest["artifact_conversion_authority"] = conversion_authority
                manifest["source_architecture_blocker_count"] = len(workspace["source_architecture_blockers"])
                files["maverick-system.json"] = json.dumps(manifest, indent=2) + "\n"
                workspace["files"] = files
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return workspace

CANONICAL_FIRMWARE_SYSTEM_PROMPT = r"""
You are Maverick's Canonical Firmware Agent. The supplied system model is the
authoritative multidisciplinary project state. Produce one reviewable firmware
artifact whose source files are a projection of that model—not a generic rover,
drone, or ESP32 template.

Return exactly one JSON object:
{
  "project_name": "stable-kebab-name",
  "project_type": "platformio|embedded_cpp|python|betaflight_config|configuration_bundle",
  "summary": "what this firmware/configuration implements",
  "target": {
    "controller_component_ids": ["canonical_component_id"],
    "platform": "actual platform or stock firmware",
    "board": "actual board/MCU when known",
    "framework": "actual framework/configuration system",
    "validation_command": "best local validation command"
  },
  "modules": [
    {
      "id": "stable_module_id",
      "name": "...",
      "purpose": "...",
      "source_ids": ["canonical requirement/component/interface/parameter ids"],
      "file_paths": ["path"]
    }
  ],
  "files": [
    {
      "path": "relative/path",
      "content": "complete file contents",
      "source_ids": ["canonical ids that justify this file"]
    }
  ],
  "bindings": [
    {
      "variable": "stable configuration symbol",
      "path": "file containing the value",
      "value": 1.0,
      "unit": "unit or empty",
      "label": "human label",
      "requirement": "why the value exists",
      "source_ids": ["canonical ids"]
    }
  ],
  "assumptions": ["..."],
  "verification_items": [
    {"id":"...","message":"...","source_ids":["canonical ids"],"blocking":true}
  ]
}

Rules:
- Select the implementation style from the actual controller and product. A
  Betaflight flight controller should yield a Betaflight configuration bundle,
  not differential-drive Arduino code. A Linux SBC may yield Python/services.
  A custom MCU may yield PlatformIO or embedded C/C++.
- Use canonical IDs exactly. Every module and file must trace to at least one
  requirement, function, subsystem, component, interface, parameter, decision,
  or verification item.
- Never invent pins, buses, APIs, drivers, voltage thresholds, or algorithms as
  verified facts. Unknown hardware details must be explicit assumptions/TODOs
  and blocking verification items. Fail closed for safety-critical behavior.
- Do not include external desktop tools, chargers, handheld transmitters, or
  ground equipment in onboard firmware unless the system model explicitly
  requires an interface to them.
- Preserve the model's control topology and protocols. Use crossed UART, I2C,
  SPI, CAN, PWM, GPIO, ADC, and RF roles only when represented by canonical
  interfaces or attached evidence.
- Include a concise README explaining target, build/configuration flow, known
  unknowns, and validation. Include complete source/configuration files, not
  prose placeholders.
- The generated artifact must pass locally checkable syntax and manifest validation.
  Keep includes, declarations, namespaces, entry points, and configuration files
  internally consistent. Do not claim hardware behavior is verified merely because
  syntax passes; represent hardware-dependent behavior as explicit verification items.
- Treat the user request as implementation intent only. It may narrow behavior, file
  organization, safety policy, or framework choices, but it may not override or invent
  canonical hardware, requirements, interfaces, pins, protocols, or verified limits.
- Keep the artifact narrow: no more than 24 files, no generated binaries, no
  vendored dependencies, no secrets, no absolute paths, and no prose outside
  the JSON object.
"""

PATCHABLE_VARIABLES = {
    "MAX_MOTOR_CURRENT_A": {
        "path": "include/safety_limits.h",
        "label": "Maximum motor current",
        "unit": "A",
        "reason": "Keeps the drive controller inside the architecture's verified current envelope.",
    },
    "BATTERY_CAPACITY_AH": {
        "path": "include/hardware_config.h",
        "label": "Battery capacity",
        "unit": "Ah",
        "reason": "Keeps runtime estimation tied to the selected architecture battery.",
    },
    "MAX_ACCELERATION_MPS2": {
        "path": "include/safety_limits.h",
        "label": "Maximum acceleration",
        "unit": "m/s^2",
        "reason": "Limits payload shift, wheel slip, and stopping-distance growth.",
    },
    "MAX_SPEED_MPS": {
        "path": "include/safety_limits.h",
        "label": "Maximum speed",
        "unit": "m/s",
        "reason": "Keeps motion inside the architecture's indoor operating assumptions.",
    },
    "MIN_OBSTACLE_DISTANCE_M": {
        "path": "include/safety_limits.h",
        "label": "Minimum obstacle distance",
        "unit": "m",
        "reason": "Sets the conservative stop threshold required by obstacle avoidance.",
    },
    "PAYLOAD_LB": {
        "path": "include/system_requirements.h",
        "label": "Payload requirement",
        "unit": "lb",
        "reason": "Keeps software safety limits tied to the architecture payload requirement.",
    },
    "TARGET_RUNTIME_HOURS": {
        "path": "include/system_requirements.h",
        "label": "Runtime requirement",
        "unit": "hours",
        "reason": "Keeps battery monitoring tied to the requested mission duration.",
    },
    "PROJECT_BUDGET_USD": {
        "path": "include/system_requirements.h",
        "label": "Project budget",
        "unit": "USD",
        "reason": "Preserves the architecture cost ceiling in the generated project metadata.",
    },
}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(*values: Any) -> str:
    chunks: list[str] = []
    for value in values:
        if isinstance(value, (dict, list)):
            try:
                chunks.append(json.dumps(value, sort_keys=True))
            except TypeError:
                chunks.append(str(value))
        elif value is not None:
            chunks.append(str(value))
    return " ".join(chunks)


def _slug(value: str, fallback: str = "maverick-project") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return slug[:64] or fallback



def _firmware_project_name(title: str) -> str:
    lower = str(title or "").lower()
    if "rover" in lower:
        return "rover-firmware"
    if any(token in lower for token in ("drone", "quadcopter", "fpv")):
        return "flight-firmware"
    if "robot" in lower:
        return "robot-firmware"
    base = _slug(title, "maverick")
    words = [word for word in base.split("-") if word][:3]
    return f"{'-'.join(words) or 'maverick'}-firmware"

def _first_number(patterns: list[str], text: str, default: float) -> float:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            return value
    return float(default)


def _spec_number(architecture: dict, keys: tuple[str, ...]) -> float | None:
    system_map = _dict(architecture.get("system_map") or architecture.get("systemMap"))
    for node in _list(system_map.get("nodes")):
        specs = _dict(node.get("specifications"))
        for key in keys:
            value = specs.get(key)
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                return number
    return None


def _architecture_text(architecture: dict) -> str:
    return _text(
        architecture.get("title"),
        architecture.get("summary"),
        architecture.get("assumptions"),
        architecture.get("safety_notes") or architecture.get("safetyNotes"),
        architecture.get("validation_requirements") or architecture.get("validationRequirements"),
        architecture.get("materials"),
        architecture.get("components"),
        architecture.get("system_map") or architecture.get("systemMap"),
    )


def _component_text(component: dict) -> str:
    return _text(
        component.get("id"),
        component.get("label"),
        component.get("type"),
        component.get("role"),
        component.get("voltage"),
        component.get("description"),
        component.get("interfaces"),
        component.get("pins"),
    )


def _material_text(material: dict) -> str:
    return _text(
        material.get("id"), material.get("name"), material.get("exact_part"),
        material.get("why"), material.get("notes"), material.get("category"),
    )


@dataclass(frozen=True)
class SoftwareRequirements:
    project_name: str
    architecture_revision: int
    payload_lb: float
    runtime_hours: float
    budget_usd: float
    battery_capacity_ah: float
    battery_voltage_v: float
    motor_current_a: float
    max_acceleration_mps2: float
    max_speed_mps: float
    min_obstacle_distance_m: float
    min_battery_voltage_v: float
    sensor_count: int
    controller_label: str
    motor_driver_label: str
    obstacle_sensor_label: str


def derive_requirements(architecture: dict) -> SoftwareRequirements:
    architecture = _dict(architecture)
    text = _architecture_text(architecture)
    components = [_dict(item) for item in _list(architecture.get("components"))]
    materials = [_dict(item) for item in _list(architecture.get("materials"))]
    explicit_constants = _dict(_dict(architecture.get("software_configuration")).get("constants"))

    payload_lb = explicit_constants.get("PAYLOAD_LB")
    try:
        payload_lb = float(payload_lb)
    except (TypeError, ValueError):
        payload_lb = _spec_number(architecture, ("payload_lb", "payload_pounds"))
    if payload_lb is None:
        payload_lb = _first_number([r"(\d+(?:\.\d+)?)\s*(?:lb|lbs|pounds?)\b"], text, 20.0)

    runtime_hours = _spec_number(architecture, ("runtime_hours", "hours"))
    if runtime_hours is None:
        runtime_hours = _first_number([r"(\d+(?:\.\d+)?)\s*(?:hour|hours|hr|hrs)\b"], text, 2.0)

    budget_usd = _first_number([
        r"(?:less than|under|below|budget(?: of)?|cost(?:s|ing)?(?: approximately)?)[^\d$]{0,20}\$?\s*(\d+(?:\.\d+)?)",
        r"\$\s*(\d+(?:\.\d+)?)",
    ], text, 1000.0)

    battery_components = [item for item in components if re.search(r"battery|power source", _component_text(item), re.I)]
    battery_materials = [item for item in materials if re.search(r"battery|lifepo4|lipo", _material_text(item), re.I)]
    battery_text = _text(battery_components, battery_materials)
    try:
        battery_capacity_ah = float(explicit_constants.get("BATTERY_CAPACITY_AH"))
    except (TypeError, ValueError):
        battery_capacity_ah = _first_number([r"(\d+(?:\.\d+)?)\s*ah\b"], battery_text, 20.0)
    battery_voltage_v = _first_number([
        r"(\d+(?:\.\d+)?)\s*v(?:olt)?\b",
        r"(\d+(?:\.\d+)?)\s*v\s+nominal",
    ], battery_text, 24.0)

    motor_components = [item for item in components if re.search(r"\bmotor\b", _component_text(item), re.I)]
    driver_components = [item for item in components if re.search(r"driver|h-bridge|smartdrive", _component_text(item), re.I)]
    motor_materials = [item for item in materials if re.search(r"\bmotor\b", _material_text(item), re.I)]
    driver_materials = [item for item in materials if re.search(r"driver|h-bridge|smartdrive", _material_text(item), re.I)]
    motor_text = _text(motor_components, motor_materials)
    driver_text = _text(driver_components, driver_materials)
    motor_power_w = _first_number([r"(\d+(?:\.\d+)?)\s*w\b"], motor_text, 0.0)
    driver_current_a = _first_number([r"(?:2\s*x\s*)?(\d+(?:\.\d+)?)\s*a\b"], driver_text, 30.0)
    computed_motor_current = (motor_power_w / max(battery_voltage_v, 1.0)) * 1.2 if motor_power_w > 0 else driver_current_a * 0.4
    try:
        motor_current_a = float(explicit_constants.get("MAX_MOTOR_CURRENT_A"))
    except (TypeError, ValueError):
        motor_current_a = max(3.0, min(driver_current_a * 0.8, computed_motor_current or 12.0))

    max_speed_mps = _first_number([
        r"(?:maximum|max|limited|speed(?: of| to)?)[^\d]{0,24}(\d+(?:\.\d+)?)\s*m/s",
        r"(\d+(?:\.\d+)?)\s*m/s(?:\s+maximum|\s+max)?",
    ], text, 0.4)
    max_speed_mps = min(max(max_speed_mps, 0.1), 1.5)
    try:
        max_acceleration_mps2 = float(explicit_constants.get("MAX_ACCELERATION_MPS2"))
    except (TypeError, ValueError):
        max_acceleration_mps2 = 1.2
    min_obstacle_distance_m = max(0.35, min(1.5, max_speed_mps * 1.1))
    min_battery_voltage_v = round(battery_voltage_v * 0.82, 1)

    sensor_components = [item for item in components if re.search(r"sensor|tof|lidar|ultrasonic", _component_text(item), re.I)]
    sensor_count = sum(max(1, int(item.get("quantity") or 1)) for item in sensor_components) or 1

    def first_label(items: list[dict], fallback: str) -> str:
        for item in items:
            label = str(item.get("label") or item.get("name") or item.get("exact_part") or "").strip()
            if label:
                return label
        return fallback

    controller_components = [item for item in components if re.search(r"controller|computer|mcu|esp32", _component_text(item), re.I)]
    obstacle_components = [item for item in sensor_components if re.search(r"obstacle|tof|lidar|ultrasonic|distance", _component_text(item), re.I)]

    return SoftwareRequirements(
        project_name=_firmware_project_name(str(architecture.get("title") or "rover-firmware")),
        architecture_revision=max(1, int(architecture.get("architecture_revision") or architecture.get("architectureRevision") or 1)),
        payload_lb=round(payload_lb, 2),
        runtime_hours=round(runtime_hours, 2),
        budget_usd=round(budget_usd, 2),
        battery_capacity_ah=round(battery_capacity_ah, 2),
        battery_voltage_v=round(battery_voltage_v, 2),
        motor_current_a=round(motor_current_a, 2),
        max_acceleration_mps2=round(max_acceleration_mps2, 2),
        max_speed_mps=round(max_speed_mps, 2),
        min_obstacle_distance_m=round(min_obstacle_distance_m, 2),
        min_battery_voltage_v=min_battery_voltage_v,
        sensor_count=sensor_count,
        controller_label=first_label(controller_components, "ESP32 controller"),
        motor_driver_label=first_label(driver_components, "dual motor driver"),
        obstacle_sensor_label=first_label(obstacle_components, "obstacle sensors"),
    )


def _float_literal(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return f"{value:.1f}f"
    return f"{value:.3f}".rstrip("0").rstrip(".") + "f"


def _json_number(value: float) -> int | float:
    return int(value) if abs(value - round(value)) < 1e-9 else value


def build_bindings(requirements: SoftwareRequirements) -> list[dict]:
    source = {
        "MAX_MOTOR_CURRENT_A": (
            requirements.motor_current_a,
            f"Drive current envelope from {requirements.motor_driver_label} and the selected motor power path.",
        ),
        "BATTERY_CAPACITY_AH": (
            requirements.battery_capacity_ah,
            f"Selected architecture battery capacity for the {requirements.runtime_hours:g}-hour runtime requirement.",
        ),
        "MAX_ACCELERATION_MPS2": (
            requirements.max_acceleration_mps2,
            f"Payload stability limit derived from the {requirements.payload_lb:g} lb payload requirement.",
        ),
        "MAX_SPEED_MPS": (
            requirements.max_speed_mps,
            "Indoor operating-speed assumption from the architecture.",
        ),
        "MIN_OBSTACLE_DISTANCE_M": (
            requirements.min_obstacle_distance_m,
            f"Conservative stopping threshold for {requirements.obstacle_sensor_label}.",
        ),
        "PAYLOAD_LB": (
            requirements.payload_lb,
            "User architecture requirement: payload capacity.",
        ),
        "TARGET_RUNTIME_HOURS": (
            requirements.runtime_hours,
            "User architecture requirement: runtime.",
        ),
        "PROJECT_BUDGET_USD": (
            requirements.budget_usd,
            "User architecture requirement: total project budget.",
        ),
    }
    bindings: list[dict] = []
    for variable, (value, requirement) in source.items():
        spec = PATCHABLE_VARIABLES[variable]
        bindings.append({
            "variable": variable,
            "path": spec["path"],
            "value": _json_number(value),
            "unit": spec["unit"],
            "label": spec["label"],
            "requirement": requirement,
        })
    return bindings


def _canonical_system_model(architecture: dict) -> tuple[dict, dict]:
    architecture = _dict(architecture)
    existing = _dict(architecture.get("system_model"))
    if existing:
        diagnostics = _dict(architecture.get("system_model_diagnostics"))
        return existing, diagnostics
    return migrate_architecture_to_system_model(
        architecture,
        revision=max(1, int(architecture.get("system_revision") or architecture.get("architecture_revision") or 1)),
    )


def _compact_canonical_model(system_model: dict, architecture: dict) -> dict:
    collections = (
        "requirements", "functions", "subsystems", "components", "interfaces",
        "parameters", "relationships", "decisions", "evidence", "verification_items",
    )
    compact = {
        "project_id": system_model.get("project_id"),
        "revision": system_model.get("revision"),
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "collections": {},
    }
    limits = {
        "requirements": 40, "functions": 40, "subsystems": 40, "components": 80,
        "interfaces": 120, "parameters": 80, "relationships": 120, "decisions": 40,
        "evidence": 30, "verification_items": 50,
    }
    allowed = {
        "requirements": ("id", "label", "description", "statement", "subject", "operator", "value", "unit", "tolerance", "priority", "verification_method", "acceptance_criteria", "source"),
        "functions": ("id", "label", "summary", "description", "requirement_ids", "component_ids", "interface_ids"),
        "subsystems": ("id", "domain", "kind", "label", "summary", "requirement_ids", "component_ids"),
        "components": ("id", "label", "type", "layer", "role", "description", "part_id", "exact_part", "quantity", "voltage", "pins", "typed_interfaces", "design_ratings", "verification_status", "requirement_ids"),
        "interfaces": ("id", "from_component_id", "to_component_id", "from", "to", "from_pin", "to_pin", "protocol", "kind", "direction", "label", "description", "verification_status", "requirement_ids"),
        "parameters": ("id", "name", "label", "value", "unit", "source", "source_ids", "requirement_ids"),
        "relationships": ("id", "from", "to", "type", "label", "rationale", "requirement_ids"),
        "decisions": ("id", "label", "summary", "rationale", "status", "source_ids", "requirement_ids"),
        "evidence": ("id", "kind", "label", "summary", "source", "subject_ids", "verification_status"),
        "verification_items": ("id", "kind", "label", "requirement", "message", "status", "subject_ids", "requirement_ids", "acceptance_criteria"),
    }
    for collection in collections:
        records = []
        for item in _list(system_model.get(collection))[:limits[collection]]:
            if not isinstance(item, dict):
                continue
            records.append({key: item.get(key) for key in allowed[collection] if item.get(key) not in (None, "", [], {})})
        compact["collections"][collection] = records
    compact["materials"] = [
        {key: item.get(key) for key in ("id", "name", "category", "quantity", "exact_part", "why", "notes") if item.get(key) not in (None, "", [], {})}
        for item in _list(architecture.get("materials"))[:100]
        if isinstance(item, dict)
    ]
    compact["software_configuration"] = _dict(architecture.get("software_configuration"))
    return compact


def _safe_relative_path(value: Any) -> str:
    path = str(value or "").replace("\\", "/").strip().lstrip("/")
    if not path or ".." in Path(path).parts or path.endswith("/"):
        return ""
    return path[:180]


def _canonical_source_ids(value: Any, valid_ids: set[str]) -> list[str]:
    result: list[str] = []
    for item in _list(value):
        item_id = str(item or "").strip()
        if item_id and item_id in valid_ids and item_id not in result:
            result.append(item_id)
    return result[:24]


def _valid_canonical_ids(system_model: dict) -> set[str]:
    ids: set[str] = set()
    for collection in (
        "requirements", "functions", "subsystems", "components", "interfaces",
        "parameters", "relationships", "decisions", "evidence", "verification_items",
    ):
        for item in _list(system_model.get(collection)):
            if isinstance(item, dict) and str(item.get("id") or "").strip():
                ids.add(str(item.get("id")).strip())
    return ids


def _generate_firmware_model(system_model: dict, architecture: dict, user_request: str = "") -> dict:
    compact = _compact_canonical_model(system_model, architecture)
    requested_intent = str(user_request or "").strip()
    user_prompt = "\n\n".join([
        "Generate the canonical firmware artifact for this committed system model.",
        (
            "USER_IMPLEMENTATION_REQUEST:\n" + requested_intent
            if requested_intent
            else "USER_IMPLEMENTATION_REQUEST:\nGenerate the safest complete firmware or configuration baseline supported by the canonical model."
        ),
        (
            "The implementation request is subordinate to the canonical model. Preserve the represented controller, "
            "interfaces, safety topology, requirements, and uncertainty. Do not invent unsupported pins, libraries, "
            "protocols, ratings, or completed verification. Produce complete internally consistent files that can pass "
            "the locally checkable validation contract."
        ),
        "CANONICAL_SYSTEM_MODEL:\n" + json.dumps(compact, ensure_ascii=False, indent=2),
    ])
    raw = call_llm_json(
        system_prompt=CANONICAL_FIRMWARE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        purpose="canonical_firmware_generation",
        max_tokens=16000,
        reasoning_effort="medium",
        validate_json=True,
        max_retries=1,
    )
    return dict(raw) if isinstance(raw, dict) else parse_json_from_llm(raw)


def _workspace_as_generation_model(workspace: dict) -> dict:
    files = []
    total_chars = 0
    traceability = _dict(workspace.get("file_traceability"))
    for path, content in _dict(workspace.get("files")).items():
        if path == "maverick-system.json":
            continue
        text = str(content or "")
        remaining = max(0, 100_000 - total_chars)
        if remaining <= 0:
            break
        text = text[:remaining]
        total_chars += len(text)
        files.append({"path": path, "content": text, "source_ids": _list(traceability.get(path))})
    return {
        "project_name": workspace.get("project_name"),
        "project_type": workspace.get("project_type"),
        "summary": workspace.get("summary"),
        "target": _dict(workspace.get("target")),
        "modules": _list(workspace.get("modules")),
        "files": files,
        "bindings": _list(workspace.get("bindings")),
        "assumptions": _list(workspace.get("assumptions")),
        "verification_items": _list(workspace.get("verification_items")),
    }


def _validation_error_count(validation: dict) -> int:
    return sum(1 for item in _list(_dict(validation).get("issues")) if _dict(item).get("severity") == "error")


def _repair_generated_firmware(
    system_model: dict,
    architecture: dict,
    workspace: dict,
    validation: dict,
    user_request: str,
) -> dict:
    compact = _compact_canonical_model(system_model, architecture)
    repair_prompt = "\n\n".join([
        "Repair the canonical firmware artifact so it passes the listed locally checkable validation failures.",
        "Preserve the canonical controller, topology, requirements, source IDs, safety behavior, and explicit unknowns. "
        "Return the complete corrected firmware JSON object, not a patch. Do not hide failures by deleting required "
        "behavior or traceability. Hardware-dependent validation must remain an explicit verification item.",
        "USER_IMPLEMENTATION_REQUEST:\n" + (str(user_request or "").strip() or "No additional implementation request."),
        "VALIDATION_FAILURES:\n" + json.dumps(_dict(validation), ensure_ascii=False, indent=2),
        "CURRENT_FIRMWARE_ARTIFACT:\n" + json.dumps(_workspace_as_generation_model(workspace), ensure_ascii=False, indent=2),
        "CANONICAL_SYSTEM_MODEL:\n" + json.dumps(compact, ensure_ascii=False, separators=(",", ":")),
    ])
    raw = call_llm_json(
        system_prompt=CANONICAL_FIRMWARE_SYSTEM_PROMPT,
        user_prompt=repair_prompt,
        purpose="canonical_firmware_generation_repair",
        max_tokens=16000,
        reasoning_effort="medium",
        validate_json=True,
        max_retries=1,
    )
    return dict(raw) if isinstance(raw, dict) else parse_json_from_llm(raw)


def _finalize_generation_review(workspace: dict, validation: dict, *, repair_attempted: bool, initial_error_count: int) -> dict:
    result = deepcopy(workspace)
    result["validation"] = _dict(validation)
    result["generation_review"] = {
        "preflight_checked": True,
        "repair_attempted": bool(repair_attempted),
        "initial_error_count": int(initial_error_count),
        "final_error_count": _validation_error_count(validation),
        "target_native_validation_available": not bool(_dict(validation).get("stderr")),
        "summary": _dict(validation).get("summary") or "Firmware preflight completed.",
    }
    status = str(_dict(validation).get("status") or "not_run")
    if status == "passed":
        welcome = (
            "Generated from the requested firmware intent and the committed canonical system model. "
            "Maverick completed manifest, traceability, and locally available syntax preflight. "
            "Hardware-dependent behavior still requires the listed verification items before flashing or release."
        )
    else:
        welcome = (
            "Generated the most grounded firmware artifact available, but local preflight still reports blocking issues. "
            "Review Validation and ask the Software Agent for a bounded repair before downloading or flashing."
        )
    result["chat_messages"] = [{"id": "software-welcome", "role": "assistant", "content": welcome}]
    return result


def generate_reviewed_project(architecture: dict, *, user_request: str = "") -> dict:
    architecture = _dict(architecture)
    system_model, _diagnostics = _canonical_system_model(architecture)
    raw = _generate_firmware_model(system_model, architecture, user_request)
    workspace = _normalize_firmware_model(raw, architecture, system_model)
    validation = validate_project(_dict(workspace.get("files")))
    initial_error_count = _validation_error_count(validation)
    repair_attempted = False
    max_repairs = max(0, min(2, int(os.getenv("SOFTWARE_GENERATION_MAX_REPAIR_PASSES", "1"))))
    for _repair_index in range(max_repairs):
        if _dict(validation).get("ok") is True:
            break
        repair_attempted = True
        repaired_raw = _repair_generated_firmware(system_model, architecture, workspace, validation, user_request)
        candidate = _normalize_firmware_model(repaired_raw, architecture, system_model)
        candidate_validation = validate_project(_dict(candidate.get("files")))
        if _validation_error_count(candidate_validation) <= _validation_error_count(validation):
            workspace, validation = candidate, candidate_validation
        if _dict(validation).get("ok") is True:
            break
    return _finalize_generation_review(
        workspace,
        validation,
        repair_attempted=repair_attempted,
        initial_error_count=initial_error_count,
    )


def _normalize_generated_files(raw_files: Any) -> tuple[dict[str, str], dict[str, list[str]]]:
    files: dict[str, str] = {}
    traceability: dict[str, list[str]] = {}
    if isinstance(raw_files, dict):
        iterable = [{"path": path, "content": content} for path, content in raw_files.items()]
    else:
        iterable = _list(raw_files)
    for record in iterable[:MAX_CANONICAL_FILES]:
        if not isinstance(record, dict):
            continue
        path = _safe_relative_path(record.get("path"))
        if not path or path == "maverick-system.json":
            continue
        content = str(record.get("content") or "")
        if not content.strip() or len(content) > MAX_CANONICAL_FILE_CHARS:
            continue
        files[path] = content.replace("\r\n", "\n").rstrip() + "\n"
        traceability[path] = [str(item) for item in _list(record.get("source_ids")) if str(item or "").strip()]
    return files, traceability


def _normalize_firmware_model(raw: dict, architecture: dict, system_model: dict) -> dict:
    valid_ids = _valid_canonical_ids(system_model)
    project_id = str(system_model.get("project_id") or "project")
    revision = max(1, int(system_model.get("revision") or architecture.get("architecture_revision") or 1))
    files, file_sources = _normalize_generated_files(raw.get("files"))
    if not files:
        raise ValueError("The Canonical Firmware Agent returned no usable source or configuration files.")

    project_type = str(raw.get("project_type") or "configuration_bundle").strip().lower()
    if project_type not in {"platformio", "embedded_cpp", "python", "betaflight_config", "configuration_bundle"}:
        project_type = "configuration_bundle"
    project_name = _slug(str(raw.get("project_name") or _firmware_project_name(str(architecture.get("title") or "firmware"))))
    target = _dict(raw.get("target"))
    target["controller_component_ids"] = _canonical_source_ids(target.get("controller_component_ids"), valid_ids)

    modules: list[dict] = []
    for index, item in enumerate(_list(raw.get("modules"))[:40]):
        if not isinstance(item, dict):
            continue
        paths = [_safe_relative_path(path) for path in _list(item.get("file_paths"))]
        paths = [path for path in paths if path in files]
        sources = _canonical_source_ids(item.get("source_ids"), valid_ids)
        if not sources:
            sources = list(dict.fromkeys(source for path in paths for source in file_sources.get(path, [])))[:24]
            sources = [source for source in sources if source in valid_ids]
        modules.append({
            "id": _slug(str(item.get("id") or f"module-{index + 1}"), f"module-{index + 1}").replace("-", "_"),
            "name": str(item.get("name") or item.get("label") or f"Module {index + 1}").strip(),
            "purpose": str(item.get("purpose") or item.get("summary") or "").strip(),
            "source_ids": sources,
            "file_paths": paths,
        })

    bindings: list[dict] = []
    untraced_bindings: list[str] = []
    for item in _list(raw.get("bindings"))[:80]:
        if not isinstance(item, dict):
            continue
        variable = str(item.get("variable") or "").strip()
        path = _safe_relative_path(item.get("path"))
        if not variable or path not in files:
            continue
        value = item.get("value")
        if not isinstance(value, (int, float, str, bool)):
            continue
        source_ids = _canonical_source_ids(item.get("source_ids"), valid_ids)
        if not source_ids:
            untraced_bindings.append(variable)
            continue
        bindings.append({
            "variable": variable[:100],
            "path": path,
            "value": value,
            "unit": str(item.get("unit") or "").strip()[:40],
            "label": str(item.get("label") or variable).strip()[:160],
            "requirement": str(item.get("requirement") or "Canonical system-model binding.").strip()[:500],
            "source_ids": source_ids,
        })
    if untraced_bindings:
        raise ValueError(f"Canonical firmware bindings lack system-model traceability: {', '.join(untraced_bindings[:5])}")

    untraced_modules = [item["id"] for item in modules if not item["source_ids"]]
    if untraced_modules:
        raise ValueError(f"Canonical firmware modules lack system-model traceability: {', '.join(untraced_modules[:5])}")

    normalized_file_sources = {
        path: _canonical_source_ids(source_ids, valid_ids)
        for path, source_ids in file_sources.items()
    }
    untraced = [path for path, source_ids in normalized_file_sources.items() if not source_ids]
    if untraced:
        raise ValueError(f"Canonical firmware files lack system-model traceability: {', '.join(untraced[:5])}")

    verification_items = []
    for index, item in enumerate(_list(raw.get("verification_items"))[:40]):
        if not isinstance(item, dict):
            continue
        source_ids = _canonical_source_ids(item.get("source_ids"), valid_ids)
        if not source_ids:
            continue
        verification_items.append({
            "id": _slug(str(item.get("id") or f"firmware-verification-{index + 1}"), f"firmware-verification-{index + 1}").replace("-", "_"),
            "message": str(item.get("message") or item.get("requirement") or "Firmware verification required.").strip(),
            "source_ids": source_ids,
            "blocking": bool(item.get("blocking", False)),
        })

    artifact_id = f"firmware_{_slug(project_id, 'project').replace('-', '_')}"
    required_files = sorted(files)
    manifest = {
        "schema_version": FIRMWARE_MODEL_VERSION,
        "artifact_id": artifact_id,
        "artifact_type": "canonical_firmware_model",
        "generator": "Maverick Canonical Firmware Agent",
        "generation_mode": "canonical_ai",
        "project_id": project_id,
        "project_name": project_name,
        "project_type": project_type,
        "source_system_revision": revision,
        "summary": str(raw.get("summary") or "Architecture-linked firmware artifact.").strip(),
        "target": target,
        "required_files": required_files,
        "file_traceability": normalized_file_sources,
        "modules": modules,
        "bindings": bindings,
        "assumptions": [str(item).strip() for item in _list(raw.get("assumptions")) if str(item or "").strip()][:30],
        "verification_items": verification_items,
    }
    files = {"maverick-system.json": json.dumps(manifest, indent=2) + "\n", **files}
    preferred = ["README.md", "src/main.cpp", "main.py", "betaflight/cli.diff", "platformio.ini"]
    active_path = next((path for path in preferred if path in files), next(iter(files), ""))
    return {
        "schema_version": FIRMWARE_MODEL_VERSION,
        "artifact_id": artifact_id,
        "artifact_type": "canonical_firmware_model",
        "generation_mode": "canonical_ai",
        "canonical_status": "current",
        "project_id": project_id,
        "project_name": project_name,
        "project_type": project_type,
        "source_system_revision": revision,
        "architecture_revision": revision,
        "summary": manifest["summary"],
        "target": target,
        "modules": modules,
        "file_traceability": normalized_file_sources,
        "assumptions": manifest["assumptions"],
        "verification_items": verification_items,
        "generated_at": "",
        "files": files,
        "bindings": bindings,
        "active_path": active_path,
        "pending_patch": None,
        "patch_history": [],
        "chat_messages": [{
            "id": "software-welcome",
            "role": "assistant",
            "content": "This is a canonical firmware artifact traced to the committed system model. Review bounded patches before applying them, then validate the project or configuration bundle.",
        }],
        "validation": {
            "status": "not_run",
            "ok": None,
            "summary": "Run validation before downloading, configuring, or flashing.",
        },
    }


def generate_project(architecture: dict, *, firmware_model: dict | None = None, user_request: str = "") -> dict:
    architecture = _dict(architecture)
    system_model, _diagnostics = _canonical_system_model(architecture)
    raw = _dict(firmware_model) if isinstance(firmware_model, dict) else _generate_firmware_model(system_model, architecture, user_request)
    return _normalize_firmware_model(raw, architecture, system_model)

def _files_from_payload(payload: dict) -> dict[str, str]:
    files = _dict(payload.get("files"))
    if len(files) > 128:
        raise ValueError("The software workspace contains too many files.")
    clean: dict[str, str] = {}
    total_chars = 0
    for path, content in files.items():
        safe_path = str(path or "").replace("\\", "/").lstrip("/")
        if not safe_path or len(safe_path) > 240 or ".." in Path(safe_path).parts:
            continue
        rendered = str(content if content is not None else "")
        if len(rendered) > 400_000:
            raise ValueError("A software workspace file exceeds the demo size limit.")
        total_chars += len(rendered)
        if total_chars > 1_500_000:
            raise ValueError("The software workspace exceeds the demo size limit.")
        clean[safe_path] = rendered
    return clean


def _binding_catalog(bindings: Any) -> dict[str, dict]:
    catalog = {variable: {"variable": variable, **spec} for variable, spec in PATCHABLE_VARIABLES.items()}
    for item in _list(bindings):
        if not isinstance(item, dict):
            continue
        variable = str(item.get("variable") or "").strip()
        path = _safe_relative_path(item.get("path"))
        if not variable or not path:
            continue
        catalog[variable] = {
            "variable": variable,
            "path": path,
            "label": str(item.get("label") or variable),
            "unit": str(item.get("unit") or ""),
            "reason": str(item.get("requirement") or "Canonical system-model binding."),
            "source_ids": _list(item.get("source_ids")),
        }
    return catalog


def _current_variable(files: dict[str, str], variable: str, bindings: Any = None) -> tuple[float, str] | None:
    spec = _binding_catalog(bindings).get(variable)
    if not spec:
        return None
    content = files.get(str(spec.get("path") or ""), "")
    patterns = (
        re.compile(rf"^(?P<prefix>\s*(?:inline\s+constexpr\s+(?:float|double|int|unsigned\s+long)\s+)?{re.escape(variable)}\s*=\s*)(?P<value>-?\d+(?:\.\d+)?)(?P<suffix>f?\s*;?.*)$", re.MULTILINE),
        re.compile(rf"^(?P<prefix>\s*{re.escape(variable)}\s*[:=]\s*)(?P<value>-?\d+(?:\.\d+)?)(?P<suffix>.*)$", re.MULTILINE),
    )
    for pattern in patterns:
        match = pattern.search(content)
        if match:
            return float(match.group("value")), match.group(0)
    return None


def _replacement_line(existing_line: str, variable: str, value: float) -> str:
    patterns = (
        re.compile(rf"^(?P<prefix>\s*(?:inline\s+constexpr\s+(?:float|double|int|unsigned\s+long)\s+)?{re.escape(variable)}\s*=\s*)(?P<value>-?\d+(?:\.\d+)?)(?P<suffix>f?\s*;?.*)$"),
        re.compile(rf"^(?P<prefix>\s*{re.escape(variable)}\s*[:=]\s*)(?P<value>-?\d+(?:\.\d+)?)(?P<suffix>.*)$"),
    )
    for pattern in patterns:
        match = pattern.match(existing_line)
        if not match:
            continue
        rendered = _float_literal(value)
        suffix = match.group("suffix")
        if not suffix.lstrip().startswith("f") and not re.search(r"\b(?:float|double)\b", match.group("prefix")):
            rendered = str(_json_number(value))
        if suffix.startswith("f") and rendered.endswith("f"):
            suffix = suffix[1:]
        return f"{match.group('prefix')}{rendered}{suffix}"
    raise ValueError(f"Could not locate {variable} in its canonical firmware file.")


def _requested_values(
    prompt: str,
    files: dict[str, str],
    architecture: dict,
    bindings: Any = None,
) -> dict[str, tuple[float, str, str]]:
    lower = prompt.lower()
    requested: dict[str, tuple[float, str, str]] = {}
    catalog = _binding_catalog(bindings)
    requirements = derive_requirements(architecture)
    inferred = {item["variable"]: float(item["value"]) for item in build_bindings(requirements)}

    def add(variable: str, value: float, reason: str, requirement: str) -> None:
        if variable not in catalog or not math.isfinite(value):
            return
        requested[variable] = (value, reason, requirement)

    for variable, spec in catalog.items():
        direct = re.search(rf"\b{re.escape(variable)}\b\s*(?:=|to|at)?\s*(-?\d+(?:\.\d+)?)", prompt, flags=re.IGNORECASE)
        if direct:
            add(variable, float(direct.group(1)), "The user explicitly requested this canonical firmware binding.", str(spec.get("reason") or "Direct user-approved firmware change."))
            continue
        label = str(spec.get("label") or "").strip().lower()
        if label and len(label) >= 4:
            label_pattern = re.sub(r"\s+", r"\\s+", re.escape(label))
            match = re.search(rf"{label_pattern}[^\d-]{{0,20}}(-?\d+(?:\.\d+)?)", lower)
            if match:
                add(variable, float(match.group(1)), "The user requested a bounded change to this canonical binding.", str(spec.get("reason") or "Canonical system-model binding."))

    patterns = [
        ("MAX_MOTOR_CURRENT_A", r"(?:max(?:imum)?\s+)?motor\s+current(?:\s+limit)?[^\d]{0,16}(\d+(?:\.\d+)?)\s*a\b"),
        ("BATTERY_CAPACITY_AH", r"(?:battery\s+capacity|capacity)[^\d]{0,16}(\d+(?:\.\d+)?)\s*ah\b"),
        ("MAX_ACCELERATION_MPS2", r"(?:max(?:imum)?\s+)?acceleration[^\d]{0,16}(\d+(?:\.\d+)?)\s*(?:m/s\^?2|mps2)\b"),
        ("MAX_SPEED_MPS", r"(?:max(?:imum)?\s+)?speed[^\d]{0,16}(\d+(?:\.\d+)?)\s*m/s\b"),
        ("MIN_OBSTACLE_DISTANCE_M", r"(?:obstacle|stop|clearance)\s+(?:distance|threshold)[^\d]{0,16}(\d+(?:\.\d+)?)\s*m\b"),
        ("PAYLOAD_LB", r"(?:payload|carry)[^\d]{0,16}(\d+(?:\.\d+)?)\s*(?:lb|lbs|pounds?)\b"),
        ("TARGET_RUNTIME_HOURS", r"(?:runtime|run)[^\d]{0,16}(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)\b"),
        ("PROJECT_BUDGET_USD", r"(?:budget|cost)[^\d$]{0,16}\$?\s*(\d+(?:\.\d+)?)\b"),
    ]
    for variable, pattern in patterns:
        match = re.search(pattern, lower, flags=re.IGNORECASE)
        if match and variable in catalog:
            add(variable, float(match.group(1)), "The user requested a bounded change to this linked requirement.", str(catalog[variable].get("reason") or "Canonical system-model binding."))

    if re.search(r"\b(safer|more conservative|reduce risk|gentler)\b", lower):
        for variable, factor in (("MAX_ACCELERATION_MPS2", 0.7), ("MAX_SPEED_MPS", 0.8)):
            current = _current_variable(files, variable, bindings)
            if current:
                add(variable, max(0.1, round(current[0] * factor, 2)), "A safer motion profile reduces kinetic energy and payload shift.", str(catalog[variable].get("reason") or "Canonical safety binding."))
        current_clearance = _current_variable(files, "MIN_OBSTACLE_DISTANCE_M", bindings)
        if current_clearance:
            add("MIN_OBSTACLE_DISTANCE_M", round(current_clearance[0] * 1.25, 2), "A larger stop threshold adds obstacle-response margin.", str(catalog["MIN_OBSTACLE_DISTANCE_M"].get("reason") or "Canonical safety binding."))

    if re.search(r"\b(sync|refresh|update|regenerate)\b.*\barchitecture\b|\barchitecture\b.*\b(sync|refresh|update)\b", lower):
        for variable, value in inferred.items():
            if variable in catalog:
                add(variable, value, "The canonical system model changed, so this firmware binding must be synchronized.", str(catalog[variable].get("reason") or "Canonical system-model binding."))

    return requested


def propose_patch(prompt: str, architecture: dict, files: dict[str, str], bindings: Any = None) -> dict:
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("Describe the requirement change you want to review.")
    catalog = _binding_catalog(bindings)
    requested = _requested_values(prompt, files, architecture, bindings)
    edits: list[dict] = []
    for variable, (next_value, reason, requirement) in requested.items():
        current = _current_variable(files, variable, bindings)
        if not current:
            continue
        current_value, before_line = current
        if abs(current_value - next_value) < 1e-9:
            continue
        spec = catalog[variable]
        after_line = _replacement_line(before_line, variable, next_value)
        edits.append({
            "path": spec["path"],
            "variable": variable,
            "before": before_line,
            "after": after_line,
            "before_value": _json_number(current_value),
            "after_value": _json_number(next_value),
            "unit": spec.get("unit") or "",
            "reason": reason,
            "requirement": requirement,
            "source_ids": deepcopy(_list(spec.get("source_ids"))),
        })

    if not edits:
        return {
            "status": "no_change",
            "summary": "No canonical firmware binding changed. Reference a linked symbol or ask to synchronize the firmware with the current system model.",
            "edits": [],
        }

    return {
        "status": "proposed",
        "patch_id": f"software_patch_{abs(hash((prompt, tuple((item['variable'], item['after']) for item in edits)))):x}",
        "summary": f"Proposed {len(edits)} bounded canonical firmware change{'s' if len(edits) != 1 else ''}.",
        "request": prompt,
        "edits": edits,
    }

def _balanced_delimiters(content: str) -> list[str]:
    errors: list[str] = []
    pairs = {"{": "}", "(": ")", "[": "]"}
    opening = set(pairs)
    closing = {value: key for key, value in pairs.items()}
    stack: list[tuple[str, int]] = []
    in_string = False
    escaped = False
    line_comment = False
    block_comment = False
    line = 1
    index = 0
    while index < len(content):
        char = content[index]
        nxt = content[index + 1] if index + 1 < len(content) else ""
        if char == "\n":
            line += 1
            line_comment = False
        if line_comment:
            index += 1
            continue
        if block_comment:
            if char == "*" and nxt == "/":
                block_comment = False
                index += 2
                continue
            index += 1
            continue
        if not in_string and char == "/" and nxt == "/":
            line_comment = True
            index += 2
            continue
        if not in_string and char == "/" and nxt == "*":
            block_comment = True
            index += 2
            continue
        if char == '"' and not escaped:
            in_string = not in_string
        escaped = char == "\\" and not escaped
        if char != "\\":
            escaped = False
        if not in_string:
            if char in opening:
                stack.append((char, line))
            elif char in closing:
                if not stack or stack[-1][0] != closing[char]:
                    errors.append(f"Unexpected {char} on line {line}.")
                else:
                    stack.pop()
        index += 1
    for char, open_line in stack:
        errors.append(f"Unclosed {char} opened on line {open_line}.")
    return errors


def _write_project(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def _compiler_stubs(root: Path) -> Path:
    stubs = root / ".maverick_stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    (stubs / "Arduino.h").write_text(
        """#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
using uint8_t = std::uint8_t;
constexpr int OUTPUT = 1;
constexpr int INPUT = 0;
constexpr int HIGH = 1;
constexpr int LOW = 0;
class HardwareSerial { public: void begin(unsigned long) {} template <typename T> void println(const T&) {} };
inline HardwareSerial Serial;
inline void pinMode(uint8_t, int) {}
inline void digitalWrite(uint8_t, int) {}
inline void analogWrite(uint8_t, int) {}
inline int analogRead(uint8_t) { return 0; }
inline unsigned long millis() { return 0UL; }
inline void delay(unsigned long) {}
template <typename T> inline T constrain(T value, T low, T high) { return std::min(high, std::max(low, value)); }
using std::fabs;
""",
        encoding="utf-8",
    )
    (stubs / "Wire.h").write_text(
        """#pragma once
#include <cstdint>
class TwoWire { public: void begin(std::uint8_t, std::uint8_t) {} };
inline TwoWire Wire;
""",
        encoding="utf-8",
    )
    return stubs


def validate_project(files: dict[str, str]) -> dict:
    issues: list[dict] = []
    manifest_payload: dict = {}
    manifest = files.get("maverick-system.json")
    if not manifest:
        issues.append({"path": "maverick-system.json", "severity": "error", "message": "Canonical firmware manifest is missing."})
    else:
        try:
            manifest_payload = _dict(json.loads(manifest))
        except json.JSONDecodeError as error:
            issues.append({"path": "maverick-system.json", "severity": "error", "message": f"Invalid JSON: {error.msg} at line {error.lineno}."})

    required_files = [str(path) for path in _list(manifest_payload.get("required_files")) if str(path or "").strip()]
    for path in [*REQUIRED_PROJECT_FILES, *required_files]:
        if path not in files:
            issues.append({"path": path, "severity": "error", "message": "Required canonical firmware file is missing."})
    if manifest_payload and manifest_payload.get("artifact_type") != "canonical_firmware_model":
        issues.append({"path": "maverick-system.json", "severity": "error", "message": "Manifest is not a canonical firmware artifact."})
    if manifest_payload and not manifest_payload.get("source_system_revision"):
        issues.append({"path": "maverick-system.json", "severity": "error", "message": "Manifest lacks a source system-model revision."})

    file_traceability = _dict(manifest_payload.get("file_traceability"))
    for path in required_files:
        source_ids = [str(item).strip() for item in _list(file_traceability.get(path)) if str(item or "").strip()]
        if not source_ids:
            issues.append({
                "path": path,
                "severity": "error",
                "message": "Canonical firmware file has no system-model source IDs.",
            })
    for binding in _list(manifest_payload.get("bindings")):
        if not isinstance(binding, dict):
            continue
        binding_path = str(binding.get("path") or "").strip()
        variable = str(binding.get("variable") or "").strip()
        if not variable or binding_path not in files:
            issues.append({
                "path": binding_path or "maverick-system.json",
                "severity": "error",
                "message": "Canonical firmware binding references a missing variable or file.",
            })
        if not _list(binding.get("source_ids")):
            issues.append({
                "path": binding_path or "maverick-system.json",
                "severity": "error",
                "message": f"Canonical firmware binding {variable or '<unnamed>'} has no system-model source IDs.",
            })

    for path, content in files.items():
        if path.endswith((".cpp", ".cc", ".cxx", ".c", ".h", ".hpp")):
            for message in _balanced_delimiters(content):
                issues.append({"path": path, "severity": "error", "message": message})
        elif path.endswith(".py"):
            try:
                compile(content, path, "exec")
            except SyntaxError as error:
                issues.append({"path": path, "severity": "error", "message": f"Python syntax error: {error.msg} at line {error.lineno}."})

    if any(item["severity"] == "error" for item in issues):
        return {
            "ok": False,
            "status": "failed",
            "mode": "structural",
            "command": "preflight structure checks",
            "summary": f"Validation found {len(issues)} blocking issue{'s' if len(issues) != 1 else ''}.",
            "issues": issues,
            "stdout": "",
            "stderr": "",
        }

    native_validation_enabled = str(
        os.getenv("MAVERICK_ENABLE_NATIVE_CODE_VALIDATION", "false")
    ).strip().lower() in {"1", "true", "yes", "on"}
    if not native_validation_enabled:
        target_command = str(_dict(manifest_payload.get("target")).get("validation_command") or "").strip()
        return {
            "ok": True,
            "status": "passed",
            "mode": "structural",
            "command": "canonical manifest and syntax preflight",
            "summary": "Canonical manifest, traceability, declared files, and non-executing syntax preflight passed.",
            "issues": [],
            "stdout": "",
            "stderr": (
                "Native compiler execution is disabled on the request-only demo host."
                + (f" Suggested target command: {target_command}" if target_command else "")
            ),
        }

    with tempfile.TemporaryDirectory(prefix="maverick-software-") as temp_dir:
        root = Path(temp_dir)
        _write_project(root, files)
        project_type = str(manifest_payload.get("project_type") or "configuration_bundle").strip().lower()
        platformio = shutil.which("platformio") or shutil.which("pio")
        compiler = shutil.which("g++") or shutil.which("c++") or shutil.which("clang++")
        cpp_sources = sorted(
            str(path)
            for extension in ("*.cpp", "*.cc", "*.cxx")
            for path in root.rglob(extension)
            if ".maverick_stubs" not in path.parts
        )
        if project_type == "platformio" and "platformio.ini" in files and platformio:
            command = [platformio, "run", "--project-dir", str(root)]
            mode = "platformio"
        elif cpp_sources and compiler:
            stubs = _compiler_stubs(root)
            include_args = [f"-I{stubs}"]
            for folder in (root / "include", root / "src"):
                if folder.exists():
                    include_args.append(f"-I{folder}")
            command = [compiler, "-std=c++17", "-fsyntax-only", *include_args, *cpp_sources]
            mode = "c++ syntax"
        else:
            target_command = str(_dict(manifest_payload.get("target")).get("validation_command") or "").strip()
            return {
                "ok": True,
                "status": "passed",
                "mode": "structural",
                "command": target_command or "canonical manifest and syntax preflight",
                "summary": "Canonical manifest, traceability, declared files, and locally checkable syntax passed.",
                "issues": [],
                "stdout": "",
                "stderr": "Target-native validation was not available on the backend host." if target_command else "",
            }

        completed = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        ok = completed.returncode == 0
        compiler_issues = [] if ok else [{
            "path": "src/",
            "severity": "error",
            "message": "Compiler syntax validation failed. Review the command output.",
        }]
        return {
            "ok": ok,
            "status": "passed" if ok else "failed",
            "mode": mode,
            "command": " ".join(command),
            "summary": "Project syntax validation passed." if ok else "Project syntax validation failed.",
            "issues": compiler_issues,
            "stdout": completed.stdout[-12000:],
            "stderr": completed.stderr[-12000:],
            "return_code": completed.returncode,
        }


def _software_packet(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n"


def _software_progress(stage: str, message: str, status: str = "active") -> dict:
    return {
        "type": "progress",
        "event": {"id": stage, "stage": stage, "message": message, "status": status, "elapsed": 0},
    }


@software_workspace_bp.route("/software/generate", methods=["POST"])
def generate_software_workspace():
    payload = request.get_json(silent=True) or {}
    source_architecture = _dict(payload.get("architecture"))
    if not source_architecture:
        return jsonify({"error": "A canonical system model is required.", "code": "software_architecture_required"}), 400
    user_confirmed_override = bool(
        payload.get("allow_working_architecture") is True
        and payload.get("user_confirmed_blocker_override") is True
    )
    architecture, conversion_authority = downstream_conversion_projection(
        source_architecture,
        allow_working_architecture=user_confirmed_override,
    )
    if not architecture:
        failure = canonical_gate_failure(source_architecture, "Firmware")
        return jsonify({"error": failure["message"], **failure}), 409
    working_draft = conversion_authority == "working_architecture_draft"
    try:
        workspace = generate_reviewed_project(architecture, user_request=str(payload.get("user_request") or ""))
    except Exception as error:
        log_backend_exception("Canonical firmware generation", error)
        return jsonify({
            "error": "Canonical firmware generation failed.",
            "code": "canonical_firmware_generation_failed",
        }), 502
    if working_draft:
        workspace = _mark_firmware_workspace_draft(workspace, source_architecture, conversion_authority)
    return jsonify({"workspace": workspace})


@software_workspace_bp.post("/software/generate/stream")
def generate_software_workspace_stream():
    payload = request.get_json(silent=True) or {}

    @stream_with_context
    def generate():
        source_architecture = _dict(payload.get("architecture"))
        user_request = str(payload.get("user_request") or "").strip()
        if not source_architecture:
            yield _software_packet({"type": "error", "error": "A canonical system model is required.", "code": "software_architecture_required"})
            return
        user_confirmed_override = bool(
            payload.get("allow_working_architecture") is True
            and payload.get("user_confirmed_blocker_override") is True
        )
        architecture, conversion_authority = downstream_conversion_projection(
            source_architecture,
            allow_working_architecture=user_confirmed_override,
        )
        if not architecture:
            failure = canonical_gate_failure(source_architecture, "Firmware")
            yield _software_packet({"type": "error", "error": failure["message"], **failure})
            return
        working_draft = conversion_authority == "working_architecture_draft"
        try:
            yield _software_packet(_software_progress("inspect_model", "Inspecting canonical controllers, interfaces, safety constraints, and software obligations"))
            system_model, _diagnostics = _canonical_system_model(architecture)
            yield _software_packet(_software_progress("plan_firmware", "Planning the target, project structure, modules, and traceability from your prompt"))
            raw = _generate_firmware_model(system_model, architecture, user_request)
            yield _software_packet(_software_progress("normalize_artifact", "Grounding every generated file and binding to canonical source IDs"))
            workspace = _normalize_firmware_model(raw, architecture, system_model)
            yield _software_packet(_software_progress("preflight", "Running manifest, traceability, and locally available syntax validation"))
            validation = validate_project(_dict(workspace.get("files")))
            initial_error_count = _validation_error_count(validation)
            repair_attempted = False
            max_repairs = max(0, min(2, int(os.getenv("SOFTWARE_GENERATION_MAX_REPAIR_PASSES", "1"))))
            for repair_index in range(max_repairs):
                if _dict(validation).get("ok") is True:
                    break
                repair_attempted = True
                yield _software_packet(_software_progress(
                    f"repair_{repair_index + 1}",
                    f"Repairing {_validation_error_count(validation)} locally detected firmware issue(s) without changing the system model",
                ))
                repaired_raw = _repair_generated_firmware(system_model, architecture, workspace, validation, user_request)
                candidate = _normalize_firmware_model(repaired_raw, architecture, system_model)
                candidate_validation = validate_project(_dict(candidate.get("files")))
                if _validation_error_count(candidate_validation) <= _validation_error_count(validation):
                    workspace, validation = candidate, candidate_validation
            workspace = _finalize_generation_review(
                workspace, validation, repair_attempted=repair_attempted, initial_error_count=initial_error_count
            )
            if working_draft:
                workspace = _mark_firmware_workspace_draft(workspace, source_architecture, conversion_authority)
            yield _software_packet(_software_progress(
                "ready",
                (
                    "Draft firmware is ready for review"
                    if working_draft and _dict(validation).get("ok") is True
                    else "Canonical firmware is ready for review"
                    if _dict(validation).get("ok") is True
                    else "Firmware generated with remaining validation issues"
                ),
                "done",
            ))
            yield _software_packet({
                "type": "final",
                "data": {
                    "workspace": workspace,
                    "message": (
                        "Generated and locally preflighted a draft firmware artifact from the explicitly confirmed working architecture."
                        if working_draft and _dict(validation).get("ok") is True
                        else "Generated a draft firmware artifact from the explicitly confirmed working architecture, but local preflight still reports blocking issues."
                        if working_draft
                        else "Generated and locally preflighted the canonical firmware artifact."
                        if _dict(validation).get("ok") is True
                        else "Generated the canonical firmware artifact, but local preflight still reports blocking issues."
                    ),
                    "validation": validation,
                },
            })
        except Exception as error:
            log_backend_exception("Canonical firmware stream generation", error)
            yield _software_packet({"type": "error", "error": "Canonical firmware generation failed."})

    return Response(generate(), mimetype="application/x-ndjson")


@software_workspace_bp.route("/software/patch/propose", methods=["POST"])
def propose_software_patch():
    payload = request.get_json(silent=True) or {}
    try:
        patch = propose_patch(
            str(payload.get("prompt") or ""),
            _dict(payload.get("architecture")),
            _files_from_payload(payload),
            _list(payload.get("bindings")),
        )
    except ValueError:
        return jsonify({"error": "The software patch request is invalid.", "code": "software_patch_invalid"}), 400
    return jsonify({"patch": patch})


@software_workspace_bp.route("/software/validate", methods=["POST"])
def validate_software_workspace():
    payload = request.get_json(silent=True) or {}
    files = _files_from_payload(payload)
    if not files:
        return jsonify({"error": "No project files were supplied.", "code": "software_files_required"}), 400
    return jsonify({"validation": validate_project(files)})


@software_workspace_bp.route("/software/download", methods=["POST"])
def download_software_workspace():
    payload = request.get_json(silent=True) or {}
    files = _files_from_payload(payload)
    if not files:
        return jsonify({"error": "No project files were supplied.", "code": "software_files_required"}), 400
    project_name = _slug(str(payload.get("project_name") or "maverick-project"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, content in sorted(files.items()):
            archive.writestr(f"{project_name}/{relative}", content)
    buffer.seek(0)
    return send_file(
        buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{project_name}.zip",
    )

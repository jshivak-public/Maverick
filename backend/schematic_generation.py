"""Architecture-to-schematic generation over Electrical Realization.

Electrical Realization owns exact selected parts and physical terminal allocation.
The schematic layer may consume only those verified/allocated terminals; neither
architecture text nor model output may create or reassign physical pins. Support
network synthesis is owned by Electrical Realization CircuitBlocks; the renderer
may consume it only after support components receive semantic-net bindings.
"""

from __future__ import annotations

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import json
import hashlib
import os
import queue
import re
import time
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from flask import Blueprint, Response, request, stream_with_context

try:
    from flask import copy_current_request_context
except (ImportError, AttributeError):  # Minimal test stubs do not expose it.
    def copy_current_request_context(function):
        return function

from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json
from architecture.electronic_engine import run_electronic_engine
from architecture.capabilities import infer_capabilities
from architecture.canonical_access import (
    canonical_gate_failure,
    downstream_conversion_projection,
)
from schematic_pin_catalog import enrich_component_with_pin_catalog
from schematic_review import build_generation_receipt
from schematic_generation_state import (
    candidate_stream_payload,
    deterministic_release_ready,
    progressive_schematic_status,
    schematic_progress_summary,
    schematic_release_blockers,
    schematic_root_blockers,
    schematic_verification_blockers,
)
from electrical_design.recovery import (
    AUTOMATIC_RECOVERY_EXHAUSTED,
    COMPLETE_REVIEWABLE,
    ElectricalRealizationRecoveryContext,
    INTERNAL_REALIZATION_ERROR,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    WAITING_FOR_USER_DECISION,
    build_realization_action_timeout_diagnostics,
    current_realization_stage,
    deterministic_action_input_signature,
    guard_network_proof_dispatch,
    meaningful_revision_hash,
    next_realization_action,
    next_realization_work_item,
    progress_message_for_action,
    progress_stage_for_action,
    realization_progress_metrics,
    realization_stage_snapshot,
    semantic_analysis_signature,
    termination_for_context,
)

from schematic_generation_jobs import (
    cancel_generation_job,
    register_generation_job,
    unregister_generation_job,
)
from electrical_design.realization_checkpoint_store import (
    architecture_fingerprint,
    clear_realization_checkpoint,
    electrical_design_matches_architecture,
    load_realization_checkpoint,
    save_realization_checkpoint,
)

schematic_generation_bp = Blueprint("schematic_generation", __name__)

SCHEMA_VERSION = "1.0"
MAX_PARTS = 80
MAX_NETS = 160
NON_ELECTRICAL_TYPES = {
    "mechanical structure",
    "mechanical load",
    "mechanical support",
    "external tool",
    "external interface",
    "external device",
    "setup interface",
    "safety tool",
    "tool",
    "support",
    "enclosure",
}
NON_ELECTRICAL_LAYERS = {"mechanical", "structure", "support"}
def _realization_post_cancel_join_seconds() -> float:
    """Bounded grace for an isolated action to unwind after cancellation.

    This is deliberately longer than the historical six-second default because
    provider/browser stacks frequently complete a second or two after the outer
    deadline.  A completion inside this grace is safe to salvage: no subsequent
    action has started and the worker mutated only its private architecture copy.
    """
    try:
        configured = float(os.getenv(
            "SCHEMATIC_ELECTRICAL_REALIZATION_POST_CANCEL_JOIN_SECONDS", "12"
        ))
    except (TypeError, ValueError):
        configured = 12.0
    return max(0.5, min(20.0, configured))


def _cancel_and_wait_for_isolated_realization_worker(
    action_future,
    action_cancel_event,
    *,
    timeout_seconds: float,
) -> bool:
    """Return True when the isolated worker terminates inside the bounded grace.

    ``Future.cancel`` cannot stop a running Python thread.  The shared cancellation
    event is therefore the cooperative stop signal; this helper only waits for the
    already-running isolated worker to acknowledge it.  A raised worker exception
    still counts as *terminated* (and is classified by the normal result path).
    """
    action_cancel_event.set()
    action_future.cancel()
    try:
        action_future.result(timeout=max(0.0, float(timeout_seconds)))
    except FutureTimeoutError:
        return False
    except Exception:
        return True
    return True


SYMBOL_TYPES = {
    "blank_ic",
    "datasheet_ic",
    "connector",
    "blank_connector",
    "resistor",
    "capacitor",
    "inductor",
    "diode",
    "led",
    "pushbutton",
    "switch",
    "potentiometer",
}
SUPPORT_SYMBOLS = {
    "pullup": "resistor",
    "pulldown": "resistor",
    "series_resistor": "resistor",
    "termination": "resistor",
    "decoupling": "capacitor",
    "bulk_capacitor": "capacitor",
    "flyback_diode": "diode",
    "tvs": "diode",
    "level_shifter": "blank_ic",
    "signal_conditioner": "blank_ic",
    "bus_transceiver": "blank_ic",
    "optoisolator": "blank_ic",
}

ACTIVE_SUPPORT_KINDS = {"level_shifter", "signal_conditioner", "bus_transceiver", "optoisolator"}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _safe_id(value: Any) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:-]+", "_", _text(value)).strip("_")


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9+.-]+", "_", _text(value).lower()).strip("_")


def _compact_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", _text(value))
    return text[:limit]


def _confidence(value: Any, default: float = 0.75) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(0.0, min(1.0, parsed))


def _packet(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), separators=(",", ":"), ensure_ascii=False) + "\n"


def _progress(
    stage: str,
    message: str,
    elapsed: int = 0,
    status: str = "done",
    **metadata: Any,
) -> Dict[str, Any]:
    event = {
        "id": stage,
        "stage": stage,
        "message": message,
        "elapsed": elapsed,
        "status": status,
    }
    event.update({key: value for key, value in metadata.items() if value is not None})
    return {
        "type": "progress",
        "event": event,
    }


def _pin_record(raw: Any, index: int) -> Dict[str, Any]:
    if isinstance(raw, Mapping):
        pin = dict(raw)
        label = _text(pin.get("label") or pin.get("name") or pin.get("function") or pin.get("number"))
        number = _text(pin.get("number")) or str(index + 1)
        aliases = [_text(item) for item in _list(pin.get("aliases")) if _text(item)]
        return {
            "number": number,
            "label": label or number,
            "name": _text(pin.get("name")) or label or number,
            "function": _text(pin.get("function")) or label or number,
            "electrical_type": _text(pin.get("electrical_type") or pin.get("electricalType")) or "unspecified",
            "voltage_domain": _text(pin.get("voltage_domain") or pin.get("voltageDomain")),
            "protocol": _text(pin.get("protocol")),
            "aliases": aliases,
            "preferred_aliases": [_text(item) for item in _list(pin.get("preferred_aliases")) if _text(item)],
            "display_side": _text(pin.get("display_side") or pin.get("displaySide")),
            "allocatable": pin.get("allocatable") is not False,
            "input_only": bool(pin.get("input_only")),
            "supports_internal_pullup": bool(pin.get("supports_internal_pullup")),
            "output_capable": bool(pin.get("output_capable")),
            "reserved": bool(pin.get("reserved")),
            "catalog_pin": bool(pin.get("catalog_pin")),
            "header": _text(pin.get("header")),
            "architecture_extension_pin": bool(pin.get("architecture_extension_pin")),
            "physical_terminal_authority": bool(pin.get("physical_terminal_authority")),
            "physical_terminal_id": _text(pin.get("physical_terminal_id")),
            "physical_terminal_status": _text(pin.get("physical_terminal_status")),
            "pad_number": _text(pin.get("pad_number")),
            "source": deepcopy(pin.get("source") or {}),
            "evidence_ids": deepcopy(_list(pin.get("evidence_ids"))),
            "nc": bool(pin.get("nc")),
            "required": bool(pin.get("required")),
            "connector_id": _text(pin.get("connector_id")),
        }
    label = _text(raw) or f"P{index + 1}"
    return {
        "number": str(index + 1),
        "label": label,
        "name": label,
        "function": label,
        "electrical_type": "unspecified",
        "voltage_domain": "",
        "protocol": "",
        "aliases": [],
    }


def _expand_explicit_pin_bundle(value: Any) -> List[str]:
    """Expand only bundle syntax explicitly present in the architecture.

    Examples: ``M1-M4`` -> ``M1``..``M4`` and ``M1 A/B/C`` ->
    ``M1 A``, ``M1 B``, ``M1 C``.  No electrical meaning or values are
    inferred; this is only a representational split of labels the architecture
    already asserted.
    """
    label = re.sub(r"\s+", " ", _text(value)).strip()
    if not label:
        return []

    range_match = re.fullmatch(r"([A-Za-z_]+)(\d+)\s*-\s*([A-Za-z_]*)(\d+)", label)
    if range_match:
        prefix_a, start_text, prefix_b, end_text = range_match.groups()
        if not prefix_b or prefix_b.lower() == prefix_a.lower():
            start, end = int(start_text), int(end_text)
            if 0 <= start <= end and end - start < 16:
                return [f"{prefix_a}{number}" for number in range(start, end + 1)]

    if re.search(r"[;\n|]", label):
        groups = [item.strip() for item in re.split(r"\s*(?:;|\n|\|)\s*", label) if item.strip()]
        if 1 < len(groups) <= 16:
            expanded: List[str] = []
            for group in groups:
                expanded.extend(_expand_explicit_pin_bundle(group))
            return list(dict.fromkeys(expanded))

    if "," in label:
        items = [item.strip() for item in label.split(",") if item.strip()]
        if 1 < len(items) <= 16 and all(re.fullmatch(r"[A-Za-z0-9+_. -]+", item) for item in items):
            return list(dict.fromkeys(items))

    if "/" in label and not re.search(r"https?://|\d+\.\d+\s*/", label, flags=re.IGNORECASE):
        items = [item.strip() for item in label.split("/") if item.strip()]
        if 1 < len(items) <= 16 and all(re.fullmatch(r"[A-Za-z0-9+_. -]+", item) for item in items):
            # Shared-prefix phase bundles carry the prefix only on the first
            # member: M1_A/B/C and M2 A/B/C. Preserve it explicitly rather
            # than allowing ordinal array positions to become pin labels.
            first_suffix = re.fullmatch(r"(.*?)([A-Za-z+-])", items[0])
            if first_suffix and all(re.fullmatch(r"[A-Za-z+-]", item) for item in items[1:]):
                prefix = first_suffix.group(1)
                expanded = [items[0], *[f"{prefix}{item}" for item in items[1:]]]
            else:
                expanded = items
            return list(dict.fromkeys(expanded))

    return [label]


def _component_pins(component: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Return only terminals carrying physical-terminal authority.

    Architecture pin/interface strings are logical intent. They may be used to
    request a match against a verified catalog later, but they can never create
    or expand the physical pin set here.
    """
    raw_pins = _list(component.get("pins"))
    pins: List[Dict[str, Any]] = []
    for index, raw in enumerate(raw_pins):
        if not isinstance(raw, Mapping):
            continue
        status = _text(raw.get("physical_terminal_status") or raw.get("verification_status") or raw.get("status")).lower()
        authoritative = bool(
            raw.get("physical_terminal_authority") is True
            and _text(raw.get("physical_terminal_id"))
            and status in {"document_supported", "deterministically_verified", "user_verified"}
        )
        if not authoritative:
            continue
        pin = _pin_record(raw, index)
        pin["physical_terminal_authority"] = True
        pins.append(pin)
    return pins


def _component_quantity(component: Mapping[str, Any]) -> int:
    try:
        return max(1, min(int(component.get("quantity") or 1), 12))
    except (TypeError, ValueError):
        return 1


def _quantity_instance_id(component_id: str, instance_index: int) -> str:
    return f"{component_id}_{instance_index}"


def _quantity_pin_marker(label: Any, quantity: int) -> Tuple[int | None, str]:
    """Return an explicit per-instance channel and its local terminal label.

    This only recognizes channel notation already present in the architecture,
    such as ``M1 U``, ``M2_A``, or ``channel 3 B``. Aggregate ranges such as
    ``M1-M4 U`` are intentionally not treated as one instance.
    """
    clean = re.sub(r"\s+", " ", _text(label)).strip()
    if not clean or re.match(r"^[A-Za-z_]+\d+\s*-\s*[A-Za-z_]*\d+", clean):
        return None, clean
    match = re.match(
        r"^(?:M|MOTOR|CH|CHANNEL|OUT|OUTPUT)\s*[_ .:-]?(\d+)\s*[_ .:-]+\s*(.+)$",
        clean,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, clean
    index = int(match.group(1))
    local = re.sub(r"^[\s_.:-]+", "", match.group(2)).strip()
    if not (1 <= index <= quantity) or not local:
        return None, clean
    return index, local


def _quantity_instance_pins(
    component: Mapping[str, Any],
    instance_index: int,
    quantity: int,
) -> List[Dict[str, Any]]:
    """Specialize aggregate channel pins into one physical instance terminal set."""
    pins = _component_pins(component)
    marked_indices = {
        marker
        for pin in pins
        for marker, _ in [_quantity_pin_marker(pin.get("label") or pin.get("number"), quantity)]
        if marker is not None
    }
    has_explicit_fanout_suffix = any(
        _quantity_suffix_base(pin.get("label") or pin.get("number"), quantity)[1]
        for pin in pins
    )
    if len(marked_indices) < 2 and not has_explicit_fanout_suffix:
        return pins

    output: List[Dict[str, Any]] = []
    seen = set()
    for pin in pins:
        original_label = _text(pin.get("label") or pin.get("number"))
        aggregate_local, aggregate_marker = _quantity_suffix_base(original_label, quantity)
        if aggregate_marker:
            record = dict(pin)
            aliases = [_text(value) for value in _list(record.get("aliases")) if _text(value)]
            aliases.extend([original_label, _token(original_label), aggregate_local, _token(aggregate_local)])
            record.update({
                "number": aggregate_local,
                "label": aggregate_local,
                "name": aggregate_local,
                "function": aggregate_local,
                "aliases": list(dict.fromkeys(value for value in aliases if value)),
                "source_quantity_label": original_label,
                "source_instance_index": instance_index,
            })
            key = _token(aggregate_local)
            if key and key not in seen:
                seen.add(key)
                output.append(record)
            continue
        marker, local_label = _quantity_pin_marker(original_label, quantity)
        if marker is not None and marker != instance_index:
            continue
        if marker is None and re.search(r"[A-Za-z_]+\d+\s*-\s*[A-Za-z_]*\d+", original_label):
            # The range is aggregate documentation, not a drawable terminal.
            continue
        record = dict(pin)
        if marker is not None:
            aliases = [_text(value) for value in _list(record.get("aliases")) if _text(value)]
            aliases.extend([original_label, _token(original_label), f"M{instance_index} {local_label}", f"M{instance_index}_{local_label}"])
            record.update({
                "number": local_label,
                "label": local_label,
                "name": local_label,
                "function": local_label,
                "aliases": list(dict.fromkeys(value for value in aliases if value)),
                "source_channel_label": original_label,
                "source_instance_index": instance_index,
            })
        key = _token(record.get("number") or record.get("label"))
        if not key or key in seen:
            continue
        seen.add(key)
        output.append(record)
    return output


def _instance_index_from_part(
    raw_part: Mapping[str, Any],
    component_id: str,
    quantity: int,
) -> int | None:
    for key in ("source_instance_index", "instance_index", "quantity_index", "instance", "index"):
        try:
            value = int(raw_part.get(key))
        except (TypeError, ValueError):
            continue
        if 1 <= value <= quantity:
            return value

    candidates = [
        _text(raw_part.get("source_instance_id")),
        _text(raw_part.get("id")),
        _text(raw_part.get("label")),
    ]
    exact_prefix = re.escape(component_id)
    for value in candidates:
        if not value:
            continue
        exact = re.search(rf"^{exact_prefix}[_ -](\d+)$", value, flags=re.IGNORECASE)
        if exact and 1 <= int(exact.group(1)) <= quantity:
            return int(exact.group(1))
        channel = re.search(
            r"(?:^|[_ .:-])(?:MOTOR|M|CH|CHANNEL|INSTANCE|UNIT)[_ .:-]?(\d+)(?:$|[_ .:-])",
            value,
            flags=re.IGNORECASE,
        )
        if channel and 1 <= int(channel.group(1)) <= quantity:
            return int(channel.group(1))
    return None


def _instance_index_from_net(
    raw_net: Mapping[str, Any],
    endpoint: Mapping[str, Any],
    quantity: int,
) -> int | None:
    values = [
        endpoint.get("source_instance_index"),
        endpoint.get("instance_index"),
        endpoint.get("part_id"),
        endpoint.get("pin"),
        endpoint.get("pin_name"),
        endpoint.get("pin_number"),
        raw_net.get("id"),
        raw_net.get("label"),
        raw_net.get("short_label"),
    ]
    values.extend(_list(raw_net.get("source_connection_ids")))
    for value in values:
        text = _text(value)
        if not text:
            continue
        match = re.search(
            r"(?:^|[^A-Za-z0-9])(?:MOTOR|M|CH|CHANNEL|OUTPUT|OUT)[_ .:-]?(\d+)(?:[^A-Za-z0-9]|$)",
            text,
            flags=re.IGNORECASE,
        )
        if match and 1 <= int(match.group(1)) <= quantity:
            return int(match.group(1))
    return None


def _component_capabilities(component: Mapping[str, Any]) -> set[str]:
    explicit = {_token(value) for value in _list(component.get("capabilities")) if _text(value)}
    return explicit | {_token(value) for value in infer_capabilities(component)}


def _pin_bundle_resolves(component: Mapping[str, Any], requested: Any) -> bool:
    labels = _expand_explicit_pin_bundle(requested)
    return bool(labels) and all(_resolve_pin(component, label) is not None for label in labels)


_ENDPOINT_MATCH_STOPWORDS = {
    "a", "an", "the", "component", "device", "module", "part", "node",
    "external", "internal", "ground", "air", "airborne", "front", "rear",
    "left", "right", "primary", "secondary", "one", "two",
}


def _endpoint_match_tokens(value: Any) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", _text(value).lower())
        if len(token) > 1 and token not in _ENDPOINT_MATCH_STOPWORDS
    }


def _material_identity(material: Mapping[str, Any]) -> str:
    return " ".join(_text(material.get(key)) for key in ("id", "name", "exact_part", "category", "why", "notes"))


def _material_for_missing_endpoint(endpoint_id: str, materials: Sequence[Mapping[str, Any]]) -> Dict[str, Any] | None:
    endpoint_tokens = _endpoint_match_tokens(endpoint_id)
    if not endpoint_tokens:
        return None
    endpoint_key = _safe_id(endpoint_id).lower()
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for material in materials:
        if not isinstance(material, Mapping) or not _text(material.get("id")):
            continue
        identity = _material_identity(material)
        lowered = identity.lower()
        if re.search(r"\b(tool|charger|smoke stopper|screw|standoff|heat shrink|strap|wire kit|support)\b", lowered):
            continue
        material_tokens = _endpoint_match_tokens(identity)
        overlap = endpoint_tokens & material_tokens
        if not overlap:
            continue
        material_key = _safe_id(material.get("id")).lower()
        score = 4 * len(overlap)
        if endpoint_tokens.issubset(material_tokens):
            score += 4
        if endpoint_key == material_key:
            score += 12
        elif endpoint_key.endswith(material_key) or material_key.endswith(endpoint_key):
            score += 5
        scored.append((score, dict(material)))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def _recovered_component_type(endpoint_id: str, material: Mapping[str, Any]) -> Tuple[str, str]:
    identity = f"{endpoint_id} {_material_identity(material)}".lower()
    if re.search(r"\b(monitor|display|screen|lcd|oled)\b", identity):
        return "Display", "display"
    if re.search(r"\b(battery|lipo|power source|power supply)\b", identity):
        return "Power Source", "power"
    if re.search(r"\b(antenna|receiver|transmitter|radio|vtx|rf)\b", identity):
        return "Communication", "communication"
    if re.search(r"\b(camera|sensor|lidar|imu)\b", identity):
        return "Sensor", "sensor"
    if re.search(r"\b(flight controller|controller|mcu|processor|computer)\b", identity):
        return "Controller", "compute"
    if re.search(r"\b(esc|motor driver|driver|h-bridge|power stage)\b", identity):
        return "Driver", "actuator"
    if re.search(r"\b(motor|buzzer|beeper|actuator|servo|pump|heater|speaker)\b", identity):
        return "Actuator", "actuator"
    if re.search(r"\b(connector|adapter|jack|terminal|port|pigtail)\b", identity):
        return "Connector", "communication"
    if re.search(r"\b(capacitor|resistor|inductor|diode|filter)\b", identity):
        return "Passive", "power"
    return "Other", "communication"


def recover_missing_connection_components(architecture: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Restore a missing logical component identity without inventing terminals.

    A component is recovered only when a connection already names the endpoint
    and exactly one BOM material clearly describes the same physical item.
    Connection labels may recover logical interfaces, but the recovered component
    has no physical terminals until Electrical Realization supplies evidence.
    """
    output = deepcopy(_dict(architecture))
    components = [dict(item) for item in _list(output.get("components")) if isinstance(item, Mapping)]
    connections = [dict(item) for item in _list(output.get("connections")) if isinstance(item, Mapping)]
    materials = [dict(item) for item in _list(output.get("materials")) if isinstance(item, Mapping)]
    component_ids = {_text(item.get("id")) for item in components if _text(item.get("id"))}
    recovered: List[Dict[str, Any]] = []

    missing_ids: List[str] = []
    for connection in connections:
        for endpoint_id in (_text(connection.get("from")), _text(connection.get("to"))):
            if endpoint_id and endpoint_id not in component_ids and endpoint_id not in missing_ids:
                missing_ids.append(endpoint_id)

    for endpoint_id in missing_ids:
        material = _material_for_missing_endpoint(endpoint_id, materials)
        if not material:
            continue
        pins: List[str] = []
        interfaces: List[str] = []
        for connection in connections:
            if endpoint_id not in {_text(connection.get("from")), _text(connection.get("to"))}:
                continue
            interface = _text(connection.get("interface") or connection.get("label"))
            if interface and interface not in interfaces:
                interfaces.append(interface)
        # Connection endpoint text is logical intent only. A recovered component
        # remains terminal-incomplete until Electrical Realization supplies an
        # authoritative catalog for this stable component ID.
        component_type, layer = _recovered_component_type(endpoint_id, material)
        if component_type == "Other" and len(pins) < 2:
            continue
        component = {
            "id": endpoint_id,
            "label": _text(material.get("exact_part") or material.get("name") or endpoint_id),
            "type": component_type,
            "layer": layer,
            "role": _text(material.get("why") or f"Connected endpoint recovered from architecture evidence for {endpoint_id}."),
            "part_id": _text(material.get("id")),
            "voltage": _text(material.get("voltage")),
            "interfaces": interfaces,
            "pins": pins,
            "quantity": 1,
            "description": _text(material.get("notes") or material.get("why")),
            "verification_status": "unverified",
            "recovered_from_connection_endpoints": True,
            "render_in_graph": True,
        }
        components.append(component)
        component_ids.add(endpoint_id)
        recovered.append({
            "component_id": endpoint_id,
            "material_id": _text(material.get("id")),
            "pins": [],
            "reason": "Recovered from a unique BOM match; physical terminals remain unresolved until verified realization evidence exists.",
        })

    output["components"] = components
    if recovered:
        output["schematic_endpoint_repairs"] = recovered
    return output, recovered


def _connection_is_wireless_relationship(connection: Mapping[str, Any]) -> bool:
    """Return True only for an explicitly over-air relationship.

    A component can be a Wi-Fi radio while its power, USB, UART, SPI, or GPIO
    connections are ordinary copper.  Treating the word ``Wi-Fi`` anywhere in
    an endpoint description as proof of an over-air link previously discarded
    every conductive connection to a Wi-Fi module.
    """
    if (
        connection.get("conductive") is False
        or connection.get("wirelessLink")
        or connection.get("nonConductiveRelationship")
        or _text(connection.get("signal_role")).lower().replace("_", " ") == "air link"
    ):
        return True
    kind = _text(connection.get("kind") or connection.get("wire_kind")).lower()
    from_pin = _text(connection.get("from_pin") or connection.get("from_interface_id"))
    to_pin = _text(connection.get("to_pin") or connection.get("to_interface_id"))
    pin_text = f"{from_pin} {to_pin}".lower()
    relationship_text = " ".join(
        _text(connection.get(key))
        for key in ("label", "short_label", "interface", "wire", "description", "reason", "protocol")
    ).lower()

    explicit_over_air = bool(re.search(
        r"\b(?:over[- ]?air|wireless(?:\s+[a-z0-9.-]+){0,4}\s+link|"
        r"wi[- ]?fi(?:\s+[a-z0-9.-]+){0,3}\s+link|bluetooth(?:\s+[a-z0-9.-]+){0,3}\s+link|"
        r"rf link|radio link|air link|telemetry link|antenna link)\b",
        relationship_text,
    ))
    antenna_endpoints = bool(re.search(r"\b(?:antenna|rf|radio|air)\b", pin_text))

    # Explicit electrical terminals and electrical relationship kinds remain
    # conductive unless the relationship itself is clearly an RF/air link.
    conductive_pin = bool(re.search(
        r"(?:^|[^a-z0-9])(?:v(?:in|out|bus|cc|dd)?|[0-9]+v|gnd|ground|vss|"
        r"tx|rx|sda|scl|mosi|miso|sck|clk|cs|usb|d\+|d-|pwm|dir|gpio|"
        r"canh|canl|a\+|a-|b\+|b-)(?:$|[^a-z0-9])",
        pin_text,
    ))
    if kind in {"resource", "power", "signal", "control", "data", "digital", "analog"} and conductive_pin:
        return bool(explicit_over_air and antenna_endpoints)
    if from_pin and to_pin and conductive_pin and not antenna_endpoints:
        return False
    return explicit_over_air


def _connection_is_nonconductive_relationship(connection: Mapping[str, Any]) -> bool:
    """Reject physical/context relationships that may be mislabeled as signal/data.

    Architecture models occasionally describe optical fields of view, fiducial
    visibility, acoustic paths, or spatial relationships using generic
    ``signal``/``data`` kinds. Those are useful system relationships, but they
    are not copper conductors and must never become editable schematic nets.
    """
    kind = _text(connection.get("kind") or connection.get("wire_kind")).lower()
    if kind in {
        "mechanical", "structural", "spatial", "optical", "acoustic",
        "fluid", "thermal", "magnetic", "field_of_view", "line_of_sight",
    }:
        return True
    text = " ".join(
        _text(connection.get(key))
        for key in (
            "label", "short_label", "interface", "wire", "description",
            "reason", "protocol", "from_pin", "to_pin",
            "from_interface", "to_interface",
        )
    ).lower()
    return bool(re.search(
        r"\b(?:optical(?:\s+path)?|field[- ]?of[- ]?view|line[- ]?of[- ]?sight|"
        r"lens\s+field|camera\s+view|tag\s+face|fiducial\s+visibility|"
        r"acoustic\s+path|sound\s+field|thermal\s+path|heat\s+flow|"
        r"airflow|fluid\s+path|mechanical\s+link|mounting\s+relationship)\b",
        text,
    ))


def _connection_is_conductive(connection: Mapping[str, Any]) -> bool:
    """Identify an explicit physical electrical relationship without inventing one."""
    kind = _text(connection.get("kind") or connection.get("wire_kind")).lower()
    if (
        _connection_is_nonconductive_relationship(connection)
        or _connection_is_wireless_relationship(connection)
    ):
        return False
    if kind in {"resource", "power", "signal", "control", "data", "digital", "analog"}:
        return True
    return bool(
        _text(connection.get("from_pin") or connection.get("from_interface"))
        and _text(connection.get("to_pin") or connection.get("to_interface"))
    )


def _is_electrical_component(
    component: Mapping[str, Any],
    connected_ids: set[str],
    conductive_connected_ids: set[str] | None = None,
) -> bool:
    component_id = _text(component.get("id"))
    if not component_id or component.get("support_only") is True:
        return False
    conductive_connected_ids = conductive_connected_ids or set()
    type_name = _text(component.get("type")).lower()
    layer = _text(component.get("layer")).lower()
    capabilities = _component_capabilities(component)

    # External operating devices are conditional, not categorically non-electrical.
    # A phone connected only over Wi-Fi stays out of the copper schematic, while a
    # handheld radio or monitor with an explicit battery/connector path stays in.
    conditional_external = type_name in {"external interface", "external device"}
    if type_name in NON_ELECTRICAL_TYPES and not (
        conditional_external and component_id in conductive_connected_ids
    ):
        return False
    if layer in NON_ELECTRICAL_LAYERS or "mechanical_structure" in capabilities:
        return False
    text = " ".join(_text(component.get(key)) for key in ("type", "layer", "role", "label", "description")).lower()
    if re.search(r"\b(setup laptop|user-owned laptop|external development|service interface|setup interface)\b", text):
        return False
    # A standalone beacon, handheld radio, or other internally powered device
    # with no architecture relationship is context, not a schematic part. Only a
    # real conductive relationship is sufficient for conditional external parts.
    if "self_powered" in capabilities and component_id not in connected_ids:
        return False
    if conditional_external and component_id not in conductive_connected_ids:
        return False
    if re.search(r"\b(mechanical|frame|chassis|tray|wheel|caster|mount|enclosure)\b", text) and component_id not in connected_ids:
        return False
    return component_id in connected_ids or bool(_component_pins(component))


def _connection_pin_requirements(raw_connections: Sequence[Mapping[str, Any]]) -> Dict[str, List[str]]:
    """Collect architecture endpoint labels as non-authoritative match requests.

    These labels may help match or alias an already verified terminal, but they
    never expand a connector/module/IC catalog and never create a conductor.
    """
    required: Dict[str, List[str]] = {}
    for connection in raw_connections:
        if not isinstance(connection, Mapping):
            continue
        for component_key, pin_key, interface_key in (
            ("from", "from_pin", "from_interface"),
            ("to", "to_pin", "to_interface"),
        ):
            component_id = _text(connection.get(component_key))
            if not component_id:
                continue
            # A normalized typed-interface ID is provenance, not a physical pin.
            # Preserve the architecture-authored label only as a requested match
            # against a verified catalog; it has no terminal authority itself.
            label = _text(connection.get(pin_key)) or _text(connection.get(interface_key))
            if not label:
                continue
            # Preserve exact bundles as one terminal only when the architecture
            # intentionally names a connector/pair.  Comma-separated H-bridge
            # bundles are left to the quantity/instance planner.
            if "," in label and not re.search(r"usb|connector|cable", label, flags=re.IGNORECASE):
                continue
            required.setdefault(component_id, [])
            if label not in required[component_id]:
                required[component_id].append(label)
    return required


def _pin_semantic_role(value: Any) -> str:
    """Classify only explicit polarity/return labels for alias reconciliation."""
    raw = _text(value).strip().lower()
    # Polarized passives often expose the physical terminals literally as +/−.
    # Recognize those before token/word-boundary matching so generated aliases
    # such as POSITIVE and GND bind to the rendered terminals instead of adding
    # hidden pseudo-pins that the router cannot anchor.
    if raw in {"-", "−", "neg", "negative", "minus"}:
        return "return"
    if raw in {"+", "＋", "pos", "positive", "plus"}:
        return "positive"
    token = _token(value)
    if not token:
        return ""
    if re.search(
        r"(?:^|_)(?:gnd|ground|return|negative|neg|minus|0v|bat-|b-|vin-|vout-|pack_neg|xt60_neg|dc_neg|barrel_neg)(?:$|_)",
        token,
    ):
        return "return"
    if re.search(
        r"(?:^|_)(?:positive|pos|plus|vbat|vcc|vdd|bat\+|b\+|vin\+|vout\+|pack_pos|xt60_pos|dc_pos|barrel_pos)(?:$|_)",
        token,
    ):
        return "positive"
    return ""


def _attach_unique_semantic_pin_alias(
    component: MutableMapping[str, Any],
    label: Any,
    *,
    source: str,
) -> bool:
    """Map a generic POSITIVE/GND alias onto one proven canonical terminal."""
    role = _pin_semantic_role(label)
    if not role:
        return False
    pins = [pin for pin in _list(component.get("pins")) if isinstance(pin, MutableMapping)]
    candidates = [
        pin for pin in pins
        if _pin_semantic_role(pin.get("label") or pin.get("name") or pin.get("number")) == role
    ]
    if len(candidates) != 1:
        return False
    alias = _text(label)
    token = _token(label)
    aliases = [_text(value) for value in _list(candidates[0].get("aliases")) if _text(value)]
    aliases.extend([alias, token])
    candidates[0]["aliases"] = list(dict.fromkeys(value for value in aliases if value))
    candidates[0].setdefault("semantic_alias_sources", [])
    if source not in candidates[0]["semantic_alias_sources"]:
        candidates[0]["semantic_alias_sources"].append(source)
    return True


def _augment_component_pins_from_connections(
    component: Mapping[str, Any],
    required_labels: Sequence[str],
) -> List[Dict[str, Any]]:
    """Compatibility shim: architecture labels may alias, never create, pins.

    The historical implementation appended a new physical pin whenever a
    connection mentioned a label such as GPIO18/PA9/TX2. That authority leak is
    intentionally removed. A requested label can only bind to an already
    authoritative terminal (including one unique semantic power/return alias).
    """
    pins = _component_pins(component)
    working = {**dict(component), "pins": pins, "physical_terminal_authority": bool(pins)}
    for required_label in required_labels:
        for label in _expand_explicit_pin_bundle(required_label):
            if _resolve_pin(working, label):
                continue
            _attach_unique_semantic_pin_alias(working, label, source="architecture_connection_request")
    return pins


PCB_READINESS_FIELDS = (
    "manufacturer", "mpn", "manufacturer_part_number", "package", "package_name",
    "schematic_symbol", "schematic_symbol_status", "symbol_verification_status",
    "footprint", "footprint_name", "footprint_status", "footprint_verification_status",
    "pin_pad_map", "pin_to_pad_mapping", "pin_pad_mapping_status",
    "key_ratings", "electrical_ratings", "ratings", "evidence", "evidence_ids",
    "evidence_status", "datasheet_url", "datasheet_id", "placement_constraints",
    "pcb_placement_constraints", "mechanical_dimensions", "package_dimensions",
    "lifecycle_status", "availability_status", "pcb_bound", "board_mounted",
)


def _merge_pcb_readiness_metadata(component: Mapping[str, Any], material: Mapping[str, Any] | None) -> Dict[str, Any]:
    output = dict(component)
    source = dict(material or {})
    for field in PCB_READINESS_FIELDS:
        if output.get(field) in (None, "", [], {}):
            value = source.get(field)
            if value not in (None, "", [], {}):
                output[field] = deepcopy(value)
    nested = {}
    if isinstance(source.get("pcb_readiness"), Mapping):
        nested.update(deepcopy(dict(source["pcb_readiness"])))
    if isinstance(source.get("pcbReadiness"), Mapping):
        nested.update(deepcopy(dict(source["pcbReadiness"])))
    if isinstance(output.get("pcb_readiness"), Mapping):
        nested.update(deepcopy(dict(output["pcb_readiness"])))
    if isinstance(output.get("pcbReadiness"), Mapping):
        nested.update(deepcopy(dict(output["pcbReadiness"])))
    if nested:
        output["pcb_readiness"] = nested
    return output


def _realized_interface_pins(electrical_design: Mapping[str, Any], interface_id: Any) -> tuple[str, str] | None:
    """Return only allocator-approved source/target physical terminals."""
    target_id = _text(interface_id)
    if not target_id:
        return None
    verified = {"document_supported", "deterministically_verified", "user_verified"}
    for intent in _list(electrical_design.get("interface_intents")):
        if not isinstance(intent, Mapping) or _text(intent.get("architecture_interface_id")) != target_id:
            continue
        source = _dict(intent.get("source"))
        target = _dict(intent.get("target"))
        source_pin = _text(source.get("physical_terminal"))
        target_pin = _text(target.get("physical_terminal"))
        if (
            source_pin and target_pin
            and _text(source.get("physical_terminal_status")) in verified
            and _text(target.get("physical_terminal_status")) in verified
            and _text(source.get("physical_terminal_id"))
            and _text(target.get("physical_terminal_id"))
        ):
            return source_pin, target_pin
        return None
    return None


def _architecture_components(architecture: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    raw_connections = [item for item in _list(architecture.get("connections")) if isinstance(item, Mapping)]
    materials_by_id = {
        _text(item.get("id")): item
        for item in _list(architecture.get("materials"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    connected_ids = {
        _text(endpoint)
        for connection in raw_connections
        for endpoint in (connection.get("from"), connection.get("to"))
        if _text(endpoint)
    }
    conductive_connected_ids = {
        _text(endpoint)
        for connection in raw_connections
        if _connection_is_conductive(connection)
        for endpoint in (connection.get("from"), connection.get("to"))
        if _text(endpoint)
    }
    endpoint_pin_requirements = _connection_pin_requirements(raw_connections)
    electrical_design = _dict(architecture.get("electrical_design") or _dict(architecture.get("system_model")).get("electrical_design"))
    components = []
    by_id: Dict[str, Dict[str, Any]] = {}
    for raw in _list(architecture.get("components")):
        if not isinstance(raw, Mapping) or not _is_electrical_component(
            raw, connected_ids, conductive_connected_ids
        ):
            continue
        component = dict(raw)
        component_id = _text(component.get("id"))
        material = materials_by_id.get(_text(component.get("part_id")))
        component = _merge_pcb_readiness_metadata(component, material)
        component = enrich_component_with_pin_catalog(
            component,
            material,
            electrical_design,
        )
        component["pins"] = _augment_component_pins_from_connections(
            component,
            endpoint_pin_requirements.get(component_id, []),
        )
        components.append(component)
        by_id[component_id] = component
    return components, by_id


def _pin_aliases(pin: Mapping[str, Any]) -> set[str]:
    values = [pin.get("number"), pin.get("label"), pin.get("name"), pin.get("function")]
    values.extend(_list(pin.get("aliases")))
    values.extend(_list(pin.get("preferred_aliases")))
    return {_token(value) for value in values if _token(value)}


def _preferred_pin_match(matches: Sequence[Mapping[str, Any]], requested_key: str) -> Dict[str, Any] | None:
    preferred = [
        pin for pin in matches
        if requested_key in {_token(value) for value in _list(pin.get("preferred_aliases")) if _token(value)}
    ]
    if len(preferred) == 1:
        return dict(preferred[0])
    return None


def _resolve_pin(component: Mapping[str, Any], requested: Any) -> Dict[str, Any] | None:
    key = _token(requested)
    if not key:
        return None
    matches = [pin for pin in _list(component.get("pins")) if isinstance(pin, Mapping) and key in _pin_aliases(pin)]
    if len(matches) == 1:
        return dict(matches[0])
    preferred = _preferred_pin_match(matches, key)
    if preferred:
        return preferred
    # Conservative suffix aliasing supports labels such as GPIO16_RX2 vs RX2,
    # but never chooses among multiple matches.
    matches = [
        pin for pin in _list(component.get("pins")) if isinstance(pin, Mapping)
        and any(alias.endswith(f"_{key}") or key.endswith(f"_{alias}") for alias in _pin_aliases(pin))
    ]
    if len(matches) == 1:
        return dict(matches[0])
    return _preferred_pin_match(matches, key)


def _support_pins(symbol_type: str, raw_pins: Sequence[Any] | None = None) -> List[Dict[str, Any]]:
    """Do not mint physical terminals for model-authored support parts.

    Support-network synthesis/part selection is intentionally outside this
    refactor. Until a support component has its own SelectedPart + verified
    terminal catalog, a model-proposed A/B/IN/OUT label is semantic topology,
    not physical-pin authority, and is therefore not drawable as a wired part.
    """
    return []


def _symbol_type(component: Mapping[str, Any], requested: Any = None) -> str:
    requested_name = _text(requested).lower()
    if requested_name in SYMBOL_TYPES:
        return requested_name
    text = " ".join(_text(component.get(key)) for key in ("type", "role", "label", "description")).lower()
    for symbol in ("resistor", "capacitor", "inductor", "diode", "led", "pushbutton", "potentiometer"):
        if re.search(rf"\b{re.escape(symbol)}\b", text):
            return symbol
    if re.search(r"\b(?:emergency[- ]?stop|e[- ]?stop|estop)\b", text) and len(_component_pins(component)) > 2:
        # A dual-contact E-stop is not a mysterious two-pin toggle. Render a
        # labeled multi-terminal safety block so every NC/status contact remains
        # visible and routable.
        return "blank_ic"
    if re.search(r"\b(microswitch|limit switch|toggle switch|dry contact|switch)\b", text):
        return "blank_ic" if len(_component_pins(component)) > 2 else "switch"
    if re.search(r"\b(connector|terminal block|header|jack)\b", text):
        return "connector"
    return "blank_ic"


def _normalized_connector_pins(component: Mapping[str, Any], pins: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Return verified connector terminals unchanged.

    Connector polarity/count is physical evidence and is no longer inferred
    from names such as XT60/XT90. An explicit connector specification or
    provider-backed terminal catalog must supply those contacts.
    """
    return [dict(pin) for pin in pins if isinstance(pin, Mapping) and pin.get("physical_terminal_authority") is True]


def _canonical_part(
    component: Mapping[str, Any],
    raw: Mapping[str, Any] | None = None,
    part_id_override: str = "",
    source_instance_index: int | None = None,
    source_instance_count: int = 1,
) -> Dict[str, Any]:
    raw = raw or {}
    component_id = _text(component.get("id"))
    part_id = _text(part_id_override) or component_id
    symbol_type = _symbol_type(component, raw.get("symbol_type"))
    pins = (
        _quantity_instance_pins(component, source_instance_index, source_instance_count)
        if source_instance_index and source_instance_count > 1
        else _component_pins(component)
    )
    if symbol_type in {"connector", "blank_connector"}:
        pins = _normalized_connector_pins(component, pins)
    result = {
        "id": part_id,
        "source_component_id": component_id,
        "source_component_ids": [component_id],
        "source_kind": "architecture_component",
        "label": _compact_text(raw.get("label") or component.get("label") or component.get("name") or component_id, 100),
        "ref": _compact_text(raw.get("ref"), 16),
        "symbol_type": symbol_type,
        "role": _compact_text(component.get("role") or component.get("description"), 180),
        "value": _compact_text(raw.get("value") or component.get("voltage"), 80),
        "pins": deepcopy(pins),
        "placement_group": _text(raw.get("placement_group") or component.get("layer") or "functional"),
        "rationale": _compact_text(raw.get("rationale"), 220),
        "verification_status": _text(component.get("verification_status") or "unverified"),
        "source_component_type": _text(component.get("type")),
        "source_component_layer": _text(component.get("layer")),
        "source_capabilities": sorted(_component_capabilities(component))[:24],
        "pin_catalog_id": _text(component.get("pin_catalog_id")),
        "pin_catalog_source": _text(component.get("pin_catalog_source")),
        "pin_catalog_complete": bool(component.get("pin_catalog_complete")),
        "pin_catalog_pin_count": int(component.get("pin_catalog_pin_count") or len(pins)),
        "flexible_gpio_matrix": bool(component.get("flexible_gpio_matrix")),
        "assigned_physical_terminal_ids": deepcopy(_list(component.get("assigned_physical_terminal_ids"))),
        "physical_terminal_allocation_complete": bool(component.get("physical_terminal_allocation_complete")),
        "manufacturer": _text(component.get("manufacturer")),
        "mpn": _text(component.get("mpn") or component.get("manufacturer_part_number")),
        "package": _text(component.get("package") or component.get("package_name")),
        "schematic_symbol": deepcopy(component.get("schematic_symbol") or component.get("symbol") or {}),
        "symbol_verification_status": _text(component.get("symbol_verification_status") or component.get("schematic_symbol_status")),
        "footprint": deepcopy(component.get("footprint") or component.get("footprint_name") or {}),
        "footprint_verification_status": _text(component.get("footprint_verification_status") or component.get("footprint_status")),
        "pin_pad_map": deepcopy(component.get("pin_pad_map") or component.get("pin_to_pad_mapping") or {}),
        "pin_pad_mapping_status": _text(component.get("pin_pad_mapping_status") or component.get("pin_mapping_status")),
        "key_ratings": deepcopy(component.get("key_ratings") or component.get("electrical_ratings") or component.get("ratings") or {}),
        "evidence": deepcopy(component.get("evidence") or component.get("evidence_ids") or []),
        "evidence_status": _text(component.get("evidence_status") or component.get("verification_status")),
        "datasheet_url": _text(component.get("datasheet_url")),
        "datasheet_id": _text(component.get("datasheet_id")),
        "placement_constraints": deepcopy(component.get("pcb_placement_constraints") or component.get("placement_constraints") or {}),
        "mechanical_dimensions": deepcopy(component.get("mechanical_dimensions") or component.get("package_dimensions") or {}),
        "lifecycle_status": _text(component.get("lifecycle_status")),
        "availability_status": _text(component.get("availability_status")),
        "pcb_bound": component.get("pcb_bound") if isinstance(component.get("pcb_bound"), bool) else component.get("board_mounted"),
        "pcb_readiness": deepcopy(component.get("pcb_readiness") or component.get("pcbReadiness") or {}),
    }
    if source_instance_index and source_instance_count > 1:
        result.update({
            "source_instance_index": source_instance_index,
            "source_instance_count": source_instance_count,
            "source_instance_id": part_id,
            "quantity_parent_id": component_id,
        })
    return result


def _support_part(raw: Mapping[str, Any], index: int) -> Dict[str, Any] | None:
    support_kind = _text(raw.get("support_kind") or raw.get("kind")).lower()
    symbol_type = _text(raw.get("symbol_type")).lower() or SUPPORT_SYMBOLS.get(support_kind, "")
    if symbol_type not in SYMBOL_TYPES:
        return None
    if symbol_type in {"datasheet_ic", "connector", "blank_connector", "switch", "pushbutton"}:
        # Safety switches and dry contacts must be canonical architecture parts.
        # A zero-memory schematic agent may not invent a floating switch as a
        # support network because it looks like unexplained hardware on canvas.
        return None
    if symbol_type == "blank_ic" and support_kind not in ACTIVE_SUPPORT_KINDS:
        return None
    part_id = _safe_id(raw.get("id")) or f"support_{support_kind or symbol_type}_{index + 1}"
    pins = _support_pins(symbol_type, _list(raw.get("pins")))
    if not pins:
        return None
    basis = _compact_text(raw.get("evidence_basis") or raw.get("rationale"), 240)
    if not basis:
        return None
    return {
        "id": part_id,
        "source_component_ids": [],
        "source_kind": "ai_support_network",
        "support_kind": support_kind or symbol_type,
        "label": _compact_text(raw.get("label") or raw.get("value") or support_kind or symbol_type, 100),
        "ref": _compact_text(raw.get("ref"), 16),
        "symbol_type": symbol_type,
        "role": _compact_text(raw.get("role") or f"{support_kind or symbol_type} support network", 180),
        "value": _compact_text(raw.get("value"), 80),
        "pins": pins,
        "placement_group": _text(raw.get("placement_group") or "support"),
        "rationale": basis,
        "evidence_basis": basis,
        "assumption": bool(raw.get("assumption", True)),
        "verification_status": _text(raw.get("verification_status") or "requires_review"),
        "manufacturer": _text(raw.get("manufacturer")),
        "mpn": _text(raw.get("mpn") or raw.get("manufacturer_part_number")),
        "package": _text(raw.get("package") or raw.get("package_name")),
        "schematic_symbol": deepcopy(raw.get("schematic_symbol") or {}),
        "symbol_verification_status": _text(raw.get("symbol_verification_status") or raw.get("schematic_symbol_status")),
        "footprint": deepcopy(raw.get("footprint") or raw.get("footprint_name") or {}),
        "footprint_verification_status": _text(raw.get("footprint_verification_status") or raw.get("footprint_status")),
        "pin_pad_map": deepcopy(raw.get("pin_pad_map") or raw.get("pin_to_pad_mapping") or {}),
        "pin_pad_mapping_status": _text(raw.get("pin_pad_mapping_status") or raw.get("pin_mapping_status")),
        "key_ratings": deepcopy(raw.get("key_ratings") or raw.get("electrical_ratings") or raw.get("ratings") or {}),
        "evidence": deepcopy(raw.get("evidence") or raw.get("evidence_ids") or []),
        "evidence_status": _text(raw.get("evidence_status") or raw.get("verification_status")),
        "placement_constraints": deepcopy(raw.get("pcb_placement_constraints") or raw.get("placement_constraints") or {}),
        "mechanical_dimensions": deepcopy(raw.get("mechanical_dimensions") or raw.get("package_dimensions") or {}),
        "lifecycle_status": _text(raw.get("lifecycle_status")),
        "availability_status": _text(raw.get("availability_status")),
        "pcb_bound": raw.get("pcb_bound") if isinstance(raw.get("pcb_bound"), bool) else True,
        "pcb_readiness": deepcopy(raw.get("pcb_readiness") or raw.get("pcbReadiness") or {}),
    }


def _endpoint_key(part_id: str, pin: Mapping[str, Any]) -> str:
    return f"{part_id}:{_text(pin.get('number'))}"


def _part_is_driver(part: Mapping[str, Any]) -> bool:
    source_type = _text(part.get("source_component_type")).lower()
    label = _text(part.get("label")).lower()
    capabilities = {_token(value) for value in _list(part.get("source_capabilities")) if _text(value)}
    return (
        "driver" in source_type
        or bool(capabilities & {"motor_driver", "actuator_driver", "h_bridge", "drives_load"})
        or bool(re.search(r"\b(?:esc|motor driver|h[- ]?bridge|actuator driver|power driver)\b", label))
    )


def _part_is_motor_load(part: Mapping[str, Any]) -> bool:
    text = " ".join(
        _text(part.get(key))
        for key in ("source_component_type", "source_component_layer", "label", "role")
    ).lower()
    return bool(re.search(r"\b(?:actuator|motor|gearmotor|brushless|brushed motor)\b", text))


def _looks_like_driver_output_pin(value: Any) -> bool:
    token = _token(value)
    return bool(re.fullmatch(
        r"(?:m\d+(?:_?s\d+|_?[abcuvw])|m\d+[ab]|motor(?:_out)?_?\d*_[abcuvw]|out_?[abc]\d*|load[+-])",
        token,
    ))


def _looks_like_motor_terminal(value: Any) -> bool:
    token = _token(value)
    return bool(re.fullmatch(r"(?:[abcuvw]|m[+-]|motor[+-]|phase_[abcuvw])", token))


def _endpoints_form_motor_output_path(
    endpoints: Sequence[Mapping[str, Any]],
    parts_by_id: Mapping[str, Mapping[str, Any]],
) -> bool:
    for endpoint in endpoints:
        driver = parts_by_id.get(_text(endpoint.get("part_id"))) or {}
        driver_pin = endpoint.get("pin") or endpoint.get("pin_number")
        if not (_part_is_driver(driver) and _looks_like_driver_output_pin(driver_pin)):
            continue
        for peer in endpoints:
            if peer is endpoint:
                continue
            load = parts_by_id.get(_text(peer.get("part_id"))) or {}
            if _part_is_motor_load(load) and _looks_like_motor_terminal(
                peer.get("pin") or peer.get("pin_number")
            ):
                return True
    return False


def _normalize_net_class(
    raw_class: Any,
    endpoints: Sequence[Mapping[str, Any]],
    parts_by_id: Mapping[str, Mapping[str, Any]],
) -> str:
    # Classifying a proven driver-phase-to-motor conductor as MOTOR_OUTPUT is
    # representational normalization. The topology and terminals already exist.
    if _endpoints_form_motor_output_path(endpoints, parts_by_id):
        return "MOTOR_OUTPUT"
    return _text(raw_class or "SIGNAL").upper()


def _normalize_net(
    raw: Mapping[str, Any],
    index: int,
    parts_by_id: Mapping[str, Mapping[str, Any]],
    component_by_id: Mapping[str, Mapping[str, Any]],
    diagnostics: MutableMapping[str, List[Any]],
) -> Dict[str, Any] | None:
    endpoints: List[Dict[str, Any]] = []
    seen = set()
    for raw_endpoint in _list(raw.get("endpoints")):
        if not isinstance(raw_endpoint, Mapping):
            continue
        part_id = _text(raw_endpoint.get("part_id") or raw_endpoint.get("partId"))
        part = parts_by_id.get(part_id)
        if not part:
            diagnostics["dropped_endpoints"].append({"net": _text(raw.get("id")), "reason": "unknown_part", "endpoint": dict(raw_endpoint)})
            continue
        pin = _resolve_pin(part, raw_endpoint.get("pin") or raw_endpoint.get("pin_name") or raw_endpoint.get("pin_number"))
        source_ids = _list(part.get("source_component_ids"))
        if not pin and source_ids:
            component = component_by_id.get(_text(source_ids[0]))
            pin = _resolve_pin(component or {}, raw_endpoint.get("pin") or raw_endpoint.get("pin_name") or raw_endpoint.get("pin_number"))
        elif not pin:
            requested = _token(raw_endpoint.get("pin") or raw_endpoint.get("pin_name") or raw_endpoint.get("pin_number"))
            matches = [candidate for candidate in _list(part.get("pins")) if isinstance(candidate, Mapping) and requested in _pin_aliases(candidate)]
            pin = dict(matches[0]) if len(matches) == 1 else None
        if not pin:
            diagnostics["dropped_endpoints"].append({"net": _text(raw.get("id")), "reason": "unknown_or_ambiguous_pin", "endpoint": dict(raw_endpoint)})
            continue
        if _text(part.get("source_kind")) == "architecture_component":
            terminal_id = _text(pin.get("physical_terminal_id"))
            allocated_ids = {_text(value) for value in _list(part.get("assigned_physical_terminal_ids")) if _text(value)}
            if not terminal_id or terminal_id not in allocated_ids:
                diagnostics["dropped_endpoints"].append({
                    "net": _text(raw.get("id")),
                    "reason": "physical_terminal_not_allocated_by_electrical_realization",
                    "endpoint": dict(raw_endpoint),
                    "physical_terminal_id": terminal_id,
                })
                continue
        key = _endpoint_key(part_id, pin)
        if key in seen:
            continue
        seen.add(key)
        endpoints.append({
            "part_id": part_id,
            "pin": _text(pin.get("label")) or _text(pin.get("number")),
            "pin_number": _text(pin.get("number")),
        })
    if len(endpoints) < 2:
        diagnostics["dropped_nets"].append({"id": _text(raw.get("id")), "reason": "fewer_than_two_valid_endpoints"})
        return None
    if len({_text(endpoint.get("part_id")) for endpoint in endpoints}) < 2 and not raw.get("allow_internal_connection"):
        diagnostics["dropped_nets"].append({
            "id": _text(raw.get("id")),
            "reason": "same_part_only_net_is_not_an_external_connection",
        })
        return None
    net_id = _safe_id(raw.get("id")) or f"net_{index + 1}"
    return {
        "id": net_id,
        "label": _compact_text(raw.get("label") or net_id, 100),
        "net_class": _normalize_net_class(
            raw.get("net_class") or raw.get("netClass") or "SIGNAL", endpoints, parts_by_id
        ),
        "endpoints": endpoints,
        "source_connection_ids": [_text(item) for item in _list(raw.get("source_connection_ids")) if _text(item)],
        "connection_segments": [dict(item) for item in _list(raw.get("connection_segments")) if isinstance(item, Mapping)],
        "rationale": _compact_text(raw.get("rationale"), 240),
        "confidence": _confidence(raw.get("confidence")),
        "verification_required": bool(raw.get("verification_required")),
    }


def _connection_fallback_nets(
    connection: Mapping[str, Any],
    index: int,
    parts_by_id: Mapping[str, Mapping[str, Any]],
    component_by_id: Mapping[str, Mapping[str, Any]],
    diagnostics: MutableMapping[str, List[Any]],
) -> List[Dict[str, Any]]:
    """Deprecated authority boundary: architecture edges never become nets.

    Architecture connections seed InterfaceIntent upstream. Only the canonical
    Electrical Realization SemanticNetlist can authorize physical connectivity.
    Keep this helper as a compatibility no-op so stale callers fail closed.
    """
    connection_id = _text(connection.get("id")) or f"connection_{index + 1}"
    diagnostics.setdefault("omitted_architecture_connections", []).append({
        "id": connection_id,
        "reason": "architecture_connection_is_logical_intent_not_physical_net_authority",
        "from": _text(connection.get("from")),
        "to": _text(connection.get("to")),
    })
    return []


def _expand_quantity_pin_matrix(value: Any, quantity: int) -> List[Tuple[int, str, str]]:
    """Expand explicit channel-range plus terminal-bundle notation.

    ``M1-M4 U/V/W`` becomes ``(1, "M1 U", "U")`` through
    ``(4, "M4 W", "W")``. No channels or terminal names are inferred.
    """
    label = re.sub(r"\s+", " ", _text(value)).strip()
    match = re.fullmatch(
        r"([A-Za-z_]+)(\d+)\s*-\s*([A-Za-z_]*)(\d+)[ _:-]+(.+)",
        label,
    )
    if not match:
        return []
    prefix_a, start_text, prefix_b, end_text, terminal_bundle = match.groups()
    if prefix_b and prefix_b.lower() != prefix_a.lower():
        return []
    start, end = int(start_text), int(end_text)
    if start != 1 or end != quantity:
        return []
    terminals = _expand_explicit_pin_bundle(terminal_bundle)
    if len(terminals) < 2:
        return []
    return [
        (instance_index, f"{prefix_a}{instance_index} {terminal}", terminal)
        for instance_index in range(start, end + 1)
        for terminal in terminals
    ]


def _quantity_suffix_base(value: Any, quantity: int) -> Tuple[str, bool]:
    """Return the base label for explicit aggregate notation such as ``VIN x4``.

    The architecture already states the physical multiplicity, so expanding the
    notation is representational rather than electrical inference.
    """
    label = re.sub(r"\s+", " ", _text(value)).strip()
    if not label:
        return "", False
    match = re.fullmatch(rf"(.+?)\s*(?:x|×)\s*{quantity}", label, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip(), True
    match = re.fullmatch(rf"(.+?)\s+channels?\s*(?:x|×)?\s*{quantity}", label, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip(), True
    return label, False


def _append_projection_pin(part: Mapping[str, Any], label: str) -> None:
    """Deprecated no-op: projection labels are not physical-pin authority."""
    return None



def _explicit_instance_pin_groups(value: Any, quantity: int) -> List[List[str]]:
    """Return one explicit terminal group per physical quantity instance.

    Examples include ``M1A/B/C;M2A/B/C;M3A/B/C;M4A/B/C`` and
    ``A/B/C;motor_2_A/B/C;motor_3_A/B/C;motor_4_A/B/C``.  The semicolon
    groups are authoritative instance declarations, not inferred ordering.
    """
    label = re.sub(r"\s+", " ", _text(value)).strip()
    groups = [item.strip() for item in re.split(r"\s*(?:;|\n|\|)\s*", label) if item.strip()]
    if len(groups) != quantity:
        return []
    expanded = [_expand_explicit_pin_bundle(group) for group in groups]
    if not expanded or any(not group for group in expanded):
        return []
    widths = {len(group) for group in expanded}
    return expanded if len(widths) == 1 else []


def _local_instance_terminal(label: str, instance_index: int) -> str:
    """Strip only an explicit instance prefix from a repeated-part terminal."""
    clean = re.sub(r"\s+", " ", _text(label)).strip()
    patterns = (
        rf"^(?:motor|motor_set|channel|ch|m)[ _.-]*{instance_index}[ _.:/-]+(.+)$",
        rf"^M{instance_index}([A-Za-z+-])$",
    )
    for pattern in patterns:
        match = re.match(pattern, clean, flags=re.IGNORECASE)
        if match and _text(match.group(1)):
            return _text(match.group(1))
    return clean


def _explicit_instance_bundle_nets(
    connection: Mapping[str, Any],
    source_part_ids: Sequence[str],
    target_part_ids: Sequence[str],
    parts_by_id: Mapping[str, Mapping[str, Any]],
    component_by_id: Mapping[str, Mapping[str, Any]],
    diagnostics: MutableMapping[str, List[Any]],
) -> List[Dict[str, Any]]:
    """Fail closed: architecture conductor bundles are logical intent only."""
    diagnostics.setdefault("omitted_architecture_connections", []).append({
        "id": _text(connection.get("id")),
        "reason": "architecture_bundle_is_not_semantic_net_authority",
    })
    return []

def _quantity_connection_fallback_nets(*args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
    """Deprecated no-op; quantity architecture edges are not physical nets."""
    return []


def _complete_explicit_return_paths(
    parts: Sequence[Mapping[str, Any]],
    nets: List[Dict[str, Any]],
    diagnostics: MutableMapping[str, List[Any]],
) -> None:
    """Fail closed: return connectivity belongs to SemanticNetlist.

    A schematic normalizer may never attach a GND/return terminal merely because
    architecture/component text suggests one. Missing return connectivity remains
    an Electrical Realization obligation.
    """
    diagnostics.setdefault("warnings", []).append(
        "Legacy return-path completion is disabled; SemanticNetlist is the physical-connectivity authority."
    )
    return None

def _distribute_grouped_net_endpoints(
    raw_net: Mapping[str, Any],
    grouped_aliases: Mapping[str, Sequence[str]],
    physical_aliases: Mapping[str, str],
    assignment_by_connection: MutableMapping[Tuple[str, str], str],
    next_index_by_alias: MutableMapping[str, int],
    remaps: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Map a single model placeholder onto explicit physical instances.

    When the model returns one placeholder for a canonical quantity > 1, every
    architecture connection is assigned to one stable instance. Multiple split
    conductors carrying the same source_connection_id stay on that instance.
    """
    output = deepcopy(dict(raw_net))
    source_ids = [_text(value) for value in _list(output.get("source_connection_ids")) if _text(value)]
    endpoints = []
    for endpoint in _list(output.get("endpoints")):
        if not isinstance(endpoint, Mapping):
            continue
        item = dict(endpoint)
        alias = _text(item.get("part_id") or item.get("partId"))
        exact_alias = physical_aliases.get(alias)
        if exact_alias:
            item["part_id"] = exact_alias
            if remaps is not None and exact_alias != alias:
                remaps.append({
                    "from_part_id": alias,
                    "to_part_id": exact_alias,
                    "source_connection_id": source_ids[0] if source_ids else "",
                    "pin": _text(item.get("pin") or item.get("pin_name") or item.get("pin_number")),
                    "reason": "registered_physical_alias",
                })
            endpoints.append(item)
            continue
        candidates = list(grouped_aliases.get(alias) or [])
        if len(candidates) > 1:
            evidence_index = _instance_index_from_net(output, item, len(candidates))
            if evidence_index:
                assigned = candidates[evidence_index - 1]
            else:
                # Do not key solely by a shared aggregate source connection: all
                # twelve motor phases may legitimately retain the same provenance.
                discriminator = ":".join(filter(None, [
                    _text(output.get("id")),
                    _text(output.get("label")),
                    _token(item.get("pin") or item.get("pin_name") or item.get("pin_number")),
                    source_ids[0] if source_ids else "",
                ]))
                key = (alias, discriminator or f"endpoint_{len(endpoints)}")
                assigned = assignment_by_connection.get(key)
                if not assigned:
                    index = next_index_by_alias.get(alias, 0)
                    assigned = candidates[min(index, len(candidates) - 1)]
                    assignment_by_connection[key] = assigned
                    next_index_by_alias[alias] = min(index + 1, len(candidates))
            item["part_id"] = assigned
            if remaps is not None:
                remaps.append({
                    "from_part_id": alias,
                    "to_part_id": assigned,
                    "source_connection_id": source_ids[0] if source_ids else "",
                    "pin": _text(item.get("pin") or item.get("pin_name") or item.get("pin_number")),
                    "reason": "channel_evidence" if evidence_index else "stable_group_assignment",
                })
        endpoints.append(item)
    output["endpoints"] = endpoints
    return output



def _verified_realization_terminal(raw: Mapping[str, Any]) -> bool:
    status = _token(raw.get("status") or raw.get("physical_terminal_status"))
    return status in {"document_supported", "deterministically_verified", "user_verified"} and bool(
        _text(raw.get("physical_pin_number") or raw.get("pad_number") or raw.get("pin_name") or raw.get("terminal"))
    )


def _realization_pin(raw: Mapping[str, Any]) -> Dict[str, Any]:
    number = _text(raw.get("physical_pin_number") or raw.get("pad_number") or raw.get("pin_name") or raw.get("terminal"))
    label = _text(raw.get("pin_name") or raw.get("terminal") or number)
    aliases = []
    for value in [*_list(raw.get("alternate_functions")), *_list(raw.get("logical_roles"))]:
        text = _text(value)
        if text and text not in aliases and text not in {number, label}:
            aliases.append(text)
    return {
        "number": number,
        "label": label or number,
        "name": label or number,
        "function": label or number,
        "aliases": aliases,
        "electrical_type": _text(raw.get("electrical_type")),
        "direction": _text(raw.get("direction")),
        "power_domain": _text(raw.get("power_domain")),
        "logic_domain": _text(raw.get("logic_domain")),
        "physical_terminal_id": _text(raw.get("id")),
        "physical_terminal_status": _text(raw.get("status")),
        "physical_terminal_authority": True,
        "evidence_id": _text(raw.get("evidence_id")),
        "evidence_ids": [_text(value) for value in _list(raw.get("evidence_ids")) if _text(value)],
    }


def _realization_symbol_type(part: Mapping[str, Any], role: Mapping[str, Any], circuit_component: Mapping[str, Any] | None = None) -> str:
    kind = _token((circuit_component or {}).get("kind") or part.get("part_type"))
    if kind in {"resistor", "current_sense_resistor"}:
        return "resistor"
    if kind in {"capacitor"}:
        return "capacitor"
    if kind in {"inductor", "ferrite_bead"}:
        return "inductor"
    if kind in {"diode", "flyback_diode", "tvs_diode"}:
        return "diode"
    implementation = _token(role.get("implementation_class") or part.get("implementation_level") or part.get("module_classification"))
    if implementation == "connector" or kind == "connector":
        return "connector"
    if implementation == "bare_ic":
        return "datasheet_ic"
    return "blank_ic"


def semantic_netlist_to_schematic_plan(
    architecture: Mapping[str, Any],
    electrical_design: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Project canonical Electrical Realization connectivity into renderer input.

    This function performs no electrical inference. It never reads architecture
    connections as nets. Architecture is used only for human labels/metadata and
    traceability of primary selected parts.
    """
    electrical_design = _dict(
        electrical_design
        or architecture.get("electrical_design")
        or _dict(architecture.get("system_model")).get("electrical_design")
    )
    architecture_components = {
        _text(item.get("id")): dict(item)
        for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    roles = {
        _text(item.get("component_id")): dict(item)
        for item in _list(electrical_design.get("implementation_roles"))
        if isinstance(item, Mapping) and _text(item.get("component_id"))
    }
    circuit_components = {
        _text(item.get("id")): dict(item)
        for item in _list(electrical_design.get("circuit_components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    physical_by_component: Dict[str, List[Dict[str, Any]]] = {}
    verified_physical_by_id: Dict[str, Dict[str, Any]] = {}
    for terminal in _list(electrical_design.get("physical_terminals")):
        if not isinstance(terminal, Mapping):
            continue
        component_id = _text(terminal.get("component_id"))
        terminal_id = _text(terminal.get("id"))
        if component_id and terminal_id and _verified_realization_terminal(terminal):
            normalized_terminal = dict(terminal)
            physical_by_component.setdefault(component_id, []).append(normalized_terminal)
            verified_physical_by_id[terminal_id] = normalized_terminal

    parts: List[Dict[str, Any]] = []
    selected_by_id: Dict[str, Dict[str, Any]] = {}
    for raw_part in _list(electrical_design.get("selected_parts")):
        if not isinstance(raw_part, Mapping):
            continue
        selected = dict(raw_part)
        selected_id = _text(selected.get("id"))
        component_id = _text(selected.get("component_id"))
        if not selected_id or not component_id:
            continue
        selected_by_id[selected_id] = selected
        circuit_component = circuit_components.get(component_id)
        role = roles.get(component_id, {})
        if not circuit_component and _token(role.get("implementation_class")) == "mechanical_only":
            continue
        source = architecture_components.get(component_id, {}) if not circuit_component else {}
        terminals = sorted(
            physical_by_component.get(component_id, []),
            key=lambda item: _text(item.get("physical_pin_number") or item.get("pad_number") or item.get("pin_name")),
        )
        pins = [_realization_pin(item) for item in terminals]
        label = _text(
            selected.get("exact_part")
            or selected.get("mpn")
            or (circuit_component or {}).get("role")
            or source.get("label")
            or source.get("name")
            or component_id
        )
        parts.append({
            "id": selected_id,
            "selected_part_id": selected_id,
            "source_component_id": component_id if not circuit_component else "",
            "source_component_ids": [component_id] if not circuit_component else [],
            "owner_component_id": _text((circuit_component or {}).get("owner_component_id")),
            "circuit_component_id": component_id if circuit_component else "",
            "circuit_block_id": _text((circuit_component or {}).get("circuit_block_id")),
            "source_kind": "electrical_realization_support" if circuit_component else "electrical_realization_primary",
            "support_kind": _text((circuit_component or {}).get("kind")),
            "label": label,
            "symbol_type": _realization_symbol_type(selected, role, circuit_component),
            "role": _text((circuit_component or {}).get("role") or source.get("role") or source.get("description")),
            "value": _text((circuit_component or {}).get("value") or source.get("voltage")),
            "pins": pins,
            "placement_group": _text(source.get("layer") or "support" if circuit_component else source.get("layer") or "functional"),
            "placement_constraints": deepcopy((circuit_component or {}).get("placement_constraint") or source.get("placement_constraints") or {}),
            "rationale": _text((circuit_component or {}).get("reason_required") or selected.get("selection_reason")),
            "verification_status": _text(selected.get("selection_status")),
            "manufacturer": _text(selected.get("manufacturer")),
            "mpn": _text(selected.get("mpn")),
            "package": _text(selected.get("package")),
            "schematic_symbol": {"id": _text(selected.get("symbol_id"))} if _text(selected.get("symbol_id")) else {},
            "footprint": _text(selected.get("footprint_id") or selected.get("footprint")),
            "evidence": deepcopy(_list(selected.get("evidence_ids"))),
            "evidence_status": _text(selected.get("selection_status")),
            "datasheet_url": _text(selected.get("datasheet_url")),
            "lifecycle_status": _text(selected.get("lifecycle_status")),
            "availability_status": _text(selected.get("availability_status")),
            "pin_catalog_complete": bool(pins),
            "pin_catalog_pin_count": len(pins),
            "assigned_physical_terminal_ids": [_text(item.get("id")) for item in terminals if _text(item.get("id"))],
            "physical_terminal_allocation_complete": bool(pins),
            "renderable": bool(pins) or not circuit_component,
        })

    parts_by_id = {part["id"]: part for part in parts}
    nets: List[Dict[str, Any]] = []
    unresolved_net_endpoints: List[Dict[str, Any]] = []
    for raw_net in _list(electrical_design.get("semantic_nets")):
        if not isinstance(raw_net, Mapping):
            continue
        semantic = dict(raw_net)
        net_id = _text(semantic.get("id"))
        endpoints: List[Dict[str, Any]] = []
        unresolved: List[Dict[str, Any]] = []
        for endpoint in _list(semantic.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            part_id = _text(endpoint.get("part_id"))
            physical_terminal_id = _text(endpoint.get("physical_terminal_id"))
            catalog_terminal = _dict(verified_physical_by_id.get(physical_terminal_id))
            catalog_identity = _text(
                catalog_terminal.get("physical_pin_number")
                or catalog_terminal.get("pad_number")
                or catalog_terminal.get("pin_name")
                or catalog_terminal.get("terminal")
            )
            endpoint_identity = _text(endpoint.get("physical_pin_number") or endpoint.get("pad_number") or endpoint.get("pin_name"))
            selected = _dict(selected_by_id.get(part_id))
            expected_component_id = _text(selected.get("component_id"))
            terminal_owner_ok = bool(
                catalog_terminal
                and (
                    _text(catalog_terminal.get("part_id")) == part_id
                    or (expected_component_id and _text(catalog_terminal.get("component_id")) == expected_component_id)
                )
            )
            valid = bool(
                part_id in parts_by_id
                and physical_terminal_id
                and catalog_identity
                and endpoint_identity == catalog_identity
                and terminal_owner_ok
            )
            projected = {
                "part_id": part_id,
                "pin": _text(catalog_terminal.get("pin_name") or catalog_terminal.get("terminal") or catalog_identity or endpoint.get("pin_name")),
                "pin_number": catalog_identity or endpoint_identity,
                "physical_terminal_id": physical_terminal_id,
                "circuit_terminal_id": _text(endpoint.get("circuit_terminal_id")),
            }
            if valid:
                endpoints.append(projected)
            else:
                unresolved.append({**projected, "component_id": _text(endpoint.get("component_id")), "reason": "physical_endpoint_unresolved"})
        if unresolved:
            unresolved_net_endpoints.append({"net_id": net_id, "endpoints": unresolved})
        nets.append({
            "id": net_id,
            "label": _text(semantic.get("name") or net_id),
            "name": _text(semantic.get("name") or net_id),
            "net_class": _text(semantic.get("net_class") or "SIGNAL").upper(),
            "voltage_domain": _text(semantic.get("voltage_domain")),
            "signal_type": _text(semantic.get("signal_type")),
            "endpoints": endpoints,
            "unresolved_endpoints": unresolved,
            "source_connection_ids": [_text(value) for value in _list(semantic.get("architecture_interface_ids")) if _text(value)],
            "architecture_intent_ids": [_text(value) for value in _list(semantic.get("architecture_intent_ids")) if _text(value)],
            "circuit_block_ids": [_text(value) for value in _list(semantic.get("circuit_block_ids")) if _text(value)],
            "calculation_ids": [_text(value) for value in _list(semantic.get("calculation_ids")) if _text(value)],
            "evidence_ids": [_text(value) for value in _list(semantic.get("evidence_ids")) if _text(value)],
            "protocol": _text(semantic.get("protocol")),
            "logical_roles": [_text(value) for value in _list(semantic.get("logical_roles")) if _text(value)],
            "dependency_phase": _text(semantic.get("dependency_phase")),
            "dependency_order": int(semantic.get("dependency_order") or 90),
            "realization_status": _text(semantic.get("realization_status") or "partial"),
            "confidence": 1.0 if _text(semantic.get("realization_status")) == "resolved" else 0.5,
            "verification_required": _text(semantic.get("realization_status")) != "resolved",
            "canonical_semantic_net": True,
            "rationale": "Canonical physical connectivity projected from Electrical Realization SemanticNet.",
        })
    nets.sort(key=lambda item: (int(item.get("dependency_order") or 90), _text(item.get("label")), _text(item.get("id"))))

    semantic_ready = electrical_design.get("semantic_netlist_ready") is True
    deterministic_review_required = bool(_list(electrical_design.get("deterministic_gates")))
    complete_reviewable = electrical_design.get("complete_reviewable") is True if deterministic_review_required else electrical_design.get("wiring_ready") is True
    diagnostics = {
        "electrical_realization": {
            "revision_id": _text(electrical_design.get("electrical_design_revision_id")),
            "parts_ready": electrical_design.get("parts_ready") is True,
            "schematic_parts_ready": electrical_design.get("schematic_parts_ready") is True,
            "terminal_resolution_status": _text(electrical_design.get("terminal_resolution_status")),
            "support_synthesis_status": _text(electrical_design.get("support_synthesis_status")),
            "semantic_netlist_status": _text(electrical_design.get("semantic_netlist_status")),
            "semantic_netlist_ready": semantic_ready,
            "wiring_ready": electrical_design.get("wiring_ready") is True,
            "erc_status": _text(electrical_design.get("erc_status")),
            "complete_reviewable": complete_reviewable,
            "deterministic_gates": deepcopy(_list(electrical_design.get("deterministic_gates"))),
            "electrical_analysis_summary": deepcopy(_dict(electrical_design.get("electrical_analysis_summary"))),
            "semantic_netlist_summary": deepcopy(_dict(electrical_design.get("semantic_netlist_summary"))),
        },
        "unresolved_semantic_net_endpoints": unresolved_net_endpoints,
        "semantic_netlist_findings": [
            deepcopy(dict(item))
            for item in _list(electrical_design.get("findings"))
            if isinstance(item, Mapping) and _text(item.get("code")).startswith("SEMANTIC_NETLIST.")
        ],
        "renderer_authority": "geometry_only",
        "connectivity_authority": "semantic_netlist",
        "architecture_fallback_disabled": True,
        "unconnected_parts": [part["id"] for part in parts if not any(part["id"] == _text(ep.get("part_id")) for net in nets for ep in _list(net.get("endpoints")))],
        "warnings": [],
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "generation_status": "complete" if semantic_ready and complete_reviewable else "partial",
        "title": _text(architecture.get("title")) or "Electrical schematic",
        "summary": "Projected from the canonical Electrical Realization semantic netlist. Architecture edges are traceability only and cannot create physical nets.",
        "parts": parts[:MAX_PARTS],
        "nets": nets[:MAX_NETS],
        "support_decisions": [],
        "unresolved_questions": [],
        "architecture_change_proposals": [],
        "diagnostics": diagnostics,
        "semantic_netlist_status": _text(electrical_design.get("semantic_netlist_status")),
        "semantic_netlist_ready": semantic_ready,
        "canonical_connectivity_authority": "semantic_netlist",
        "renderer_contract": {
            "geometry_only": True,
            "may_invent_pins": False,
            "may_invent_nets": False,
            "may_merge_nets_semantically": False,
            "may_repair_missing_topology": False,
        },
    }

def normalize_schematic_plan(raw: Any, architecture: Mapping[str, Any]) -> Dict[str, Any]:
    source = _dict(raw)
    electrical_design = _dict(architecture.get("electrical_design") or _dict(architecture.get("system_model")).get("electrical_design"))
    if electrical_design and (
        _text(electrical_design.get("electrical_design_revision_id"))
        or "semantic_nets" in electrical_design
        or _list(electrical_design.get("interface_intents"))
    ):
        # Electrical Realization is the connectivity authority. Model-authored
        # parts/nets may carry presentation notes, but cannot replace or repair
        # the canonical SelectedPart/CircuitBlock/SemanticNet projection.
        plan = semantic_netlist_to_schematic_plan(architecture, electrical_design)
        plan["support_decisions"] = [dict(item) for item in _list(source.get("support_decisions")) if isinstance(item, Mapping)]
        plan["unresolved_questions"] = [dict(item) for item in _list(source.get("unresolved_questions")) if isinstance(item, Mapping)]
        diagnostics = _dict(plan.get("diagnostics"))
        diagnostics["ignored_model_connectivity_count"] = len(_list(source.get("nets")))
        diagnostics["ignored_model_part_count"] = len(_list(source.get("parts")))
        diagnostics["model_connectivity_authority"] = False
        plan["diagnostics"] = diagnostics
        return plan

    architecture, recovered_components = recover_missing_connection_components(architecture)
    components, component_by_id = _architecture_components(architecture)
    diagnostics: Dict[str, List[Any]] = {
        "dropped_parts": [],
        "dropped_endpoints": [],
        "dropped_nets": [],
        "architecture_fallback_connections": [],
        "omitted_architecture_connections": [],
        "unconnected_parts": [],
        "incomplete_core_parts": [],
        "auto_completed_return_paths": [],
        "grouped_endpoint_remaps": [],
        "quantity_instances": [],
        "quantity_aliases": [],
        "warnings": [],
        "recovered_architecture_components": recovered_components,
        "recovered_model_pin_aliases": [],
    }
    diagnostics["electrical_realization"] = {
        "revision_id": _text(electrical_design.get("electrical_design_revision_id")),
        "parts_ready": electrical_design.get("parts_ready") is True,
        "schematic_parts_ready": electrical_design.get("schematic_parts_ready") is True,
        "terminal_resolution_status": _text(electrical_design.get("terminal_resolution_status") or "terminals_unresolved"),
        "wiring_ready": electrical_design.get("wiring_ready") is True,
        "terminal_resolution_summary": deepcopy(_dict(electrical_design.get("terminal_resolution_summary"))),
    }

    requested_parts_by_source: Dict[str, List[Dict[str, Any]]] = {}
    support_parts: List[Dict[str, Any]] = []
    for index, raw_part in enumerate(_list(source.get("parts"))[:MAX_PARTS]):
        if not isinstance(raw_part, Mapping):
            continue
        source_ids = [_text(item) for item in _list(raw_part.get("source_component_ids")) if _text(item)]
        if not source_ids and _text(raw_part.get("source_component_id")):
            source_ids = [_text(raw_part.get("source_component_id"))]
        if source_ids:
            valid = [item for item in source_ids if item in component_by_id]
            if len(valid) != 1:
                diagnostics["dropped_parts"].append({"id": _text(raw_part.get("id")), "reason": "canonical_part_requires_one_valid_source_component"})
                continue
            requested_parts_by_source.setdefault(valid[0], []).append(dict(raw_part))
        else:
            support = _support_part(raw_part, index)
            if support:
                support_parts.append(support)
            else:
                diagnostics["dropped_parts"].append({"id": _text(raw_part.get("id")), "reason": "unsupported_or_unjustified_support_part"})

    # Every system-model electrical component remains represented in the projection. Aggregate
    # quantity is lineage; each drawable electrical item gets a stable physical
    # identity and a per-instance terminal set.
    parts: List[Dict[str, Any]] = []
    physical_aliases: Dict[str, str] = {}
    grouped_aliases: Dict[str, List[str]] = {}
    for component in components:
        component_id = _text(component.get("id"))
        requested = requested_parts_by_source.get(component_id, [])
        quantity = _component_quantity(component)
        if quantity <= 1:
            raw_part = requested[0] if requested else {}
            requested_id = _safe_id(raw_part.get("id")) or component_id
            parts.append(_canonical_part(component, raw_part, requested_id))
            physical_aliases[component_id] = requested_id
            if _safe_id(raw_part.get("id")):
                physical_aliases[_safe_id(raw_part.get("id"))] = requested_id
            continue

        expected_ids = [_quantity_instance_id(component_id, index) for index in range(1, quantity + 1)]
        grouped_aliases[component_id] = expected_ids
        assigned: Dict[int, Dict[str, Any]] = {}
        unresolved_requested: List[Dict[str, Any]] = []
        for raw_part in requested:
            instance_index = _instance_index_from_part(raw_part, component_id, quantity)
            if instance_index and instance_index not in assigned:
                assigned[instance_index] = raw_part
                raw_id = _safe_id(raw_part.get("id"))
                if raw_id:
                    physical_aliases[raw_id] = expected_ids[instance_index - 1]
                    diagnostics["quantity_aliases"].append({
                        "alias": raw_id,
                        "physical_id": expected_ids[instance_index - 1],
                        "source_component_id": component_id,
                    })
            else:
                unresolved_requested.append(raw_part)

        # A lone aggregate model placeholder is a template, not physical motor 1.
        aggregate_template = requested[0] if len(requested) == 1 and not assigned else {}
        if unresolved_requested and not aggregate_template:
            open_indexes = [index for index in range(1, quantity + 1) if index not in assigned]
            if len(open_indexes) == len(unresolved_requested):
                for instance_index, raw_part in zip(open_indexes, unresolved_requested):
                    assigned[instance_index] = raw_part
                    raw_id = _safe_id(raw_part.get("id"))
                    if raw_id:
                        physical_aliases[raw_id] = expected_ids[instance_index - 1]
                        diagnostics["quantity_aliases"].append({
                            "alias": raw_id,
                            "physical_id": expected_ids[instance_index - 1],
                            "source_component_id": component_id,
                            "reason": "bounded_stable_order_fallback",
                        })
                diagnostics["warnings"].append(
                    f"Assigned {component_id} model aliases to physical instances by stable order because no explicit instance markers were present."
                )

        for instance_index, physical_id in enumerate(expected_ids, start=1):
            instance_raw = deepcopy(assigned.get(instance_index) or aggregate_template)
            if not instance_raw.get("label") or aggregate_template:
                instance_raw["label"] = f"{component.get('label') or component_id} {instance_index}"
            parts.append(_canonical_part(
                component,
                instance_raw,
                physical_id,
                source_instance_index=instance_index,
                source_instance_count=quantity,
            ))
            physical_aliases[physical_id] = physical_id
        if aggregate_template:
            aggregate_alias = _safe_id(aggregate_template.get("id")) or component_id
            grouped_aliases[aggregate_alias] = expected_ids
        diagnostics["quantity_instances"].append({
            "source_component_id": component_id,
            "quantity": quantity,
            "physical_ids": expected_ids,
        })
        diagnostics["warnings"].append(f"Expanded grouped component {component_id} into {quantity} physical schematic instances.")
    parts.extend(support_parts)
    deduped: List[Dict[str, Any]] = []
    seen_part_ids = set()
    for part in parts:
        part_id = _safe_id(part.get("id"))
        if not part_id or part_id in seen_part_ids:
            diagnostics["dropped_parts"].append({"id": part_id, "reason": "duplicate_part_id"})
            continue
        seen_part_ids.add(part_id)
        part["id"] = part_id
        deduped.append(part)
    parts = deduped[:MAX_PARTS]
    parts_by_id = {part["id"]: part for part in parts}

    # Normalize model endpoint aliases once, before pin evidence and net parsing,
    # so every later stage sees only physical part identities.
    grouped_assignment_by_connection: Dict[Tuple[str, str], str] = {}
    grouped_next_index: Dict[str, int] = {}
    distributed_source_nets: List[Dict[str, Any]] = []
    for raw_net in _list(source.get("nets"))[:MAX_NETS]:
        if not isinstance(raw_net, Mapping):
            continue
        distributed_source_nets.append(_distribute_grouped_net_endpoints(
            raw_net,
            grouped_aliases,
            physical_aliases,
            grouped_assignment_by_connection,
            grouped_next_index,
            diagnostics["grouped_endpoint_remaps"],
        ))

    # The semantic netlist is authoritative evidence that a named terminal is
    # required. Union model-declared part pins and exact net endpoint pins into
    # the projected system-model part without replacing electrical projection pins. Pure ordinal
    # labels are never recovered this way: they are usually evidence of the
    # historical bundle/index corruption and must remain a scored diagnostic.
    model_pin_evidence: Dict[str, List[Tuple[str, str]]] = {}
    for raw_part in _list(source.get("parts")):
        if not isinstance(raw_part, Mapping):
            continue
        raw_id = _safe_id(raw_part.get("id"))
        source_ids = [_text(value) for value in _list(raw_part.get("source_component_ids")) if _text(value)]
        target_ids = [raw_id] if raw_id in parts_by_id else []
        if not target_ids and raw_id in physical_aliases:
            target_ids = [physical_aliases[raw_id]]
        if not target_ids and len(source_ids) == 1:
            candidates = [part["id"] for part in parts if source_ids[0] in _list(part.get("source_component_ids"))]
            instance_index = _instance_index_from_part(raw_part, source_ids[0], len(candidates)) if len(candidates) > 1 else None
            target_ids = [candidates[instance_index - 1]] if instance_index else candidates
        for target_id in target_ids:
            for raw_pin in _list(raw_part.get("pins")):
                label = _text(raw_pin.get("label") or raw_pin.get("name") or raw_pin.get("function") or raw_pin.get("number")) if isinstance(raw_pin, Mapping) else _text(raw_pin)
                for expanded in _expand_explicit_pin_bundle(label):
                    model_pin_evidence.setdefault(target_id, []).append((expanded, "model_part_pin"))
    for raw_net in distributed_source_nets:
        if not isinstance(raw_net, Mapping):
            continue
        for endpoint in _list(raw_net.get("endpoints")):
            if not isinstance(endpoint, Mapping):
                continue
            target_id = _safe_id(endpoint.get("part_id") or endpoint.get("partId"))
            label = _text(endpoint.get("pin") or endpoint.get("pin_name") or endpoint.get("pin_number"))
            if target_id in parts_by_id and label:
                model_pin_evidence.setdefault(target_id, []).append((label, "model_net_endpoint"))
    diagnostics["recovered_model_pins"] = []
    diagnostics["rejected_model_pin_evidence"] = []
    for part_id, evidence in model_pin_evidence.items():
        part = parts_by_id[part_id]
        for label, evidence_source in evidence:
            if _resolve_pin(part, label):
                continue
            if _attach_unique_semantic_pin_alias(part, label, source=evidence_source):
                diagnostics["recovered_model_pin_aliases"].append({
                    "part_id": part_id,
                    "alias": label,
                    "source": evidence_source,
                })
                continue
            if re.fullmatch(r"\d+", label):
                diagnostics["rejected_model_pin_evidence"].append({"part_id": part_id, "pin": label, "reason": "numeric_ordinal_is_not_a_canonical_pin_label", "source": evidence_source})
                continue
            diagnostics["rejected_model_pin_evidence"].append({
                "part_id": part_id,
                "pin": label,
                "reason": "model_or_net_endpoint_is_not_physical_terminal_authority",
                "source": evidence_source,
            })
    source_to_part_ids: Dict[str, List[str]] = {}
    for part in parts:
        for source_id in _list(part.get("source_component_ids")):
            if _text(source_id):
                source_to_part_ids.setdefault(_text(source_id), []).append(part["id"])

    architecture_connections_by_id = {
        _text(connection.get("id")): connection
        for connection in _list(architecture.get("connections"))
        if isinstance(connection, Mapping) and _text(connection.get("id"))
    }
    wireless_connection_ids = {
        connection_id
        for connection_id, connection in architecture_connections_by_id.items()
        if _connection_is_wireless_relationship(connection)
        or connection.get("conductive") is False
        or connection.get("wirelessLink")
        or connection.get("nonConductiveRelationship")
    }

    nets: List[Dict[str, Any]] = []
    covered_connection_ids = set()
    for index, raw_net in enumerate(distributed_source_nets):
        raw_source_ids = {
            _text(value)
            for value in _list(raw_net.get("source_connection_ids"))
            if _text(value)
        }
        # The model occasionally merges a physical onboard RF connector path
        # and a remote over-air relationship into one proposed net. Reject the
        # entire proposed net whenever any covered architecture edge is
        # wireless. The exact-conductor fallback below will then rebuild only
        # the remaining physical connection(s), while the air link stays a
        # non-galvanic architecture relationship.
        wireless_sources = sorted(raw_source_ids & wireless_connection_ids)
        if wireless_sources:
            diagnostics["dropped_nets"].append({
                "id": _text(raw_net.get("id")) or f"net_{index + 1}",
                "reason": "wireless_relationship_must_not_share_a_galvanic_net",
                "source_connection_ids": sorted(raw_source_ids),
                "wireless_connection_ids": wireless_sources,
            })
            continue
        net = _normalize_net(raw_net, index, parts_by_id, component_by_id, diagnostics)
        if not net:
            continue
        nets.append(net)
        covered_connection_ids.update(net.get("source_connection_ids") or [])

    ai_endpoint_keys = {
        f"{endpoint['part_id']}:{endpoint['pin_number']}"
        for net in nets
        for endpoint in net.get("endpoints", [])
    }

    # Preserve an exact source relationship only when the AI omitted both
    # endpoint pins entirely. If either endpoint already participates in the AI
    # plan, adding a direct fallback could bypass a level shifter, series part,
    # protection device, or other agent-selected topology. In that case we flag
    # the omission for review instead of silently creating a parallel path.
    for index, connection in enumerate(_list(architecture.get("connections"))):
        if not isinstance(connection, Mapping):
            continue
        connection_id = _text(connection.get("id")) or f"connection_{index + 1}"
        if connection_id in covered_connection_ids:
            continue
        if _text(connection.get("kind") or connection.get("wire_kind")).lower() in {"mechanical", "structural"}:
            continue
        if _connection_is_wireless_relationship(connection):
            diagnostics["omitted_architecture_connections"].append({
                "id": connection_id,
                "reason": "wireless_relationship_is_not_a_galvanic_net",
                "from": _text(connection.get("from")),
                "to": _text(connection.get("to")),
            })
            continue
        source_component_id = _text(connection.get("from"))
        target_component_id = _text(connection.get("to"))
        source_part_ids = source_to_part_ids.get(source_component_id, [])
        target_part_ids = source_to_part_ids.get(target_component_id, [])
        if len(source_part_ids) != 1 or len(target_part_ids) != 1:
            # Quantity/group expansion needs an explicit instance-level terminal
            # assignment. Architecture pin bundles are not authority for choosing
            # those endpoints, so the legacy grouped fallback is intentionally
            # disabled until Electrical Realization models each physical instance.
            if source_part_ids or target_part_ids:
                diagnostics["omitted_architecture_connections"].append({
                    "id": connection_id,
                    "reason": "grouped_component_instance_requires_realization_assignment",
                    "from": source_component_id,
                    "to": target_component_id,
                })
            continue
        source_part_id, target_part_id = source_part_ids[0], target_part_ids[0]
        from_part = parts_by_id.get(source_part_id) or {}
        to_part = parts_by_id.get(target_part_id) or {}
        from_component = component_by_id.get(_text(_list(from_part.get("source_component_ids"))[0] if _list(from_part.get("source_component_ids")) else "")) or {}
        to_component = component_by_id.get(_text(_list(to_part.get("source_component_ids"))[0] if _list(to_part.get("source_component_ids")) else "")) or {}
        realized_pins = _realized_interface_pins(electrical_design, connection_id)
        if not realized_pins:
            diagnostics["omitted_architecture_connections"].append({
                "id": connection_id,
                "reason": "physical_endpoint_unresolved_in_electrical_realization",
                "from": source_component_id,
                "to": target_component_id,
            })
            continue
        from_pin = _resolve_pin(from_component, realized_pins[0])
        to_pin = _resolve_pin(to_component, realized_pins[1])
        if not from_pin or not to_pin:
            diagnostics["omitted_architecture_connections"].append({
                "id": connection_id,
                "reason": "realization_assignment_not_present_in_verified_renderer_catalog",
                "from": source_component_id,
                "to": target_component_id,
            })
            continue
        endpoint_keys = {
            _endpoint_key(source_part_id, from_pin),
            _endpoint_key(target_part_id, to_pin),
        }
        if endpoint_keys & ai_endpoint_keys:
            diagnostics["omitted_architecture_connections"].append({
                "id": connection_id,
                "reason": "realized_endpoint_already_replanned_by_ai",
                "from": source_component_id,
                "to": target_component_id,
            })
            continue
        fallback_connection = {
            **dict(connection),
            "from": source_part_id,
            "to": target_part_id,
            "from_pin": realized_pins[0],
            "to_pin": realized_pins[1],
        }
        fallback_nets = _connection_fallback_nets(fallback_connection, len(nets), parts_by_id, component_by_id, diagnostics)
        nets.extend(fallback_nets)

    # Nets that share a physical pin are the same electrical net. Merge them
    # instead of dropping later branches; this is essential for real source and
    # return rails where one battery/regulator pin fans out to many loads.
    parent = list(range(len(nets)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    owners: Dict[str, int] = {}
    for net_index, net in enumerate(nets):
        for endpoint in net.get("endpoints", []):
            key = f"{endpoint['part_id']}:{endpoint['pin_number']}"
            if key in owners:
                union(net_index, owners[key])
            else:
                owners[key] = net_index

    groups: Dict[int, List[Dict[str, Any]]] = {}
    for net_index, net in enumerate(nets):
        groups.setdefault(find(net_index), []).append(net)

    class_priority = {
        "GND": 100,
        "BATTERY": 90,
        "MOTOR_OUTPUT": 80,
        "REGULATED_POWER": 70,
        "POWER": 60,
        "I2C": 50,
        "SPI": 50,
        "UART": 50,
        "CAN": 50,
        "CONTROL": 40,
        "DIGITAL": 30,
        "ANALOG": 30,
        "SIGNAL": 10,
    }
    merged_nets: List[Dict[str, Any]] = []
    for group_index, group in enumerate(groups.values()):
        if len(group) == 1:
            merged_nets.append(group[0])
            continue
        endpoints: List[Dict[str, Any]] = []
        endpoint_keys = set()
        source_ids: List[str] = []
        connection_segments: List[Dict[str, Any]] = []
        connection_segment_keys = set()
        for member in group:
            for endpoint in member.get("endpoints", []):
                key = f"{endpoint['part_id']}:{endpoint['pin_number']}"
                if key not in endpoint_keys:
                    endpoint_keys.add(key)
                    endpoints.append(endpoint)
            for source_id in member.get("source_connection_ids", []):
                if source_id not in source_ids:
                    source_ids.append(source_id)
            for segment in _list(member.get("connection_segments")):
                if not isinstance(segment, Mapping):
                    continue
                key = (
                    _text(segment.get("source_connection_id")),
                    _text(segment.get("from_part_id")),
                    _text(segment.get("from_pin_number") or segment.get("from_pin")),
                    _text(segment.get("to_part_id")),
                    _text(segment.get("to_pin_number") or segment.get("to_pin")),
                )
                if key not in connection_segment_keys:
                    connection_segment_keys.add(key)
                    connection_segments.append(dict(segment))
        selected = max(group, key=lambda item: class_priority.get(_text(item.get("net_class")).upper(), 0))
        merged_nets.append({
            **selected,
            "id": _safe_id(selected.get("id")) or f"merged_net_{group_index + 1}",
            "endpoints": endpoints,
            "source_connection_ids": source_ids,
            "connection_segments": connection_segments,
            "rationale": _compact_text("; ".join(_text(item.get("rationale")) for item in group if _text(item.get("rationale"))), 240),
            "confidence": min(_confidence(item.get("confidence")) for item in group),
            "verification_required": any(bool(item.get("verification_required")) for item in group),
        })
    nets = merged_nets[:MAX_NETS]

    _complete_explicit_return_paths(parts, nets, diagnostics)

    connected_parts = {endpoint["part_id"] for net in nets for endpoint in net.get("endpoints", [])}
    diagnostics["unconnected_parts"] = [part["id"] for part in parts if part["id"] not in connected_parts]
    if diagnostics["unconnected_parts"]:
        diagnostics["warnings"].append("Some electrical parts remain unconnected and require review.")

    connected_pins_by_part: Dict[str, set[str]] = {}
    for net in nets:
        for endpoint in net.get("endpoints", []):
            connected_pins_by_part.setdefault(endpoint["part_id"], set()).add(endpoint["pin_number"])
    for part in parts:
        if part.get("source_kind") != "architecture_component":
            continue
        text = " ".join(_text(part.get(key)) for key in ("label", "role", "value", "symbol_type")).lower()
        source_capabilities = {_token(value) for value in _list(part.get("source_capabilities")) if _text(value)}
        self_powered_context = bool(source_capabilities & {"self_powered", "external_interface"})
        connected_pin_count = len(connected_pins_by_part.get(part["id"], set()))
        required_count = 0
        reason = ""
        if re.search(r"\b(battery|power source|energy source)\b", text) and not self_powered_context:
            required_count = 2
            reason = "power_source_requires_source_and_return"
        elif part.get("symbol_type") in {"switch", "pushbutton"} or re.search(r"\b(microswitch|limit switch|dry contact|pushbutton|emergency.?stop|switch)\b", text):
            required_count = 2
            reason = "switch_requires_complete_contact_path"
        if required_count and connected_pin_count < required_count:
            diagnostics["incomplete_core_parts"].append({
                "id": part["id"],
                "reason": reason,
                "connected_pin_count": connected_pin_count,
                "minimum_required_pin_count": required_count,
            })
    if diagnostics["incomplete_core_parts"]:
        diagnostics["warnings"].append("A battery or switch is missing a complete physical circuit path.")
    if diagnostics["omitted_architecture_connections"]:
        diagnostics["warnings"].append("Some source relationships were intentionally not auto-wired because the AI replanned one or both endpoint pins.")

    support_decisions = []
    for raw_decision in _list(source.get("support_decisions")):
        if not isinstance(raw_decision, Mapping):
            continue
        support_decisions.append({
            "kind": _text(raw_decision.get("kind")),
            "target_ids": [_text(item) for item in _list(raw_decision.get("target_ids")) if _text(item) in parts_by_id],
            "decision": _compact_text(raw_decision.get("decision"), 200),
            "rationale": _compact_text(raw_decision.get("rationale"), 260),
            "confidence": _confidence(raw_decision.get("confidence")),
            "verification_required": bool(raw_decision.get("verification_required")),
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "title": _compact_text(source.get("title") or architecture.get("title") or "Generated schematic", 140),
        "summary": _compact_text(source.get("summary") or "AI-generated semantic schematic plan grounded in the current architecture.", 300),
        "parts": parts,
        "nets": nets,
        "support_decisions": support_decisions,
        "unresolved_questions": [_compact_text(item, 240) for item in _list(source.get("unresolved_questions")) if _text(item)][:20],
        "architecture_change_proposals": _normalize_architecture_change_proposals(source.get("architecture_change_proposals"), architecture),
        "generation_status": (
            "partial"
            if electrical_design and electrical_design.get("wiring_ready") is not True
            else _text(source.get("generation_status") or "complete").lower()
        ),
        "electrical_realization_wiring_ready": electrical_design.get("wiring_ready") is True if electrical_design else False,
        "diagnostics": diagnostics,
        "generation_mode": "ai_semantic_netlist",
    }



def architecture_blockers_for_schematic(architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    try:
        result = run_electronic_engine(architecture)
    except Exception:
        return []

    raw_components = {
        _text(item.get("id")): dict(item)
        for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    raw_connections = {
        _text(item.get("id")): dict(item)
        for item in _list(architecture.get("connections"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    _, authoritative_components = _architecture_components(architecture)
    raw_connections_by_safe_id = {}
    for connection_id, connection in raw_connections.items():
        safe_id = _safe_id(connection_id)
        if safe_id:
            raw_connections_by_safe_id[safe_id] = connection
            raw_connections_by_safe_id[re.sub(r"_+", "_", safe_id)] = connection

    def explicit_connection_pins_resolve(connection: Mapping[str, Any]) -> bool:
        source = authoritative_components.get(_text(connection.get("from")))
        target = authoritative_components.get(_text(connection.get("to")))
        if not source or not target:
            return False
        from_pin = connection.get("from_pin") or connection.get("from_interface")
        to_pin = connection.get("to_pin") or connection.get("to_interface")
        return bool(from_pin and to_pin and _pin_bundle_resolves(source, from_pin) and _pin_bundle_resolves(target, to_pin))

    def composite_usb_connection_for(component_id: str) -> Mapping[str, Any] | None:
        for connection in raw_connections.values():
            if component_id not in {_text(connection.get("from")), _text(connection.get("to"))}:
                continue
            evidence = " ".join([
                _text(connection.get("label")), _text(connection.get("interface")),
                _text(connection.get("description")), _text(connection.get("protocol")),
                _text(connection.get("from_pin")), _text(connection.get("to_pin")),
            ])
            if not re.search(r"\busb\b", evidence, flags=re.IGNORECASE):
                continue
            # A generic host/device USB endpoint is an explicit composite cable
            # declaration. The deterministic compiler expands it into VBUS,
            # GND, D+, and D- before editor hydration.
            if re.search(r"\b(?:usb[- ]?a|usb host|usb 2\.0|usb port)\b", evidence, flags=re.IGNORECASE) and not re.search(
                r"\b(?:vbus|d\+|d-|usb gnd)\b", " ".join([
                    _text(connection.get("label")), _text(connection.get("from_pin")), _text(connection.get("to_pin"))
                ]), flags=re.IGNORECASE,
            ):
                return connection
        return None

    # The typed electronic engine can occasionally collapse a two-pin power
    # interface such as VIN+/VIN- into the positive conductor when the raw
    # architecture has no typed interface IDs.  Independently prove explicit
    # return continuity from the architecture-authored terminal labels so a
    # real GND/VIN-/VBAT- chain is not reported as missing.
    source_ids = {
        component_id
        for component_id, component in raw_components.items()
        if (
            "energy_storage" in _component_capabilities(component)
            or (
                "provides_power" in _component_capabilities(component)
                and "consumes_power" not in _component_capabilities(component)
            )
        )
    }
    raw_return_graph: Dict[str, set[str]] = {}
    for connection in raw_connections.values():
        source_id = _text(connection.get("from"))
        target_id = _text(connection.get("to"))
        if not source_id or not target_id:
            continue
        return_evidence = " ".join([
            _text(connection.get("label")),
            _text(connection.get("interface")),
            _text(connection.get("wire")),
            _text(connection.get("from_pin")),
            _text(connection.get("to_pin")),
        ])
        explicit_return = (
            _pin_semantic_role(connection.get("from_pin")) == "return"
            or _pin_semantic_role(connection.get("to_pin")) == "return"
            or bool(re.search(r"\b(?:gnd|ground|return|common return|0v)\b", return_evidence, flags=re.IGNORECASE))
        )
        if not explicit_return:
            continue
        raw_return_graph.setdefault(source_id, set()).add(target_id)
        raw_return_graph.setdefault(target_id, set()).add(source_id)

    explicit_return_reachable = set(source_ids)
    pending_return_nodes = list(source_ids)
    while pending_return_nodes:
        node_id = pending_return_nodes.pop()
        for neighbor in raw_return_graph.get(node_id, set()):
            if neighbor in explicit_return_reachable:
                continue
            explicit_return_reachable.add(neighbor)
            pending_return_nodes.append(neighbor)

    blockers: List[Dict[str, Any]] = []
    for issue in _list(result.get("issues")):
        if not isinstance(issue, Mapping):
            continue
        severity = _text(issue.get("severity")).lower()
        blocking = issue.get("blocking") is True or severity in {"structural_blocker", "structural_blockers", "blocker"}
        if not blocking:
            continue
        rule_id = _text(issue.get("rule_id") or issue.get("code") or issue.get("id"))
        subject_id = _text(issue.get("subject_id"))

        # The electronic graph may require internal interface IDs even when the
        # architecture already supplies exact endpoint pin labels. The schematic
        # converter grounds against those pins directly, so this representational
        # mismatch must not block an otherwise exact netlist.
        if rule_id == "GRAPH.INVALID_INTERFACE_ENDPOINT":
            connection = raw_connections.get(subject_id) or raw_connections_by_safe_id.get(_safe_id(subject_id))
            if connection and explicit_connection_pins_resolve(connection):
                continue

        # Encoder power is a separate low-voltage subdomain inside a 24 V
        # gearmotor assembly. The electronic engine may compare the support
        # rail against the motor winding voltage even when the connection lands
        # explicitly on ENC_V/ENC_VCC. Preserve this as a datasheet verification
        # item rather than a structural voltage conflict.
        if rule_id == "POWER.VOLTAGE_INCOMPATIBLE":
            connection = raw_connections.get(subject_id) or raw_connections_by_safe_id.get(_safe_id(subject_id)) or raw_connections_by_safe_id.get(re.sub(r"_+", "_", _safe_id(subject_id)))
            if connection:
                endpoint_text = " ".join([
                    _text(connection.get("label")), _text(connection.get("interface")),
                    _text(connection.get("from_pin")), _text(connection.get("to_pin")),
                    _text(connection.get("description")),
                ])
                if connection.get("compiler_preflight") and re.search(r"\b(?:enc(?:oder)?[_ -]?(?:v|vcc|power|supply)|5v[_ -]?encoder)\b", endpoint_text, flags=re.IGNORECASE):
                    continue

        # Bundled driver control declarations such as PWM1/PWM2 or CTRL1/CTRL2
        # are real simplex command paths even when the electronic interface
        # normalizer has not assigned a protocol-specific PWM interface ID.
        if rule_id in {"PWM.MISSING_CONTROL", "DRIVER.MISSING_CONTROL"}:
            has_explicit_control = any(
                subject_id in {_text(connection.get("from")), _text(connection.get("to"))}
                and _text(connection.get("kind") or connection.get("wire_kind")).lower() in {"control", "signal", "data"}
                and re.search(r"\b(?:pwm|ctrl|control|command|in[12]?|s1)\b", " ".join([
                    _text(connection.get("label")), _text(connection.get("interface")),
                    _text(connection.get("from_pin")), _text(connection.get("to_pin")),
                ]), flags=re.IGNORECASE)
                for connection in raw_connections.values()
            )
            if has_explicit_control:
                continue

        # A source-reachable chain of explicit GND/VIN-/VBAT- terminals is a
        # complete return path even when the typed-interface normalizer assigns
        # one intermediate VIN pair to the positive side of the interface.
        if rule_id == "POWER.MISSING_RETURN" and subject_id in explicit_return_reachable:
            continue

        # A declared composite USB host/device cable is electrically complete
        # at the architecture level even when the validator has not yet split
        # its connector conductors. The schematic compiler performs that exact
        # VBUS/GND/D+/D- expansion, so these are representational false positives.
        if rule_id in {
            "USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_GND", "USB.MISSING_VBUS",
            "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN",
        } and composite_usb_connection_for(subject_id):
            component = raw_components.get(subject_id) or {}
            if rule_id.startswith("USB.") or re.search(r"\b(?:usb|via usb|usb powered)\b", " ".join([
                _text(component.get("voltage")), _text(component.get("description")),
                _text(component.get("role")), _text(component.get("interfaces")), _text(component.get("pins")),
            ]), flags=re.IGNORECASE):
                continue

        # Standalone internal-battery beacons and other external context devices
        # do not need an aircraft wire solely to avoid an isolation warning.
        if rule_id in {"GRAPH.ISOLATED_LIVE_COMPONENT", "QUALITY.ISOLATED_LIVE_COMPONENTS"}:
            component = raw_components.get(subject_id) or {}
            capabilities = _component_capabilities(component)
            if capabilities & {"self_powered", "external_interface", "mechanical_structure"}:
                continue

        blockers.append({
            "rule_id": rule_id,
            "subject_id": subject_id,
            "message": _compact_text(issue.get("message"), 300),
            "required_fields": [_text(value) for value in _list(issue.get("required_fields")) if _text(value)][:12],
            "repairability": _text(issue.get("repairability")),
        })
    return blockers[:24]


def _normalize_architecture_change_proposals(raw: Any, architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    component_ids = {
        _text(item.get("id")) for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    output: List[Dict[str, Any]] = []
    for index, item in enumerate(_list(raw)[:8]):
        if not isinstance(item, Mapping):
            continue
        affected = [_text(value) for value in _list(item.get("affected_component_ids")) if _text(value) in component_ids]
        changes = []
        for change in _list(item.get("suggested_changes"))[:12]:
            if isinstance(change, Mapping):
                target_id = _text(change.get("target_id") or change.get("component_id"))
                if target_id and target_id not in component_ids:
                    continue
                changes.append({
                    "target_id": target_id,
                    "action": _compact_text(change.get("action") or change.get("change"), 180),
                    "reason": _compact_text(change.get("reason") or change.get("rationale"), 220),
                })
            elif _text(change):
                changes.append({"target_id": "", "action": _compact_text(change, 180), "reason": ""})
        title = _compact_text(item.get("title"), 120)
        summary = _compact_text(item.get("summary"), 300)
        rationale = _compact_text(item.get("rationale"), 320)
        if not (title or summary or rationale or changes):
            continue
        output.append({
            "id": _safe_id(item.get("id")) or f"architecture_change_{index + 1}",
            "title": title or f"Architecture change {index + 1}",
            "summary": summary or rationale,
            "rationale": rationale,
            "affected_component_ids": affected,
            "suggested_changes": changes,
            "blocker_codes": [_text(value) for value in _list(item.get("blocker_codes")) if _text(value)][:12],
            "user_decision_required": item.get("user_decision_required") is not False,
        })
    return output


def _derive_architecture_change_proposals(
    architecture: Mapping[str, Any],
    critical_issues: Sequence[Mapping[str, Any]],
    architecture_blockers: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    proposals: List[Dict[str, Any]] = []
    grouped_ids = {
        _text(component.get("id"))
        for component in _list(architecture.get("components"))
        if isinstance(component, Mapping)
        and int(component.get("quantity") or 1) > 1
        and _text(component.get("id"))
    }
    architecture_critical_issues = [
        issue for issue in critical_issues
        if isinstance(issue, Mapping)
        and _text(issue.get("scope")).lower() != "electrical_realization"
        and not _text(issue.get("code")).startswith(("SEMANTIC_NETLIST.", "PHYSICAL_TERMINAL.", "SUPPORT."))
    ]
    critical_part_ids = {
        _text(issue.get("part_id") or issue.get("id"))
        for issue in architecture_critical_issues
        if _text(issue.get("part_id") or issue.get("id"))
    }
    for component_id in sorted(grouped_ids & critical_part_ids):
        proposals.append({
            "id": f"split_{_safe_id(component_id)}_instances",
            "title": f"Split {component_id} into physical instances",
            "summary": "Represent each physical unit as a distinct architecture component with its own terminal set.",
            "rationale": "A grouped quantity cannot safely map separate driver channels or contact paths onto one shared pin pair.",
            "affected_component_ids": [component_id],
            "suggested_changes": [{
                "target_id": component_id,
                "action": "Replace the grouped component with stable left/right or numbered instances and remap each connection.",
                "reason": "Prevents independent outputs from being electrically shorted in the schematic.",
            }],
            "blocker_codes": ["GROUPED_COMPONENT_PIN_AMBIGUITY"],
            "user_decision_required": True,
        })
    for blocker in architecture_blockers[:6]:
        subject_id = _text(blocker.get("subject_id"))
        rule_id = _text(blocker.get("rule_id"))
        proposals.append({
            "id": f"resolve_{_safe_id(rule_id or subject_id)}",
            "title": f"Resolve {rule_id or 'architecture blocker'} before final schematic",
            "summary": _compact_text(blocker.get("message"), 300),
            "rationale": "The schematic can show a partial grounded circuit, but this architecture ambiguity must be resolved before claiming a complete design.",
            "affected_component_ids": [subject_id] if subject_id else [],
            "suggested_changes": [{
                "target_id": subject_id,
                "action": "Redesign or clarify the component interfaces and local connections identified by the validator.",
                "reason": "Expose a coherent load, protocol, or power path that the schematic agent can map to exact pins.",
            }],
            "blocker_codes": [rule_id] if rule_id else [],
            "user_decision_required": True,
        })
    if not proposals and architecture_critical_issues:
        affected = sorted(critical_part_ids)
        proposals.append({
            "id": "clarify_incomplete_schematic_interfaces",
            "title": "Clarify incomplete electrical interfaces",
            "summary": "Add or correct the missing source, return, signal, or load pins on the affected architecture components.",
            "rationale": "The agent produced the grounded portion of the design but cannot safely invent missing canonical terminals.",
            "affected_component_ids": affected[:12],
            "suggested_changes": [{
                "target_id": value,
                "action": "Expose distinct grounded pins and map the intended system-model interface projection to them.",
                "reason": "Allows a complete editable netlist without fabricated endpoints.",
            } for value in affected[:8]],
            "blocker_codes": sorted({_text(item.get("code")) for item in architecture_critical_issues if _text(item.get("code"))}),
            "user_decision_required": True,
        })
    return proposals[:8]


def compact_architecture_for_schematic(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    architecture, _ = recover_missing_connection_components(architecture)
    components, _ = _architecture_components(architecture)
    compact_components = []
    for component in components:
        compact_components.append({
            "id": _text(component.get("id")),
            "label": _text(component.get("label") or component.get("name")),
            "type": _text(component.get("type")),
            "layer": _text(component.get("layer")),
            "role": _compact_text(component.get("role") or component.get("description"), 180),
            "voltage": _text(component.get("voltage")),
            "interfaces": _list(component.get("interfaces"))[:16],
            "pins": _component_pins(component)[:40],
            "constraints": _list(component.get("constraints"))[:8],
            "uncertainty": _list(component.get("uncertainty"))[:8],
            "verification_status": _text(component.get("verification_status")),
        })
    compact_connections = []
    for connection in _list(architecture.get("connections"))[:180]:
        if not isinstance(connection, Mapping):
            continue
        compact_connections.append({
            "id": _text(connection.get("id")),
            "from": _text(connection.get("from")),
            "to": _text(connection.get("to")),
            "from_pin": _text(connection.get("from_pin")),
            "to_pin": _text(connection.get("to_pin")),
            "label": _text(connection.get("label") or connection.get("short_label")),
            "interface": _text(connection.get("interface")),
            "kind": _text(connection.get("kind") or connection.get("wire_kind")),
            "wire": _text(connection.get("wire")),
            "description": _compact_text(connection.get("description"), 180),
            "compatibility_status": _text(connection.get("compatibility_status")),
            "reason": _compact_text(connection.get("reason"), 180),
            "assumptions": _list(connection.get("assumptions"))[:6],
        })
    materials = []
    for material in _list(architecture.get("materials"))[:100]:
        if not isinstance(material, Mapping):
            continue
        materials.append({
            "id": _text(material.get("id")),
            "name": _text(material.get("name")),
            "exact_part": _text(material.get("exact_part")),
            "notes": _compact_text(material.get("notes"), 180),
        })
    return {
        "title": _text(architecture.get("title")),
        "summary": _compact_text(architecture.get("summary"), 300),
        "components": compact_components,
        "connections": compact_connections,
        "materials": materials,
        "assumptions": _list(architecture.get("assumptions"))[:20],
        "validation_requirements": _list(architecture.get("validation_requirements"))[:30],
        "safety_notes": _list(architecture.get("safety_notes"))[:20],
        "architecture_blockers": architecture_blockers_for_schematic(architecture),
    }


SYSTEM_PROMPT = """
You are Maverick's senior electrical-design agent. Return exactly one JSON object and no prose.
Your task is to convert the supplied electrical projection of the canonical system model into a coherent editable schematic semantic netlist.

You own the electrical reasoning. Do not merely copy boxes into a diagram.
- Include every carried physical electrical component needed from ARCHITECTURE.components. Do not include mechanical nodes, software nodes, setup laptops, external development tools, or service-only interfaces unless an explicit carried electrical connection requires them.
- When a canonical component has quantity greater than one, create one uniquely identified schematic part per physical instance while retaining the same source_component_ids entry. Never map two independent driver channels into one shared abstract pin pair.
- Use system-model component IDs and only the verified physical terminals present on ARCHITECTURE.components. Architecture connection endpoint text is logical intent, not pin authority: PA9/GPIO18/TX2/SDA/etc. is usable only when it resolves to a supplied verified terminal catalog. Never create or extend a physical pin from connection text or model output.
- Connect batteries, fuses, switches, regulators, controllers, sensors, drivers, loads, and returns through their actual circuit paths. Every powered controller or computer with an explicit GND/return pin must join the existing common return net in the initial plan. Do not replace missing wires with floating VCC/GND symbols, and do not leave a carried electrical part floating. If a part cannot be grounded, repair its interface representation or explicitly omit it from the drawable plan and propose the smallest architecture correction.
- A dry-contact switch using an internal GPIO pull-up connects the contact to GPIO and COM to the controller ground; it does not receive a fictional positive supply.
- H-bridge motor outputs are reversible two-conductor load outputs, not fixed positive/ground rails.
- Create shared nets intentionally. Every endpoint on one net is electrically common.
- Do not synthesize support components in this stage. Record unresolved support-network needs as decisions/questions for the later support-circuit synthesis stage; never create their physical pins here.
- Do not fabricate precise values, part numbers, package pins, connector pads, or support-part terminals.
- Preserve architecture uncertainties and expose unresolved questions rather than guessing.
- Inspect ARCHITECTURE.architecture_blockers. Correct representational false positives in the schematic plan when the system-model electrical topology already proves the path. When a real architecture redesign is required, still return the best grounded partial schematic plus explicit architecture_change_proposals. Never return only that generation is impossible.

Output contract:
{
  "schema_version":"1.0",
  "generation_status":"complete|partial|needs_architecture_changes",
  "title":"...",
  "summary":"...",
  "parts":[
    {
      "id":"canonical component id or unique support id",
      "source_component_ids":["canonical component id"],
      "source_kind":"architecture_component",
      "label":"...",
      "ref":"optional reference",
      "symbol_type":"blank_ic|connector|resistor|capacitor|inductor|diode|led|pushbutton|switch|potentiometer",
      "value":"optional",
      "placement_group":"power|control|sensor|actuator|support",
      "rationale":"why this part is represented",
      "assumption":false
    }
  ],
  "nets":[
    {
      "id":"unique net id",
      "label":"human readable net name",
      "net_class":"GND|BATTERY|POWER|REGULATED_POWER|DIGITAL|UART|I2C|SPI|CAN|ANALOG|MOTOR_OUTPUT|CONTROL",
      "endpoints":[{"part_id":"exact plan part id","pin":"exact pin label or number"}],
      "source_connection_ids":["architecture connection ids covered by this net"],
      "rationale":"why these endpoints share a net",
      "confidence":0.0,
      "verification_required":false
    }
  ],
  "support_decisions":[{"kind":"...","target_ids":["..."],"decision":"...","rationale":"...","confidence":0.0,"verification_required":false}],
  "unresolved_questions":["..."],
  "architecture_change_proposals":[{
    "id":"stable id",
    "title":"user-facing redesign choice",
    "summary":"what must change",
    "rationale":"why the current architecture cannot be fully schematized",
    "affected_component_ids":["real canonical ids"],
    "suggested_changes":[{"target_id":"real id","action":"specific architecture change","reason":"..."}],
    "blocker_codes":["..."],
    "user_decision_required":true
  }]
}

A net must have at least two Electrical Realization-authorized endpoints. Do not emit AI-authored support parts or support-part pins in this stage. If a complete design is impossible, return every safe valid part and net you can prove, set generation_status appropriately, explain the blocker in unresolved_questions, and propose the smallest architecture changes needed to complete it. Do not output coordinates, SVG, traces, wire routes, full application state, or code.
""".strip()


def build_schematic_generation_prompt(architecture: Mapping[str, Any], user_request: str = "") -> str:
    compact = compact_architecture_for_schematic(architecture)
    title = _text(architecture.get("title")) or "current hardware system"
    component_labels = [
        _text(item.get("label") or item.get("name") or item.get("id"))
        for item in _list(compact.get("components"))
        if isinstance(item, Mapping) and _text(item.get("label") or item.get("name") or item.get("id"))
    ]
    blockers = compact.get("architecture_blockers") or []
    request_text = _text(user_request) or (
        f"Create a complete editable electrical schematic for {title}. "
        f"Ground the real power, return, control, communication, sensor, driver, and load paths across {', '.join(component_labels[:12])}. "
        "Determine justified support circuitry and preserve every unresolved engineering assumption."
    )
    personalization = {
        "project_title": title,
        "must_map_components": component_labels[:30],
        "current_blockers": blockers,
        "success_behavior": "Return a complete plan when possible; otherwise return a useful partial plan plus concrete architecture redesign proposals.",
    }
    return "\n\n".join([
        f"USER_REQUEST:\n{request_text}",
        f"PROJECT_SPECIFIC_GOAL:\n{json.dumps(personalization, ensure_ascii=False, separators=(',', ':'))}",
        f"ARCHITECTURE:\n{json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}",
        "Return the most complete grounded semantic schematic-plan JSON object now. Never answer only that the design cannot be generated.",
    ])


def _critical_plan_issues(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    diagnostics = _dict(plan.get("diagnostics"))
    parts_by_id = {
        _text(part.get("id")): part
        for part in _list(plan.get("parts"))
        if isinstance(part, Mapping) and _text(part.get("id"))
    }
    issues: List[Dict[str, Any]] = []
    if not _list(plan.get("nets")):
        issues.append({"code": "NO_VALID_NETS", "message": "No valid electrical nets were produced."})
    for part_id in _list(diagnostics.get("unconnected_parts")):
        part = parts_by_id.get(_text(part_id)) or {}
        capabilities = {_token(value) for value in _list(part.get("source_capabilities")) if _text(value)}
        if part.get("source_kind") == "architecture_component" and not capabilities & {"self_powered", "external_interface", "mechanical_structure"}:
            issues.append({
                "code": "CANONICAL_PART_UNCONNECTED",
                "part_id": _text(part_id),
                "message": f"System-model electrical part {_text(part_id)} is not connected to any net.",
            })
    for item in _list(diagnostics.get("incomplete_core_parts")):
        if not isinstance(item, Mapping):
            continue
        issues.append({
            "code": "CORE_PATH_INCOMPLETE",
            **dict(item),
            "message": f"Core part {_text(item.get('id'))} does not have a complete physical circuit path.",
        })
    return issues[:30]


def _semantic_plan_issues(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Validate projection integrity without performing electrical design.

    This deliberately does not infer power rails, returns, driver/load paths,
    support networks, or architecture-edge coverage. Those are Electrical
    Realization/SemanticNetlist concerns. The schematic layer checks only that
    canonical nets reference canonical parts and resolved physical endpoints
    consistently.
    """
    parts = {
        _text(item.get("id")): item
        for item in _list(plan.get("parts"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    issues: List[Dict[str, Any]] = []
    terminal_owner: Dict[str, str] = {}
    for net in _list(plan.get("nets")):
        if not isinstance(net, Mapping):
            continue
        net_id = _text(net.get("id"))
        if not net_id:
            issues.append({"code": "SEMANTIC_NETLIST.NET_ID_MISSING", "message": "A projected semantic net has no stable ID."})
            continue
        if net.get("canonical_semantic_net") is not True:
            issues.append({
                "code": "SEMANTIC_NETLIST.NONCANONICAL_NET",
                "subject_id": net_id,
                "message": f"Projected net {net_id} is not marked as canonical SemanticNet connectivity.",
                "scope": "electrical_realization",
            })
        unresolved = [item for item in _list(net.get("unresolved_endpoints")) if isinstance(item, Mapping)]
        for endpoint in unresolved:
            issues.append({
                "code": "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT",
                "subject_id": _text(endpoint.get("physical_terminal_id") or endpoint.get("circuit_terminal_id") or net_id),
                "part_id": _text(endpoint.get("part_id")),
                "message": f"Semantic net {net_id} contains an unresolved physical endpoint.",
                "scope": "electrical_realization",
            })
        endpoints = [item for item in _list(net.get("endpoints")) if isinstance(item, Mapping)]
        if _text(net.get("realization_status")) == "resolved" and len(endpoints) < 2:
            issues.append({
                "code": "SEMANTIC_NETLIST.INCOMPLETE_NET",
                "subject_id": net_id,
                "message": f"Resolved semantic net {net_id} has fewer than two drawable physical endpoints.",
                "scope": "electrical_realization",
            })
        for endpoint in endpoints:
            part_id = _text(endpoint.get("part_id"))
            terminal_id = _text(endpoint.get("physical_terminal_id"))
            physical_identity = _text(endpoint.get("pin_number") or endpoint.get("pin"))
            if not part_id or part_id not in parts:
                issues.append({
                    "code": "SEMANTIC_NETLIST.ENDPOINT_PART_MISSING",
                    "subject_id": net_id,
                    "part_id": part_id,
                    "message": f"Semantic net {net_id} references a part that is absent from the projected part inventory.",
                    "scope": "electrical_realization",
                })
            if not terminal_id or not physical_identity:
                issues.append({
                    "code": "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT",
                    "subject_id": terminal_id or net_id,
                    "part_id": part_id,
                    "message": f"Semantic net {net_id} has an endpoint without an evidence-backed physical terminal identity.",
                    "scope": "electrical_realization",
                })
                continue
            prior_net = terminal_owner.get(terminal_id)
            if prior_net and prior_net != net_id:
                issues.append({
                    "code": "SEMANTIC_NETLIST.PHYSICAL_TERMINAL_SPLIT_ACROSS_NETS",
                    "subject_id": terminal_id,
                    "part_id": part_id,
                    "message": f"Physical terminal {terminal_id} appears on both {prior_net} and {net_id}.",
                    "scope": "electrical_realization",
                })
            else:
                terminal_owner[terminal_id] = net_id
    diagnostics = _dict(plan.get("diagnostics"))
    for record in _list(diagnostics.get("unresolved_semantic_net_endpoints")):
        if not isinstance(record, Mapping):
            continue
        net_id = _text(record.get("net_id"))
        if not any(_text(item.get("subject_id")) == net_id and _text(item.get("code")) == "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT" for item in issues):
            if _list(record.get("endpoints")):
                issues.append({
                    "code": "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT",
                    "subject_id": net_id,
                    "message": f"Semantic net {net_id} still has unresolved endpoints and is noncanonical.",
                    "scope": "electrical_realization",
                })
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for issue in issues:
        key = (_text(issue.get("code")), _text(issue.get("subject_id")), _text(issue.get("part_id")), _text(issue.get("message")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(issue)
    return deduped[:80]

def _prune_floating_parts(plan: Mapping[str, Any], critical_issues: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Never render canonical components as misleading floating symbols.

    The safe connected portion remains editable, while omitted components are kept
    in diagnostics and architecture-change proposals for explicit follow-up.
    """
    output = deepcopy(dict(plan))
    connected = {
        _text(endpoint.get("part_id"))
        for net in _list(output.get("nets")) if isinstance(net, Mapping)
        for endpoint in _list(net.get("endpoints")) if isinstance(endpoint, Mapping)
        if _text(endpoint.get("part_id"))
    }
    issue_parts = {_text(item.get("part_id") or item.get("id")) for item in critical_issues if _text(item.get("part_id") or item.get("id"))}
    omitted = []
    kept = []
    for part in _list(output.get("parts")):
        if not isinstance(part, Mapping):
            continue
        part_id = _text(part.get("id"))
        if part.get("source_kind") == "architecture_component" and part_id not in connected and part_id in issue_parts:
            omitted.append({"id": part_id, "source_component_ids": _list(part.get("source_component_ids")), "reason": "unconnected_after_agent_review"})
            continue
        kept.append(part)
    output["parts"] = kept
    diagnostics = _dict(output.get("diagnostics"))
    diagnostics["omitted_unconnected_parts"] = omitted
    output["diagnostics"] = diagnostics
    if omitted:
        questions = [_text(item) for item in _list(output.get("unresolved_questions")) if _text(item)]
        questions.append("Some system-model electrical parts were omitted from the drawing because the current architecture could not ground any of their terminals. They remain listed as blockers rather than floating symbols.")
        output["unresolved_questions"] = questions[:20]
    return output


def _proposal_is_advisory(proposal: Mapping[str, Any]) -> bool:
    codes = {_text(value).upper() for value in _list(proposal.get("blocker_codes")) if _text(value)}
    text = " ".join(_text(proposal.get(key)) for key in ("id", "title", "summary", "rationale")).lower()
    return (
        bool(codes) and all(code.startswith(("OPTIONAL_", "ADVISORY_", "RECOMMENDATION_")) for code in codes)
    ) or bool(re.search(r"\b(optional|consider optional|nice to have|future enhancement)\b", text))


_PLAN_PROVABLE_PROPOSAL_CODES = {
    "CANONICAL_PART_UNCONNECTED",
    "CORE_PATH_INCOMPLETE",
    "DRIVER_LOAD_PATH_MISSING",
    "POWER_INPUT_UNCONNECTED",
    "RETURN_INPUT_UNCONNECTED",
}


def _proposal_is_resolved_by_plan(
    plan: Mapping[str, Any],
    proposal: Mapping[str, Any],
    semantic_issues: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    """Discard only stale structural proposals disproven by the normalized netlist."""
    codes = {_text(value).upper() for value in _list(proposal.get("blocker_codes")) if _text(value)}
    if not codes:
        return False
    provable = all(
        code in _PLAN_PROVABLE_PROPOSAL_CODES or code.startswith("MISSING_CANONICAL_")
        for code in codes
    )
    if not provable:
        return False
    issues = list(semantic_issues) if semantic_issues is not None else _semantic_plan_issues(plan)
    active_codes = {_text(item.get("code")).upper() for item in issues if isinstance(item, Mapping)}
    if codes & active_codes:
        return False
    parts = {
        _text(item.get("id"))
        for item in _list(plan.get("parts"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    connected = {
        _text(endpoint.get("part_id"))
        for net in _list(plan.get("nets")) if isinstance(net, Mapping)
        for endpoint in _list(net.get("endpoints")) if isinstance(endpoint, Mapping)
        if _text(endpoint.get("part_id"))
    }
    affected = {_text(value) for value in _list(proposal.get("affected_component_ids")) if _text(value)}
    return bool(affected) and affected.issubset(parts) and affected.issubset(connected)


def _remove_resolved_component_absence_questions(plan: MutableMapping[str, Any]) -> None:
    parts = {
        _text(item.get("id"))
        for item in _list(plan.get("parts"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    }
    connected = {
        _text(endpoint.get("part_id"))
        for net in _list(plan.get("nets")) if isinstance(net, Mapping)
        for endpoint in _list(net.get("endpoints")) if isinstance(endpoint, Mapping)
        if _text(endpoint.get("part_id"))
    }
    removed: List[str] = []
    kept: List[str] = []
    absence_pattern = re.compile(
        r"(?:canonical component list omits|not a canonical component|absent from the canonical|does not define .* in components|missing canonical component)",
        flags=re.IGNORECASE,
    )
    for question in [_text(value) for value in _list(plan.get("unresolved_questions")) if _text(value)]:
        resolved_id = next((
            part_id for part_id in parts & connected
            if part_id.lower() in question.lower() and absence_pattern.search(question)
        ), "")
        if resolved_id:
            removed.append(question)
        else:
            kept.append(question)
    plan["unresolved_questions"] = kept[:20]
    if removed:
        diagnostics = _dict(plan.get("diagnostics"))
        diagnostics["resolved_unresolved_questions"] = removed
        plan["diagnostics"] = diagnostics


def _blocking_architecture_change_proposals(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    semantic_issues = _semantic_plan_issues(plan)
    return [
        dict(item) for item in _list(plan.get("architecture_change_proposals"))
        if isinstance(item, Mapping)
        and not _proposal_is_advisory(item)
        and not _proposal_is_resolved_by_plan(plan, item, semantic_issues)
    ]


def _electrical_realization_gate(architecture: Mapping[str, Any]) -> tuple[bool, dict[str, Any], list[dict[str, Any]]]:
    """Return the pre-schematic realization gate without touching architecture validity.

    Exact primary parts, physical terminals, and required CircuitBlock support
    networks are all Electrical Realization concerns. Architecture structural
    validity remains independent from this downstream readiness gate.
    """
    electrical_design = _dict(architecture.get("electrical_design") or _dict(architecture.get("system_model")).get("electrical_design"))
    if not electrical_design:
        return False, {}, [{
            "code": "ELECTRICAL_REALIZATION.REVISION_REQUIRED",
            "scope": "electrical_realization",
            "message": "Create the canonical Electrical Realization revision before physical schematic wiring.",
        }]
    if deterministic_release_ready(electrical_design):
        return True, electrical_design, []
    summary = _dict(electrical_design.get("terminal_resolution_summary"))
    blockers: list[dict[str, Any]] = []
    for finding in _list(electrical_design.get("findings")):
        if not isinstance(finding, Mapping):
            continue
        code = _text(finding.get("code"))
        if not (code.startswith("PHYSICAL_TERMINAL.") or code.startswith("SUPPORT.") or code.startswith("SEMANTIC_NETLIST.") or code.startswith("ERC.")):
            continue
        blockers.append({
            "code": _text(finding.get("code")),
            "scope": "electrical_realization",
            "subject_id": _text(finding.get("subject_id")),
            "message": _compact_text(finding.get("message"), 300),
            "severity": _text(finding.get("severity") or "verification"),
        })
    for gate in _list(electrical_design.get("deterministic_gates")):
        if not isinstance(gate, Mapping) or _text(gate.get("status")) == "pass":
            continue
        blockers.append({
            "code": f"ELECTRICAL_REALIZATION.{_text(gate.get('gate_id')).upper()}",
            "scope": "electrical_realization",
            "subject_id": _text(gate.get("gate_id")),
            "message": _compact_text(gate.get("description"), 300) or "A non-overridable deterministic electrical gate has not passed.",
            "severity": "blocker" if _text(gate.get("status")) == "fail" else "verification",
            "deterministic": True,
            "overridable": False,
        })
    if not blockers:
        unresolved = [
            *_list(summary.get("unresolved_endpoint_ids")),
            *_list(summary.get("design_decision_endpoint_ids")),
        ]
        blockers.append({
            "code": "ELECTRICAL_REALIZATION.PHYSICAL_TERMINALS_UNRESOLVED",
            "scope": "electrical_realization",
            "message": (
                f"Physical terminal allocation is incomplete for {len(set(_text(value) for value in unresolved if _text(value)))} endpoint(s)."
                if unresolved else
                "Electrical Realization is not complete-reviewable; exact parts/evidence, physical terminals, support circuits, canonical SemanticNet connectivity, and every deterministic ERC gate must pass before schematic commit."
            ),
        })
    return False, electrical_design, blockers[:24]


def _sync_electrical_design_into_architecture(
    architecture: MutableMapping[str, Any],
    electrical_design: Mapping[str, Any],
) -> None:
    """Keep the realization revision attached to every in-request projection.

    Compact frontend payloads may omit the full system model. The schematic
    pipeline therefore treats ``architecture["electrical_design"]`` as the
    request-local realization authority and mirrors it into any model copies
    that are present.
    """
    design = deepcopy(dict(electrical_design or {}))
    architecture["electrical_design"] = design
    for key in ("system_model", "canonical_model"):
        model = _dict(architecture.get(key))
        if not model:
            continue
        model["electrical_design"] = deepcopy(design)
        architecture[key] = model


def _bootstrap_electrical_realization_revision(
    architecture: MutableMapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Create the deterministic realization ledger before recovery scheduling.

    Network-backed recovery is scoped by ``part_resolution_summary`` and the
    SelectedPart ledger.  Scheduling before those records exist used to make an
    empty revision look like a completed 0/0 PART_SELECTION stage, after which
    ``resolve_evidence`` ran without ``component_ids`` and silently expanded to
    every required part.  Bootstrap is deterministic and intentionally disables
    downstream/provider work so the scheduler starts from a concrete N-part
    authority boundary without spending evidence budget.
    """
    existing = _dict(
        architecture.get("electrical_design")
        or _dict(architecture.get("system_model")).get("electrical_design")
    )
    if existing:
        return existing, False

    from electrical_design.realization import build_electrical_design_revision

    design = build_electrical_design_revision(
        architecture,
        existing_revision=None,
        advance_downstream=False,
    )
    if not _text(design.get("electrical_design_revision_id")):
        raise RuntimeError(
            "Electrical Realization bootstrap did not produce an ElectricalDesignRevision."
        )
    _sync_electrical_design_into_architecture(architecture, design)
    return design, True


def _electrical_realization_provider():
    """Return the production evidence provider.

    Kept behind a tiny factory so behavioral tests can inject deterministic
    provider fixtures while exercising the real streaming convergence loop and
    every production realization stage.
    """
    from electrical_design.evidence_adapter import ExistingEvidenceProvider

    return ExistingEvidenceProvider()


def _component_terminal_signature(design: Mapping[str, Any], component_id: str) -> str:
    cid = _text(component_id)
    rows = [
        deepcopy(dict(item)) for item in _list(_dict(design).get("physical_terminals"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) == cid
    ]
    selected = next((
        item for item in _list(_dict(design).get("selected_parts"))
        if isinstance(item, Mapping) and _text(item.get("component_id")) == cid
    ), {})
    payload = {
        "component_id": cid,
        "physical_terminals": sorted(rows, key=lambda item: (
            _text(item.get("physical_pin_number") or item.get("pad_number") or item.get("pin_name")),
            _text(item.get("id")),
        )),
        "verified_physical_terminals": deepcopy(_list(_dict(selected).get("verified_physical_terminals"))),
        "terminal_status": _text(_dict(selected).get("physical_terminal_status")),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()[:24]


def _advance_electrical_realization(
    architecture: MutableMapping[str, Any],
    *,
    action: str = "resolve_primary_parts",
    work_item: Mapping[str, Any] | None = None,
    context: ElectricalRealizationRecoveryContext | None = None,
    provider: Any | None = None,
    cancellation_check: Any | None = None,
    deadline_monotonic: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Advance one bounded, targeted Electrical Realization recovery step.

    This function deliberately performs *one* orchestration step.  The bounded
    convergence loop in ``schematic_generate_stream`` decides whether another
    step is required.  Targeted terminal/support/netlist/ERC work happens before
    the final revision refresh so cache/evidence improvements are preserved in a
    correctly hashed ``ElectricalDesignRevision``.
    """
    existing = _dict(
        architecture.get("electrical_design")
        or _dict(architecture.get("system_model")).get("electrical_design")
    )
    provider_search_enabled = str(
        os.getenv("SCHEMATIC_AUTO_PART_PROVIDER_SEARCH", "true")
    ).strip().lower() in {"1", "true", "yes", "on"}
    scoped_work = _dict(work_item)
    target_component_ids = [
        _text(value) for value in _list(scoped_work.get("component_ids")) if _text(value)
    ]
    target_interface_ids = [
        _text(value) for value in _list(scoped_work.get("interface_ids")) if _text(value)
    ]
    diagnostics: dict[str, Any] = {
        "started_with_revision": _text(existing.get("electrical_design_revision_id")),
        "action": action,
        "target_component_ids": target_component_ids,
        "target_interface_ids": target_interface_ids,
        "input_signature": _text(scoped_work.get("input_signature")),
        "target_input_signatures": deepcopy(_dict(scoped_work.get("target_input_signatures"))),
        "proof_task_by_component": deepcopy(_dict(scoped_work.get("proof_task_by_component"))),
        "replacement_required_component_ids": deepcopy(_list(scoped_work.get("replacement_required_component_ids"))),
        "operation_performed": False,
        "provider_search_enabled": provider_search_enabled,
        "affected_circuit_blocks": list((context.affected_circuit_blocks if context else []) or []),
        "provider_failures": [],
        "internal_errors": [],
        "budget_usage": {},
        "completed_stages": [],
    }

    from electrical_design.part_resolution import resolve_electrical_parts
    from electrical_design.realization import (
        build_electrical_design_revision,
        collect_realization_components,
        refresh_electrical_design_revision,
    )
    from electrical_design.readiness import build_readiness_report
    from electrical_design.terminal_resolution import resolve_revision_terminals
    from electrical_design.support_synthesis import (
        regenerate_affected_circuit_blocks,
        synthesize_circuit_blocks,
    )
    from electrical_design.semantic_netlist import synthesize_semantic_netlist
    from electrical_design.analysis import analyze_electrical_design
    from electrical_design.compatibility import review_and_repair_compatibility

    resolver_provider = provider if provider is not None else _electrical_realization_provider()
    components = collect_realization_components(architecture)
    design = deepcopy(existing)
    context_deadline = context.deadline_for_action(action) if context is not None else None
    if deadline_monotonic is not None and context_deadline is not None:
        action_deadline = min(float(deadline_monotonic), float(context_deadline))
    elif deadline_monotonic is not None:
        action_deadline = float(deadline_monotonic)
    else:
        action_deadline = context_deadline

    def ensure_running(stage: str) -> None:
        # Check the deadline before the cooperative cancellation bit. The outer
        # orchestrator sets the cancellation event when a hard action deadline is
        # reached; treating that event as an ordinary RuntimeError used to turn a
        # bounded timeout into a false INTERNAL_REALIZATION_ERROR.
        if action_deadline is not None and time.monotonic() >= float(action_deadline):
            raise TimeoutError(f"Electrical Realization action deadline exceeded during {stage}.")
        if callable(cancellation_check) and cancellation_check():
            raise RuntimeError(f"Electrical Realization cancelled during {stage}.")

    # Network-backed part work must always be scheduler-scoped.  An empty list
    # is not equivalent to "all components": doing so previously converted a
    # one-component action budget into a 16-component resolver pass.  Keep this
    # guard before provider-step setup so malformed orchestration consumes no web
    # calls, tokens, or provider budget.
    if action in {"resolve_primary_parts", "resolve_evidence"} and not target_component_ids:
        diagnostics["internal_errors"] = [{
            "operation": action,
            "error_type": "RealizationWorkScopeError",
            "message": "Network-backed Electrical Realization action requires at least one target component_id.",
        }]
        diagnostics["scope_error"] = "missing_target_component_ids"
        diagnostics["operation_performed"] = False
        if design:
            _sync_electrical_design_into_architecture(architecture, design)
        return design, diagnostics

    # Persist proof-DAG exhaustion as part state before doing any more provider
    # work.  The recovery scheduler may discover that a component has exhausted
    # the same causal proof node while other components remain actionable; if the
    # wait lives only in scheduler-local memory it can disappear at the next
    # checkpoint and surface again as a blocker at the global timeout.
    if action == "mark_external_evidence_wait":
        diagnostics["operation_performed"] = True
        wait_ids = set(target_component_ids)
        wait_task_map = _dict(scoped_work.get("proof_task_by_component"))
        changed = False
        updated_parts = []
        for raw_part in _list(design.get("selected_parts")):
            part = deepcopy(dict(raw_part)) if isinstance(raw_part, Mapping) else raw_part
            component_id = _text(part.get("component_id")) if isinstance(part, Mapping) else ""
            if isinstance(part, Mapping) and component_id in wait_ids:
                previous_wait = _text(part.get("resolution_wait_state"))
                part["resolution_wait_state"] = "waiting_for_external_evidence"
                part["proof_terminal_escalation"] = "waiting_for_external_evidence"
                part["proof_terminal_task"] = _text(wait_task_map.get(component_id))
                # Make the terminal orchestration state explicit before revision
                # reconciliation. The durable proof state remains in proof_state /
                # last_durable_proof_state; this field prevents a stale
                # compatible_replacement strategy from resurrecting the lane.
                part["part_resolution_state"] = "WAITING_FOR_EXTERNAL_EVIDENCE"
                part["current_strategy"] = "external_evidence_or_user_supplied_contract"
                diag = _dict(part.get("resolution_diagnostics"))
                diag["next_strategy"] = "external_evidence_or_user_supplied_contract"
                diag["current_strategy"] = "external_evidence_or_user_supplied_contract"
                diag["terminal_wait_reason"] = (
                    f"Bounded proof task {_text(wait_task_map.get(component_id)) or 'evidence resolution'} "
                    "did not establish a new authoritative proof fact."
                )
                part["resolution_diagnostics"] = diag
                changed = changed or previous_wait != "waiting_for_external_evidence"
            updated_parts.append(part)
        design["selected_parts"] = updated_parts
        diagnostics["resolver"] = "mark_external_evidence_wait"
        diagnostics["wait_component_ids"] = sorted(wait_ids)
        diagnostics["local_repair"] = changed
        design = refresh_electrical_design_revision(
            design, source=architecture, existing_revision=existing or None
        )
        _sync_electrical_design_into_architecture(architecture, design)
        return design, diagnostics

    provider_step = getattr(resolver_provider, "begin_realization_step", None)

    try:
        ensure_running("action start")
        if callable(provider_step):
            # Provider-step setup is itself an external/provider operation. If
            # it fails, preserve the current candidate and let bounded provider
            # retry policy decide whether another attempt is allowed.
            diagnostics["operation_performed"] = True
            try:
                provider_step(action=action, context=context, architecture=architecture)
            except Exception as error:
                diagnostics["provider_failures"] = [{
                    "operation": "begin_realization_step",
                    "component_id": "",
                    "provider_attempt": 1,
                    "retry_exhausted": True,
                    "error_type": type(error).__name__,
                    "error": str(error)[:500],
                }]
                diagnostics["provider_step_failed"] = True
                _sync_electrical_design_into_architecture(architecture, design)
                return design, diagnostics
        if not design:
            diagnostics["operation_performed"] = True
            design = build_electrical_design_revision(architecture, existing_revision=None)
            diagnostics["created_revision"] = True

        if action in {"resolve_primary_parts", "resolve_evidence"}:
            diagnostics["operation_performed"] = True
            design = resolve_electrical_parts(
                architecture,
                existing_revision=design or None,
                provider=resolver_provider,
                force=action == "resolve_evidence",
                allow_provider_search=provider_search_enabled,
                eligible_component_ids=target_component_ids,
                proof_task_by_component=_dict(scoped_work.get("proof_task_by_component")),
            )
            attempt = _dict(design.get("part_resolution_attempt"))
            diagnostics["resolver"] = "resolve_electrical_parts"
            diagnostics["provider_failures"] = deepcopy(_list(attempt.get("provider_failures")))
            diagnostics["budget_usage"] = deepcopy(_dict(attempt.get("budget_usage")))
            diagnostics["unresolved_parts"] = deepcopy(_list(attempt.get("unresolved_parts")))
            # Compact provider/strategy diagnostics make 0/N failures actionable
            # without logging documents, prompts, credentials, or giant payloads.
            for line in _list(attempt.get("compact_diagnostics")):
                if _text(line):
                    print(_text(line))

        elif action == "review_implementation_compatibility":
            diagnostics["operation_performed"] = True
            before_repairs = len(_list(design.get("compatibility_repair_history")))
            compatibility_components = (
                [item for item in components if _text(item.get("id")) in set(target_component_ids)]
                if target_component_ids else components
            )
            design = review_and_repair_compatibility(
                design,
                components=compatibility_components,
                provider=resolver_provider,
                allow_repair=True,
                constrained_repair_budget=max(1, min(4, int(os.getenv("SCHEMATIC_COMPATIBILITY_MAX_REPAIRS_PER_PASS", "1")))),
            )
            after_repairs = len(_list(design.get("compatibility_repair_history")))
            diagnostics["resolver"] = "review_and_repair_compatibility"
            diagnostics["compatibility_status"] = _text(design.get("compatibility_review_status"))
            diagnostics["compatibility_issue_count"] = int(_dict(design.get("compatibility_review_summary")).get("unresolved_issue_count") or 0)
            diagnostics["compatibility_repairs"] = deepcopy(_list(_dict(design.get("compatibility_review_summary")).get("repairs_this_attempt")))
            diagnostics["local_repair"] = after_repairs > before_repairs
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["revision_refreshed"] = True
            diagnostics["completed_stages"] = [
                {"stage_id": "compatibility_review", "message": "Reviewing implementation compatibility"},
            ]

        elif action == "hydrate_physical_terminals":
            before_terminal_signatures = {
                component_id: _component_terminal_signature(design, component_id)
                for component_id in target_component_ids
            }
            # Provider-backed pin hydration is intentionally separate from part
            # selection. Allocate documented terminals only; later convergence
            # iterations advance support synthesis, semantic netlist compilation,
            # and ERC. No whole ElectricalDesignRevision rebuild is required.
            diagnostics["operation_performed"] = True
            design = resolve_revision_terminals(
                design,
                components=components,
                evidence_provider=resolver_provider,
                allow_provider_resolution=True,
                eligible_component_ids=target_component_ids or None,
                cancellation_check=cancellation_check,
                deadline_monotonic=action_deadline,
                max_provider_calls=(
                    int(context.budget_remaining().get("terminal_resolution_attempts") or 0)
                    if context is not None else None
                ),
            )
            terminal_attempt = _dict(design.pop("terminal_resolution_attempt", {}))
            diagnostics["resolver"] = "resolve_revision_terminals"
            diagnostics["provider_failures"] = deepcopy(_list(terminal_attempt.get("provider_failures")))
            diagnostics["budget_usage"] = deepcopy(_dict(terminal_attempt.get("budget_usage")))
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["revision_refreshed"] = True
            diagnostics["target_progress"] = {
                component_id: (
                    before_terminal_signatures.get(component_id)
                    != _component_terminal_signature(design, component_id)
                )
                for component_id in target_component_ids
            }
            diagnostics["completed_stages"] = [
                {"stage_id": "terminal_allocation", "message": "Allocating required terminals"},
            ]

        elif action in {"synthesize_support_circuits", "repair_circuit_block"}:
            # CircuitBlock synthesis is the narrow recovery boundary. When root
            # identity is known, replace only affected block-owned records; the
            # global support validator still runs over the merged canonical set.
            diagnostics["operation_performed"] = True
            diagnostics["budget_usage"] = {"support_synthesis_attempts": 1}
            affected_blocks = list((context.affected_circuit_blocks if context else []) or [])
            if action == "repair_circuit_block" and affected_blocks:
                design = regenerate_affected_circuit_blocks(
                    design,
                    components=components,
                    affected_circuit_block_ids=affected_blocks,
                )
                diagnostics["resolver"] = "regenerate_affected_circuit_blocks"
            else:
                design = synthesize_circuit_blocks(
                    design,
                    components=components,
                    eligible_component_ids=target_component_ids or None,
                    eligible_interface_ids=target_interface_ids or None,
                    cancellation_check=cancellation_check,
                    deadline_monotonic=action_deadline,
                )
                diagnostics["resolver"] = "synthesize_circuit_blocks_targeted"
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["revision_refreshed"] = True
            diagnostics["completed_stages"] = [
                {"stage_id": "support_synthesis", "message": "Synthesizing support circuits"},
            ]
            if action == "repair_circuit_block":
                diagnostics["local_repair"] = True

        elif action == "repair_electrical_blockers":
            # Stage-complete ERC repair is intentionally bounded and
            # deterministic. Rebuild only known affected CircuitBlocks when
            # possible, then refresh physical net authority and rerun ERC. If a
            # blocker has no block scope, the netlist/ERC refresh still performs
            # a real internal operation; repeated-state protection will stop a
            # non-repairable root without weakening the gate.
            diagnostics["operation_performed"] = True
            diagnostics["budget_usage"] = {"erc_repair_attempts": 1}
            affected_blocks = list((context.affected_circuit_blocks if context else []) or [])
            if affected_blocks:
                design = regenerate_affected_circuit_blocks(
                    design,
                    components=components,
                    affected_circuit_block_ids=affected_blocks,
                )
                diagnostics["resolver"] = "regenerate_affected_circuit_blocks+semantic_netlist+erc"
            else:
                design = synthesize_circuit_blocks(
                    design,
                    components=components,
                    cancellation_check=cancellation_check,
                    deadline_monotonic=action_deadline,
                )
                diagnostics["resolver"] = "synthesize_circuit_blocks+semantic_netlist+erc"
            design = synthesize_semantic_netlist(
                design,
                components=components,
                cancellation_check=cancellation_check,
                deadline_monotonic=action_deadline,
            )
            ensure_running("electrical analysis")
            design = analyze_electrical_design(design)
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["revision_refreshed"] = True
            diagnostics["local_repair"] = True
            diagnostics["completed_stages"] = [
                {"stage_id": "erc_repair", "message": "Repairing electrical roots"},
                {"stage_id": "semantic_netlist", "message": "Compiling physical netlist"},
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ]

        elif action == "rebuild_local_semantic_netlist":
            diagnostics["operation_performed"] = True
            design = synthesize_semantic_netlist(
                design,
                components=components,
                eligible_interface_ids=target_interface_ids or None,
                cancellation_check=cancellation_check,
                deadline_monotonic=action_deadline,
            )
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["resolver"] = "synthesize_semantic_netlist"
            diagnostics["revision_refreshed"] = True
            diagnostics["completed_stages"] = [
                {"stage_id": "semantic_netlist", "message": "Compiling physical netlist"},
            ]

        elif action == "run_local_erc":
            diagnostics["operation_performed"] = True
            ensure_running("local ERC")
            semantic_signature = semantic_analysis_signature(design)
            design = analyze_electrical_design(design)
            analysis_summary = _dict(design.get("electrical_analysis_summary"))
            analysis_summary["input_semantic_signature"] = semantic_signature
            design["electrical_analysis_summary"] = analysis_summary
            design["readiness_report"] = build_readiness_report(_list(design.get("electrical_requirements")))
            design = refresh_electrical_design_revision(
                design, source=architecture, existing_revision=existing or None
            )
            diagnostics["resolver"] = "analyze_electrical_design"
            diagnostics["revision_refreshed"] = True
            diagnostics["completed_stages"] = [
                {"stage_id": "electrical_checks", "message": "Running electrical checks"},
            ]

        else:
            # Unknown/no-op action selection is an orchestration defect, not a
            # reason to spend a recovery attempt rebuilding the same revision.
            diagnostics["operation_performed"] = False
            diagnostics["internal_errors"] = [{
                "operation": action,
                "error_type": "UnknownRealizationAction",
                "message": f"No Electrical Realization executor is registered for action '{action}'.",
            }]

    except Exception as error:
        # A cooperative action deadline is an expected bounded-recovery outcome,
        # not an orchestration defect.  Classifying these TimeoutErrors as
        # INTERNAL_REALIZATION_ERROR produced the misleading user message
        # "orchestration failed" even when the executor simply exhausted its
        # configured action window. Preserve the candidate and let recovery
        # classify the remaining engineering roots.
        deadline_reached = bool(
            action_deadline is not None and time.monotonic() >= float(action_deadline)
        )
        is_action_timeout = bool(
            isinstance(error, TimeoutError)
            and ("deadline" in str(error).casefold() or deadline_reached)
        ) or deadline_reached
        cooperative_cancel = bool(
            not is_action_timeout
            and callable(cancellation_check)
            and cancellation_check()
            and "cancel" in str(error).casefold()
        )
        if is_action_timeout:
            diagnostics["action_timeout"] = {
                "operation": action,
                "error_type": "RealizationActionTimeout",
                "message": str(error)[:500] or f"Electrical Realization action '{action}' exceeded its hard execution deadline.",
            }
            diagnostics["bounded_exhaustion"] = True
            diagnostics["internal_errors"] = []
        elif cooperative_cancel:
            # User/request cancellation is a control-flow outcome, not an
            # implementation defect. The streaming loop owns the final cancelled
            # response and persisted checkpoint.
            diagnostics["cancelled"] = True
            diagnostics["internal_errors"] = []
        else:
            # Provider adapters are expected to return/record their own bounded
            # failures. A non-timeout exception escaping the selected realization
            # operation is therefore a genuine internal implementation failure.
            log_backend_exception("Electrical realization advancement", error)
            diagnostics["internal_errors"] = [
                *deepcopy(_list(diagnostics.get("internal_errors"))),
                {
                    "operation": action,
                    "error_type": type(error).__name__,
                    "message": str(error)[:500],
                },
            ]
        if not design:
            design = build_electrical_design_revision(
                architecture,
                existing_revision=existing or None,
            )
            diagnostics["resolver"] = "build_electrical_design_revision_fallback"

    # Resumability contract: every completed synchronous advancement leaves a
    # compact working checkpoint on the revision. The canonical content hash and
    # release gates remain authoritative; this metadata only tells a later
    # request where safe work already exists and which proof work remains.
    checkpoint_history = [
        deepcopy(item) for item in _list(existing.get("realization_checkpoint_history"))
        if isinstance(item, Mapping)
    ][-63:]
    proof_checkpoints = deepcopy(_list(_dict(design.get("part_resolution_summary")).get("proof_checkpoint_history_this_attempt")))
    checkpoint = {
        "revision_id": _text(design.get("electrical_design_revision_id")),
        "revision_hash": _text(design.get("content_hash")),
        "completed_action": action if diagnostics.get("operation_performed") is not False else "",
        "proof_checkpoints": proof_checkpoints[-24:],
        "pending_proof_work": deepcopy(_list(_dict(design.get("part_resolution_summary")).get("proof_work_queue")))[:64],
        "completed_stages": deepcopy(_list(diagnostics.get("completed_stages"))),
        "resumable": True,
        "resume_from_existing_revision": True,
        "phase_budgets": context.phase_budget_snapshot() if context is not None else {},
    }
    if checkpoint["completed_action"] or checkpoint["proof_checkpoints"] or checkpoint["completed_stages"]:
        checkpoint_history.append(deepcopy(checkpoint))
    design["realization_resume_checkpoint"] = checkpoint
    design["realization_checkpoint_history"] = checkpoint_history[-64:]
    _sync_electrical_design_into_architecture(architecture, design)
    diagnostics.update({
        "revision_id": _text(design.get("electrical_design_revision_id")),
        "revision_hash": _text(design.get("content_hash")),
        "part_resolution_status": _text(design.get("part_resolution_status")),
        "compatibility_review_status": _text(design.get("compatibility_review_status")),
        "compatibility_review_ready": design.get("compatibility_review_ready") is True,
        "terminal_resolution_status": _text(design.get("terminal_resolution_status")),
        "support_synthesis_status": _text(design.get("support_synthesis_status")),
        "semantic_netlist_status": _text(design.get("semantic_netlist_status")),
        "erc_status": _text(design.get("erc_status")),
        "complete_reviewable": design.get("complete_reviewable") is True,
    })
    return design, diagnostics


def _logical_projection_net_class(connection: Mapping[str, Any]) -> str:
    """Classify only the *visual* draft connection; never physical authority."""
    token = " ".join(
        _text(connection.get(key))
        for key in (
            "wire_kind", "classification", "kind", "protocol", "interface",
            "signal_role", "label", "description",
        )
    ).lower()
    if re.search(r"\b(?:ground|gnd|return|0v)\b", token):
        return "GROUND"
    if re.search(r"\b(?:vbat|battery|power|supply|rail|5v|3v3|12v|24v)\b", token):
        return "POWER"
    if re.search(r"\b(?:motor|phase|u\b|v\b|w\b)\b", token):
        return "MOTOR_OUTPUT"
    if re.search(r"\b(?:i2c|uart|serial|spi|can|rs-?485|usb|data|communication)\b", token):
        return "SIGNAL"
    if re.search(r"\b(?:analog|video|audio|adc|dac)\b", token):
        return "ANALOG"
    return "SIGNAL"


def _logical_projection_schematic_plan(
    architecture: Mapping[str, Any],
    electrical_design: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Create a connected, explicitly non-physical draft while realization runs.

    Users asked to keep seeing useful system progress even when exact parts or
    pins are unresolved. This projection shows architecture *logical intents*
    using clearly provisional terminals. It is never canonical and can never be
    used for PCB release.
    """
    raw_components = [
        dict(item) for item in _list(architecture.get("components"))
        if isinstance(item, Mapping) and _text(item.get("id"))
    ]
    raw_connections = [
        dict(item) for item in _list(
            architecture.get("connections") or architecture.get("electrical_connections")
        )
        if isinstance(item, Mapping)
        and _text(item.get("from") or item.get("source_component_id"))
        and _text(item.get("to") or item.get("target_component_id"))
    ]
    connected_ids = {
        _text(connection.get("from") or connection.get("source_component_id"))
        for connection in raw_connections
    } | {
        _text(connection.get("to") or connection.get("target_component_id"))
        for connection in raw_connections
    }
    conductive_ids = set(connected_ids)
    components = [
        item for item in raw_components
        if _is_electrical_component(item, connected_ids, conductive_ids)
    ]
    component_ids = {_text(item.get("id")) for item in components}
    logical_pins: dict[str, list[str]] = {component_id: [] for component_id in component_ids}

    def endpoint_pin(connection: Mapping[str, Any], source: bool) -> str:
        keys = (
            ("from_pin", "from_interface", "source_interface_id", "signal_role")
            if source
            else ("to_pin", "to_interface", "target_interface_id", "signal_role")
        )
        value = next((_text(connection.get(key)) for key in keys if _text(connection.get(key))), "")
        if not value:
            value = _text(connection.get("protocol") or connection.get("interface") or connection.get("label") or "LOGICAL")
        return value[:120] or "LOGICAL"

    nets: list[dict[str, Any]] = []
    for index, connection in enumerate(raw_connections, start=1):
        source_id = _text(connection.get("from") or connection.get("source_component_id"))
        target_id = _text(connection.get("to") or connection.get("target_component_id"))
        if source_id not in component_ids or target_id not in component_ids:
            continue
        source_pin = endpoint_pin(connection, True)
        target_pin = endpoint_pin(connection, False)
        if source_pin not in logical_pins[source_id]:
            logical_pins[source_id].append(source_pin)
        if target_pin not in logical_pins[target_id]:
            logical_pins[target_id].append(target_pin)
        connection_id = _text(connection.get("id")) or f"logical_connection_{index}"
        nets.append({
            "id": f"draft:{connection_id}",
            "label": _text(connection.get("label") or connection.get("short_label") or connection.get("protocol") or connection_id),
            "name": _text(connection.get("label") or connection.get("short_label") or connection.get("protocol") or connection_id),
            "net_class": _logical_projection_net_class(connection),
            "endpoints": [
                {
                    "part_id": source_id,
                    "pin": source_pin,
                    "pin_number": source_pin,
                    "logical_only": True,
                    "physical_terminal_status": "unresolved",
                },
                {
                    "part_id": target_id,
                    "pin": target_pin,
                    "pin_number": target_pin,
                    "logical_only": True,
                    "physical_terminal_status": "unresolved",
                },
            ],
            "source_connection_ids": [connection_id],
            "architecture_intent_ids": [connection_id],
            "realization_status": "logical_projection_only",
            "verification_required": True,
            "canonical_semantic_net": False,
            "logical_projection_only": True,
            "rationale": "Visible architecture intent only; Electrical Realization has not yet authorized physical terminals.",
        })

    parts: list[dict[str, Any]] = []
    for component in components:
        component_id = _text(component.get("id"))
        pins = [
            {
                "number": pin,
                "label": pin,
                "name": pin,
                "logical_only": True,
                "verification_status": "unresolved",
            }
            for pin in logical_pins.get(component_id, [])
        ]
        parts.append({
            "id": component_id,
            "source_component_id": component_id,
            "source_component_ids": [component_id],
            "label": _text(component.get("label") or component.get("name") or component_id),
            "symbol_type": "blank_ic",
            "role": _text(component.get("role") or component.get("type") or component.get("description")),
            "value": _text(component.get("voltage")),
            "pins": pins,
            "source_kind": "architecture_logical_projection",
            "verification_status": "logical_only",
            "pin_catalog_complete": False,
            "physical_terminal_allocation_complete": False,
            "renderable": True,
            "draft_projection": True,
        })

    design = _dict(electrical_design)
    return {
        "schema_version": SCHEMA_VERSION,
        "generation_status": "partial",
        "title": _text(architecture.get("title")) or "Electrical realization in progress",
        "summary": "Connected logical architecture projection. Every displayed terminal is provisional until Electrical Realization resolves exact parts and physical pins.",
        "parts": parts[:MAX_PARTS],
        "nets": nets[:MAX_NETS],
        "support_decisions": [],
        "unresolved_questions": [],
        "architecture_change_proposals": [],
        "draft_projection": True,
        "canonical_connectivity_authority": "none",
        "projection_authority": "architecture_logical_intent_only",
        "renderer_contract": {
            "geometry_only": True,
            "may_invent_pins": False,
            "may_invent_nets": False,
            "draft_logical_endpoints_are_not_physical": True,
        },
        "diagnostics": {
            "logical_projection_only": True,
            "logical_connection_count": len(nets),
            "electrical_realization_revision_id": _text(design.get("electrical_design_revision_id")),
            "part_resolution_status": _text(design.get("part_resolution_status")),
            "terminal_resolution_status": _text(design.get("terminal_resolution_status")),
            "canonical_release_allowed": False,
            "unconnected_parts": [
                part["id"] for part in parts
                if not any(part["id"] == _text(endpoint.get("part_id")) for net in nets for endpoint in _list(net.get("endpoints")))
            ],
        },
    }


def _repair_plan_issues(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    issues = list(_semantic_plan_issues(plan))
    blocking_proposals = _blocking_architecture_change_proposals(plan)
    status = _text(plan.get("generation_status")).lower()
    if status in {"partial", "needs_architecture_changes"} and (issues or blocking_proposals):
        issues.append({
            "code": "MODEL_DECLARED_INCOMPLETE",
            "message": "The model marked the plan incomplete even though deterministic normalization may be able to prove or repair the remaining paths.",
        })
    if blocking_proposals:
        issues.append({
            "code": "MODEL_PROPOSED_ARCHITECTURE_CHANGE",
            "message": "The model proposed an architecture change; retry once to determine whether the system-model endpoint evidence already resolves it.",
        })
    return issues[:50]


def _plan_score(plan: Mapping[str, Any], issues: Sequence[Mapping[str, Any]]) -> Tuple[int, ...]:
    status = _text(plan.get("generation_status")).lower()
    status_rank = 2 if status == "complete" else 1 if status == "partial" else 0
    proposal_count = len(_list(plan.get("architecture_change_proposals")))
    diagnostics = _dict(plan.get("diagnostics"))
    dropped_endpoints = len(_list(diagnostics.get("dropped_endpoints")))
    dropped_nets = len(_list(diagnostics.get("dropped_nets")))
    rejected_ordinals = len(_list(diagnostics.get("rejected_model_pin_evidence")))
    motor_outputs = sum(1 for net in _list(plan.get("nets")) if isinstance(net, Mapping) and _text(net.get("net_class")).upper() == "MOTOR_OUTPUT")
    canonical_connections = len({
        _text(source_id)
        for net in _list(plan.get("nets")) if isinstance(net, Mapping)
        for source_id in _list(net.get("source_connection_ids"))
        if _text(source_id)
    })
    return (
        -len(issues),
        -dropped_endpoints,
        -dropped_nets,
        -rejected_ordinals,
        canonical_connections,
        motor_outputs,
        -proposal_count,
        len(_list(plan.get("nets"))),
        status_rank,
    )


def build_schematic_repair_prompt(
    architecture: Mapping[str, Any],
    user_request: str,
    plan: Mapping[str, Any],
    critical_issues: Sequence[Mapping[str, Any]],
) -> str:
    compact = compact_architecture_for_schematic(architecture)
    repair_context = {
        "critical_issues": [dict(item) for item in critical_issues],
        "prior_plan": {
            "schema_version": plan.get("schema_version"),
            "title": plan.get("title"),
            "summary": plan.get("summary"),
            "parts": _list(plan.get("parts")),
            "nets": _list(plan.get("nets")),
            "support_decisions": _list(plan.get("support_decisions")),
            "unresolved_questions": _list(plan.get("unresolved_questions")),
        },
    }
    return "\n\n".join([
        f"USER_REQUEST:\n{_text(user_request) or 'Generate a complete editable schematic from the current architecture.'}",
        f"ARCHITECTURE:\n{json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}",
        f"FAILED_PLAN_REVIEW:\n{json.dumps(repair_context, ensure_ascii=False, separators=(',', ':'))}",
        "Return a corrected schematic-plan JSON object, not a patch. Resolve every critical issue possible while preserving valid prior reasoning and using only Electrical Realization-authorized physical terminals. If exact architecture representation prevents completion, retain every safe valid net, set generation_status to partial or needs_architecture_changes, and return concrete architecture_change_proposals instead of refusing.",
    ])


@schematic_generation_bp.post("/schematic/generate/cancel")
def schematic_generate_cancel():
    payload = request.get_json(silent=True) or {}
    request_id = _text(payload.get("request_id"))
    return {
        "request_id": request_id,
        "cancelled": cancel_generation_job(request_id),
    }


@schematic_generation_bp.post("/schematic/generate/stream")
def schematic_generate_stream():
    payload = request.get_json(silent=True) or {}

    @stream_with_context
    def generate():
        compiler_invocation_count = 0
        request_id = _text(payload.get("request_id")) or f"schematic-{int(time.time() * 1000)}"
        workspace_id = _text(payload.get("workspace_id")) or "default"
        generation_job = register_generation_job(request_id)
        latest_checkpoint_meta: dict[str, Any] = {}
        try:
            source_architecture = _dict(payload.get("architecture"))
            # A blocked architecture may be converted only after an explicit
            # user confirmation. This does not grant canonical authority: the
            # result is always a non-committable working draft and carries the
            # source blocker ledger forward.
            allow_working_architecture = bool(
                payload.get("allow_working_architecture") is True
                and payload.get("user_confirmed_blocker_override") is True
            )
            architecture, conversion_authority = downstream_conversion_projection(
                source_architecture,
                allow_working_architecture=allow_working_architecture,
            )
            if not architecture:
                failure = canonical_gate_failure(source_architecture, "Schematic")
                yield _packet({"type": "final", "data": {
                    "status": "needs_architecture_changes",
                    "can_commit": False,
                    "schematic_plan": None,
                    "message": failure["message"],
                    "blockers": failure["blockers"] or [{"code": failure["code"], "message": failure["message"]}],
                    "completion_gate": failure["completion_gate"],
                    "architecture_change_proposals": [],
                    "diagnostics": {"canonical_gate": failure},
                }})
                return
            working_draft = conversion_authority == "working_architecture_draft"
            source_architecture_blockers = deepcopy(_list(source_architecture.get("structural_blockers"))) if working_draft else []
            architecture, endpoint_repairs = recover_missing_connection_components(architecture)

            # Frontend state is never sufficient authority to resume a physical
            # realization. Reject an embedded ElectricalDesignRevision unless it
            # belongs to this exact canonical architecture identity. A requested
            # resume loads the complete server-side checkpoint keyed by an exact
            # architecture fingerprint, not by the small integer revision.
            incoming_design = _dict(
                architecture.get("electrical_design")
                or _dict(architecture.get("system_model")).get("electrical_design")
            )
            if incoming_design and not electrical_design_matches_architecture(incoming_design, architecture):
                architecture.pop("electrical_design", None)
                for model_key in ("system_model", "canonical_model"):
                    model = _dict(architecture.get(model_key))
                    if model:
                        model.pop("electrical_design", None)
                        architecture[model_key] = model
                incoming_design = {}

            if payload.get("resume_requested") is True:
                checkpoint_record = load_realization_checkpoint(
                    workspace_id=workspace_id,
                    architecture=architecture,
                    checkpoint_id=_text(payload.get("resume_checkpoint_id")),
                )
                if checkpoint_record:
                    checkpoint_design = _dict(checkpoint_record.get("electrical_design"))
                    if checkpoint_design:
                        _sync_electrical_design_into_architecture(architecture, checkpoint_design)
                        latest_checkpoint_meta = {
                            "checkpoint_id": _text(checkpoint_record.get("checkpoint_id")),
                            "architecture_fingerprint": _text(checkpoint_record.get("architecture_fingerprint")),
                            "updated_at": checkpoint_record.get("updated_at"),
                        }

            if not _list(architecture.get("components")):
                yield _packet({
                    "type": "final",
                    "data": {
                        "status": "needs_architecture_changes",
                        "can_commit": False,
                        "schematic_plan": None,
                        "message": "The current project does not expose any canonical electrical components, so there is no grounded circuit to draw yet.",
                        "blockers": [{"code": "NO_ELECTRICAL_COMPONENTS", "message": "Add the product's physical power, control, sensor, driver, and load components to the architecture."}],
                        "architecture_change_proposals": [{
                            "id": "add_electrical_architecture",
                            "title": "Define the electrical subsystem",
                            "summary": "Add system-model electrical components and exact source, return, signal, and load interfaces before generating the schematic.",
                            "rationale": "A schematic cannot be grounded in requirement, mechanical, or software nodes alone.",
                            "affected_component_ids": [],
                            "suggested_changes": [{"target_id": "", "action": "Add physical electrical components and their intended connections.", "reason": "Creates the canonical source of truth for schematic generation."}],
                            "blocker_codes": ["NO_ELECTRICAL_COMPONENTS"],
                            "user_decision_required": True,
                        }],
                        "diagnostics": {},
                    },
                })
                return

            recovery_context: ElectricalRealizationRecoveryContext | None = None
            # Bootstrap the deterministic ElectricalDesignRevision before any
            # recovery scheduler decision.  This turns the architecture into an
            # explicit required-part ledger (for example 0/16) without invoking
            # providers, so the first network action is always component-scoped.
            try:
                electrical_design, bootstrap_created = _bootstrap_electrical_realization_revision(
                    architecture
                )
            except Exception as error:
                log_backend_exception("Electrical Realization bootstrap failed", error)
                yield _packet({"type": "final", "data": {
                    "status": "electrical_realization_failed",
                    "generation_status": "partial",
                    "working_candidate": False,
                    "canonical": False,
                    "can_commit": False,
                    "schematic_plan": None,
                    "message": "Electrical Realization could not initialize the required-part ledger before schematic recovery.",
                    "blockers": [{
                        "code": "ELECTRICAL_REALIZATION.BOOTSTRAP_FAILED",
                        "scope": "electrical_realization",
                        "message": "The deterministic ElectricalDesignRevision bootstrap failed before any provider-backed work was attempted.",
                    }],
                    "automatic_stop": {
                        "category": INTERNAL_REALIZATION_ERROR,
                        "reason": "electrical_realization_bootstrap_failed",
                    },
                    "diagnostics": {
                        "error_type": type(error).__name__,
                    },
                }})
                return
            if bootstrap_created:
                latest_checkpoint_meta = save_realization_checkpoint(
                    workspace_id=workspace_id,
                    request_id=request_id,
                    architecture=architecture,
                    electrical_design=electrical_design,
                )
            realization_ready, electrical_design, realization_blockers = _electrical_realization_gate(architecture)
            if not realization_ready:
                # Show the user a connected logical projection immediately, then
                # continue automatically through exact part/evidence resolution,
                # terminal allocation, support synthesis, SemanticNet compilation,
                # and ERC. The draft is visual progress only and can never become
                # canonical or feed PCB generation.
                plan = _logical_projection_schematic_plan(architecture, electrical_design)
                plan["source_architecture_authority"] = conversion_authority
                draft_status = "draft_projection"
                draft_progress = schematic_progress_summary(
                    electrical_design,
                    blockers=realization_blockers,
                    status=draft_status,
                )
                draft_progress["realization_stages"] = realization_stage_snapshot(
                    electrical_design,
                    realization_blockers,
                )
                draft_progress["active_realization_stage"] = current_realization_stage(
                    electrical_design,
                    realization_blockers,
                )
                draft_progress["maverick_continuing_automatically"] = True
                yield _packet(_progress(
                    "electrical_realization",
                    "Showing the logical architecture projection while Maverick resolves exact electrical implementation",
                    0,
                    "active",
                ))
                candidate = candidate_stream_payload(
                    plan,
                    electrical_design,
                    blockers=realization_blockers,
                    status=draft_status,
                    message="Connected logical projection is visible. Maverick is continuing automatically; displayed terminals are provisional until exact parts and physical pins are resolved.",
                    compiled_architecture=architecture,
                )
                candidate.update({
                    "architecture_blockers": [],
                    "architecture_change_proposals": [],
                    "source_architecture_authority": conversion_authority,
                    "draft_from_working_architecture": working_draft,
                        "preview_only": True,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                    "progress": draft_progress,
                })
                yield _packet({"type": "candidate", "data": candidate})

                primary_progress = _dict(draft_progress.get("primary_parts"))
                yield _packet(_progress(
                    "part_resolution",
                    f"Selecting primary parts — {int(primary_progress.get('completed') or 0)}/{int(primary_progress.get('total') or 0)}",
                    0,
                    "active",
                ))

                part_summary_for_budget = _dict(electrical_design.get("part_resolution_summary"))
                selected_part_ids_for_budget = {
                    _text(item.get("component_id"))
                    for item in _list(electrical_design.get("selected_parts"))
                    if isinstance(item, Mapping) and _text(item.get("component_id"))
                }
                # The first realization gate can legitimately precede population of
                # part_resolution_summary/selected_parts.  Size the safety envelope
                # from the canonical architecture too; otherwise a 15-component
                # design can incorrectly inherit the one-part minimum (24 ops / 8
                # evidence calls) before its first evidence pass has even discovered
                # the authoritative required-part ledger.  Overestimating here is
                # safe: operation/provider counts are runaway guards and the wall
                # clock + scope-aware stall detector remain the hard convergence
                # bounds.
                canonical_component_count_for_budget = len([
                    item for item in _list(architecture.get("components"))
                    if isinstance(item, Mapping) and _text(item.get("id") or item.get("component_id"))
                ])
                required_primary_parts = max(
                    1,
                    int(part_summary_for_budget.get("required_component_count") or 0),
                    len(_list(part_summary_for_budget.get("required_component_ids"))),
                    len(selected_part_ids_for_budget),
                    canonical_component_count_for_budget,
                )
                # Network evidence actions checkpoint one implementation at a time by
                # default.  Use the same batch size here when sizing the operation
                # envelope; otherwise an initially-empty part summary can leave a
                # realistic 16-part design stuck at the configured 24-operation floor.
                part_batch_size = max(1, min(8, int(os.getenv("SCHEMATIC_PART_RESOLUTION_BATCH_SIZE", "1"))))
                terminal_batch_size = max(1, min(8, int(os.getenv("SCHEMATIC_TERMINAL_HYDRATION_BATCH_SIZE", "4"))))
                support_batch_size = max(1, min(16, int(os.getenv("SCHEMATIC_SUPPORT_SYNTHESIS_BATCH_SIZE", "8"))))
                semantic_batch_size = max(1, min(32, int(os.getenv("SCHEMATIC_SEMANTIC_NET_BATCH_SIZE", "16"))))
                interface_count = max(
                    len(_list(electrical_design.get("interface_intents"))),
                    len(_list(architecture.get("connections") or architecture.get("electrical_connections"))),
                )
                def _ceil_div(value: int, divisor: int) -> int:
                    return (max(0, int(value)) + max(1, int(divisor)) - 1) // max(1, int(divisor))
                # One complete bounded product-selection pass + one unresolved-only
                # evidence retry, followed by batched terminal/support/net/ERC work.
                # A fixed 16/24-operation cap was mathematically smaller than the
                # scheduler's own work decomposition for realistic 11-16 part
                # designs, so valid runs exhausted the operation counter before
                # reaching SemanticNet/ERC. Treat the configured value as a floor
                # and scale the hard operation envelope to the minimum full-pass
                # plan while wall-clock/provider budgets remain the actual bound.
                planned_full_pass_operations = (
                    _ceil_div(required_primary_parts, part_batch_size) * 2
                    + _ceil_div(required_primary_parts, terminal_batch_size)
                    + _ceil_div(required_primary_parts, support_batch_size)
                    + _ceil_div(interface_count, semantic_batch_size)
                    + 4  # compatibility, ERC/repair, final refresh/recheck headroom
                )
                # Some terminal/evidence providers intentionally checkpoint at a
                # finer granularity than the scheduler batch (for example one
                # connector catalog hydration per component). Keep operation count
                # as a runaway-loop guard, not a smaller hidden budget than the
                # wall-clock envelope. Scope-aware stall detection now prevents
                # repeated identical work from consuming this headroom.
                minimum_full_pass_operations = max(
                    planned_full_pass_operations,
                    required_primary_parts * 4 + _ceil_div(interface_count, semantic_batch_size) + 8,
                )
                configured_operations = int(os.getenv(
                    "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_OPERATIONS",
                    os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_ITERATIONS", "24"),
                ))
                max_operations = max(2, min(80, max(configured_operations, minimum_full_pass_operations)))
                configured_max_elapsed = float(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_SECONDS", "120"))
                hard_max_elapsed = max(60.0, min(3600.0, float(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_HARD_MAX_SECONDS", "1800"))))
                max_elapsed_seconds = max(5.0, min(hard_max_elapsed, configured_max_elapsed))

                def provider_budget(env_name: str, *, base: int, per_part: int, ceiling: int) -> int:
                    """Bound provider calls without making a valid N-part pass impossible.

                    Part/evidence/terminal budgets count provider calls, not outer
                    recovery-loop iterations. A flat budget of eight can therefore
                    be smaller than one legitimate pass across several required
                    implementations. Explicit environment values remain authoritative;
                    only the defaults scale with required primary-part count. The
                    global operation and wall-clock envelopes remain the final bound.
                    """
                    explicit = os.getenv(env_name)
                    requested = int(explicit) if explicit not in (None, "") else max(base, required_primary_parts * per_part)
                    return max(1, min(ceiling, requested))

                phase_budget_env = {
                    "part_selection_evidence": "SCHEMATIC_PHASE_PART_EVIDENCE_SECONDS",
                    "targeted_unresolved_retry": "SCHEMATIC_PHASE_TARGETED_RETRY_SECONDS",
                    "compatibility_review": "SCHEMATIC_PHASE_COMPATIBILITY_REVIEW_SECONDS",
                    "physical_terminals": "SCHEMATIC_PHASE_PHYSICAL_TERMINALS_SECONDS",
                    "support_synthesis": "SCHEMATIC_PHASE_SUPPORT_SYNTHESIS_SECONDS",
                    "semantic_netlist": "SCHEMATIC_PHASE_SEMANTIC_NETLIST_SECONDS",
                    "erc_repair": "SCHEMATIC_PHASE_ERC_REPAIR_SECONDS",
                    "schematic_compilation": "SCHEMATIC_PHASE_COMPILATION_SECONDS",
                }
                phase_budget_overrides = {}
                for phase_name, env_name in phase_budget_env.items():
                    explicit = os.getenv(env_name)
                    if explicit not in (None, ""):
                        phase_budget_overrides[phase_name] = max(0.0, float(explicit))

                phase_floor_env = {
                    "targeted_unresolved_retry": "SCHEMATIC_PHASE_MIN_TARGETED_RETRY_SECONDS",
                    "compatibility_review": "SCHEMATIC_PHASE_MIN_COMPATIBILITY_REVIEW_SECONDS",
                    "physical_terminals": "SCHEMATIC_PHASE_MIN_PHYSICAL_TERMINALS_SECONDS",
                    "support_synthesis": "SCHEMATIC_PHASE_MIN_SUPPORT_SYNTHESIS_SECONDS",
                    "semantic_netlist": "SCHEMATIC_PHASE_MIN_SEMANTIC_NETLIST_SECONDS",
                    "erc_repair": "SCHEMATIC_PHASE_MIN_ERC_REPAIR_SECONDS",
                    "schematic_compilation": "SCHEMATIC_PHASE_MIN_COMPILATION_SECONDS",
                }
                phase_floor_overrides = {}
                for phase_name, env_name in phase_floor_env.items():
                    explicit = os.getenv(env_name)
                    if explicit not in (None, ""):
                        phase_floor_overrides[phase_name] = max(0.0, float(explicit))
                adaptive_phase_borrowing = _text(os.getenv("SCHEMATIC_PHASE_ADAPTIVE_BORROWING", "true")).casefold() not in {
                    "0", "false", "off", "no",
                }

                recovery_context = ElectricalRealizationRecoveryContext(
                    max_global_operations=max_operations,
                    max_elapsed_seconds=max_elapsed_seconds,
                    phase_budget_seconds=phase_budget_overrides,
                    phase_minimum_reserve_seconds=phase_floor_overrides,
                    adaptive_phase_borrowing=adaptive_phase_borrowing,
                    max_provider_failures=max(1, min(10, int(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_PROVIDER_FAILURES", "3")))),
                    max_identical_states=max(1, min(5, int(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_IDENTICAL_STATES", "2")))),
                    max_part_discovery_attempts=provider_budget(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_PART_DISCOVERY_ATTEMPTS",
                        base=8,
                        per_part=6,
                        ceiling=400,
                    ),
                    max_evidence_retrieval_attempts=provider_budget(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_EVIDENCE_RETRIEVAL_ATTEMPTS",
                        base=8,
                        per_part=6,
                        ceiling=400,
                    ),
                    max_terminal_resolution_attempts=provider_budget(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_TERMINAL_RESOLUTION_ATTEMPTS",
                        base=8,
                        per_part=3,
                        ceiling=200,
                    ),
                    max_part_replacement_attempts=provider_budget(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_PART_REPLACEMENT_ATTEMPTS",
                        base=4,
                        per_part=2,
                        ceiling=100,
                    ),
                    max_support_synthesis_attempts=max(1, min(20, int(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_SUPPORT_SYNTHESIS_ATTEMPTS", "6")))),
                    max_erc_repair_attempts=max(1, min(20, int(os.getenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_ERC_REPAIR_ATTEMPTS", "6")))),
                )
                heartbeat_interval_seconds = max(2.0, min(15.0, float(os.getenv(
                    "SCHEMATIC_ELECTRICAL_REALIZATION_HEARTBEAT_SECONDS", "5"
                ))))
                recovery_context.record_state(
                    electrical_design,
                    realization_blockers,
                    action="initial",
                    diagnostics={},
                )
                recovery_stop = termination_for_context(
                    electrical_design,
                    realization_blockers,
                    recovery_context,
                )
                realization_diagnostics: dict[str, Any] = {}
                latest_live_part_progress: dict[str, int] = {}
                latest_live_action_message: str = ""

                def live_part_progress_from_event(event: Mapping[str, Any]) -> dict[str, int]:
                    required = int(event.get("required_count") or event.get("component_total") or 0)
                    examined = int(event.get("examined_count") or event.get("component_index") or 0)
                    verified = int(event.get("verified_count") or 0)
                    if required <= 0:
                        return {}
                    return {
                        "required_count": required,
                        "examined_count": max(0, min(required, examined)),
                        "verified_count": max(0, min(required, verified)),
                        "remaining_unexamined_count": max(0, required - examined),
                    }

                def live_part_heartbeat_message(action_name: str, default_message: str) -> str:
                    if not latest_live_part_progress:
                        return default_message
                    prefix = (
                        "Resolving evidence"
                        if action_name == "resolve_evidence"
                        else "Selecting primary parts"
                    )
                    return (
                        f"{prefix} — "
                        f"{latest_live_part_progress['verified_count']}/{latest_live_part_progress['required_count']} verified · "
                        f"{latest_live_part_progress['examined_count']}/{latest_live_part_progress['required_count']} examined"
                    )

                while not realization_ready and recovery_stop is None:
                    active_stage_before = current_realization_stage(
                        electrical_design,
                        realization_blockers,
                    )
                    active_stage_name = _text(active_stage_before.get("stage"))
                    work_item = next_realization_work_item(
                        electrical_design,
                        recovery_context,
                        realization_blockers,
                    )
                    # Scheduler suppression is advisory; enforce duplicate
                    # proof-node limits again immediately before dispatch so a
                    # changing checkpoint/diagnostic cannot send the same network
                    # task to providers a third time in one recovery envelope.
                    guarded_work_item = guard_network_proof_dispatch(
                        electrical_design,
                        recovery_context,
                        work_item,
                    )
                    if guarded_work_item.get("dispatch_guarded") is True:
                        original_action = _text(work_item.get("action"))
                        original_tasks = _dict(work_item.get("proof_task_by_component"))
                        print(
                            "ELECTRICAL REALIZATION DISPATCH GUARD "
                            f"original_action={original_action or '-'} "
                            f"original_tasks={','.join(f'{cid}:{_text(task)}' for cid, task in sorted(original_tasks.items())) or '-'} "
                            f"replacement_action={_text(guarded_work_item.get('action')) or '-'} "
                            f"components={','.join(_text(v) for v in _list(guarded_work_item.get('component_ids')) if _text(v)) or '-'}",
                            flush=True,
                        )
                        work_item = guarded_work_item
                    action = _text(work_item.get("action")) or "run_local_erc"
                    if action == "initialize_electrical_revision":
                        # Defense-in-depth for callers that enter the recovery loop
                        # with an empty revision. The normal production path already
                        # bootstraps before constructing recovery_context, so seeing
                        # this sentinel here means state was removed or corrupted.
                        try:
                            electrical_design, bootstrap_created = _bootstrap_electrical_realization_revision(
                                architecture
                            )
                        except Exception as error:
                            recovery_context.failure_classifications.append({
                                "kind": "ELECTRICAL_REALIZATION_BOOTSTRAP_FAILED",
                                "reason": str(error)[:500],
                            })
                            recovery_stop = (
                                INTERNAL_REALIZATION_ERROR,
                                "electrical_realization_bootstrap_failed",
                            )
                            break
                        if bootstrap_created:
                            latest_checkpoint_meta = save_realization_checkpoint(
                                workspace_id=workspace_id,
                                request_id=request_id,
                                architecture=architecture,
                                electrical_design=electrical_design,
                            )
                        realization_ready, electrical_design, realization_blockers = _electrical_realization_gate(
                            architecture
                        )
                        continue
                    if action == "invalid_network_scope":
                        recovery_context.failure_classifications.append({
                            "kind": "NETWORK_RECOVERY_ACTION_MISSING_SCOPE",
                            "action": action,
                            "reason": _text(work_item.get("reason")),
                        })
                        recovery_stop = (
                            INTERNAL_REALIZATION_ERROR,
                            "network_recovery_action_missing_component_scope",
                        )
                        break
                    # Waiting states are scheduler terminal states, not executable
                    # realization actions. Sending them through
                    # _advance_electrical_realization produced an
                    # UnknownRealizationAction and incorrectly surfaced a genuine
                    # evidence/user wait as an INTERNAL_REALIZATION_ERROR.
                    if action == "waiting_for_external_evidence":
                        recovery_stop = (
                            WAITING_FOR_EXTERNAL_EVIDENCE,
                            "manufacturer_or_document_evidence_unavailable",
                        )
                        break
                    if action == "waiting_for_user_decision":
                        recovery_stop = (
                            WAITING_FOR_USER_DECISION,
                            _text(work_item.get("reason")) or "user_engineering_decision_required",
                        )
                        break
                    if action in {"phase_budget_exhausted", "recovery_budget_exhausted", "deterministic_input_stalled"}:
                        recovery_stop = termination_for_context(
                            electrical_design,
                            realization_blockers,
                            recovery_context,
                        ) or (
                            AUTOMATIC_RECOVERY_EXHAUSTED,
                            _text(work_item.get("reason")) or action,
                        )
                        break
                    scoped_network_component_ids = [
                        _text(value)
                        for value in _list(_dict(work_item).get("component_ids"))
                        if _text(value)
                    ]
                    if action in {"resolve_primary_parts", "resolve_evidence"} and not scoped_network_component_ids:
                        recovery_context.failure_classifications.append({
                            "kind": "NETWORK_RECOVERY_ACTION_MISSING_SCOPE",
                            "action": action,
                            "stage": _text(work_item.get("stage")),
                            "reason": "The scheduler produced a network-backed action without component_ids.",
                        })
                        recovery_stop = (
                            INTERNAL_REALIZATION_ERROR,
                            "network_recovery_action_missing_component_scope",
                        )
                        break
                    if action in {
                        "review_implementation_compatibility",
                        "hydrate_physical_terminals",
                        "synthesize_support_circuits",
                        "repair_circuit_block",
                        "rebuild_local_semantic_netlist",
                        "run_local_erc",
                        "repair_electrical_blockers",
                    } and not _text(work_item.get("input_signature")):
                        work_item["input_signature"] = deterministic_action_input_signature(
                            electrical_design, action, work_item
                        )
                    before_revision_hash = meaningful_revision_hash(electrical_design)
                    before_part_summary = _dict(electrical_design.get("part_resolution_summary"))
                    before_resolved_count = int(before_part_summary.get("resolved_component_count") or 0)
                    proof_task_map = _dict(work_item.get("proof_task_by_component"))
                    proof_task_label = ",".join(
                        f"{cid}:{_text(proof_task_map.get(cid))}"
                        for cid in dict.fromkeys(_text(v) for v in _list(work_item.get("component_ids")) if _text(v))
                        if _text(proof_task_map.get(cid))
                    ) or action.upper()
                    print(
                        "ELECTRICAL REALIZATION ACTION START "
                        f"action={action} "
                        f"components={','.join(dict.fromkeys(_text(v) for v in _list(work_item.get('component_ids')) if _text(v))) or '-'} "
                        f"interfaces={','.join(dict.fromkeys(_text(v) for v in _list(work_item.get('interface_ids')) if _text(v))) or '-'} "
                        f"proof_task={proof_task_label} "
                        f"operation={recovery_context.operation_count + 1}/{int(recovery_context.max_global_operations or recovery_context.max_iterations)} "
                        f"revision_hash={before_revision_hash[:12]} "
                        f"input_signature={_text(work_item.get('input_signature'))[:12] or '-'}"
                    )
                    action_deadline = recovery_context.begin_action(action)
                    # Keep provider progress action-local as well. A timed-out worker
                    # may emit a final cancellation event while unwinding; sharing one
                    # queue across actions can leak that stale event into the next
                    # action's UI/heartbeat stream.
                    provider_progress_events: "queue.Queue[dict[str, Any]]" = queue.Queue()
                    # Use a fresh provider instance for every outer recovery action.
                    # Timed-out workers are isolated and may need a short period to
                    # unwind after cooperative cancellation; reusing their mutable
                    # provider deadline/callback state in the next action creates a
                    # cross-thread race. Durable evidence/cache state remains shared.
                    realization_provider = _electrical_realization_provider()
                    provider_set_runtime_controls = getattr(realization_provider, "set_runtime_controls", None)
                    if callable(provider_set_runtime_controls):
                        provider_set_runtime_controls(
                            progress_callback=lambda event: provider_progress_events.put(dict(event)),
                            deadline_monotonic=action_deadline,
                            cancellation_check=generation_job.cancel_event.is_set,
                        )
                    stage_id, _ = progress_stage_for_action(action)
                    stage_message = progress_message_for_action(
                        action,
                        electrical_design,
                        realization_blockers,
                        stage_name=active_stage_name,
                    )
                    if action == "resolve_evidence":
                        yield _packet(_progress(
                            "evidence_resolution",
                            f"Resolving evidence — {int(active_stage_before.get('resolved_count') or 0)}/{int(active_stage_before.get('required_count') or 0)}",
                            0,
                            "active",
                        ))
                    yield _packet(_progress(
                        stage_id,
                        stage_message,
                        0,
                        "active",
                    ))
                    before_metrics = realization_progress_metrics(
                        electrical_design,
                        realization_blockers,
                    )
                    # Run the potentially long provider/evidence action in a request-context
                    # worker so the NDJSON response can keep streaming granular provider
                    # progress and periodic heartbeats instead of appearing frozen for
                    # several minutes. The action-local provider carries the same
                    # monotonic deadline into every nested lookup/extraction call.

                    action_cancel_event = __import__("threading").Event()

                    def action_cancelled() -> bool:
                        return generation_job.cancel_event.is_set() or action_cancel_event.is_set()

                    action_started = time.monotonic()
                    last_heartbeat = action_started
                    max_action_seconds = max(5.0, float(os.getenv(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_ACTION_SECONDS", "120"
                    )))
                    # Selection/evidence actions are now checkpointed to tiny
                    # component batches. Give the *outer* worker the same bounded
                    # per-part contract as the provider. Cooperative provider
                    # deadlines are necessary but not sufficient: a browser,
                    # DNS/socket edge, parser, or other nested call can fail to
                    # observe the narrowed provider deadline and otherwise occupy
                    # the full 120s action slot. With batch_size=1 that made three
                    # unrelated evidence stalls consume ~360s of a 600s run.
                    action_cap_seconds = max_action_seconds
                    if action in {"resolve_primary_parts", "resolve_evidence"}:
                        scoped_target_count = len(scoped_network_component_ids)
                        per_part_seconds = max(1.0, min(90.0, float(os.getenv(
                            "SCHEMATIC_ELECTRICAL_REALIZATION_MAX_SECONDS_PER_PART", "45"
                        ))))
                        network_grace_seconds = max(2.0, min(30.0, float(os.getenv(
                            "SCHEMATIC_ELECTRICAL_REALIZATION_NETWORK_ACTION_GRACE_SECONDS", "12"
                        ))))
                        action_cap_seconds = min(
                            max_action_seconds,
                            per_part_seconds * scoped_target_count + network_grace_seconds,
                        )
                    hard_action_deadline = min(
                        float(action_deadline or recovery_context.deadline_monotonic),
                        float(recovery_context.deadline_monotonic),
                        action_started + action_cap_seconds,
                    )
                    # Give the cooperative provider/action stack its own earlier
                    # deadline so it has bounded time to unwind, build a partial
                    # ElectricalDesignRevision, and return before the outer worker
                    # must be abandoned. Previously inner and outer deadlines were
                    # identical, so a provider could start an LLM/browser operation
                    # at the deadline edge and continue after the HTTP response ended.
                    cleanup_reserve_seconds = max(1.0, min(12.0, float(os.getenv(
                        "SCHEMATIC_ELECTRICAL_REALIZATION_WORKER_CLEANUP_RESERVE_SECONDS",
                        "12" if action in {"resolve_primary_parts", "resolve_evidence"} else "2",
                    ))))
                    inner_action_deadline = max(
                        action_started + 1.0,
                        hard_action_deadline - cleanup_reserve_seconds,
                    )
                    inner_action_deadline = min(inner_action_deadline, hard_action_deadline)

                    if callable(provider_set_runtime_controls):
                        provider_set_runtime_controls(
                            progress_callback=lambda event: provider_progress_events.put(dict(event)),
                            deadline_monotonic=inner_action_deadline,
                            cancellation_check=action_cancelled,
                        )

                    # Run against an isolated architecture copy. A timed-out worker
                    # must never mutate the request's authoritative working state
                    # after the orchestrator has already moved on.
                    action_architecture = deepcopy(architecture)

                    @copy_current_request_context
                    def run_realization_action():
                        return _advance_electrical_realization(
                            action_architecture,
                            action=action,
                            work_item=work_item,
                            context=recovery_context,
                            provider=realization_provider,
                            cancellation_check=action_cancelled,
                            deadline_monotonic=inner_action_deadline,
                        )
                    action_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maverick-realization")
                    action_future = action_executor.submit(run_realization_action)
                    action_timed_out = False
                    action_cancelled_by_user = False
                    try:
                        while not action_future.done():
                            emitted_provider_event = False
                            while True:
                                try:
                                    provider_event = provider_progress_events.get_nowait()
                                except queue.Empty:
                                    break
                                emitted_provider_event = True
                                provider_stage = _text(provider_event.get("stage")) or stage_id
                                provider_message = _text(provider_event.get("message")) or stage_message
                                provider_status = _text(provider_event.get("status")) or "active"
                                latest_live_action_message = provider_message
                                live_counts = live_part_progress_from_event(provider_event)
                                if live_counts:
                                    latest_live_part_progress = live_counts
                                yield _packet(_progress(
                                    provider_stage,
                                    provider_message,
                                    int(round(recovery_context.elapsed_seconds)),
                                    provider_status,
                                    **live_counts,
                                ))
                            now = time.monotonic()
                            if generation_job.cancel_event.is_set():
                                action_cancelled_by_user = True
                                action_cancel_event.set()
                                action_future.cancel()
                                break
                            if now >= hard_action_deadline:
                                # The provider and executor already own the same monotonic
                                # deadline. Give a just-expired worker a short bounded window
                                # to *naturally* unwind that deadline and return its partial
                                # ElectricalDesignRevision before declaring an outer timeout.
                                # The previous code discarded the isolated action copy at the
                                # exact deadline boundary, so real web/evidence work could finish
                                # but never be promoted. Do not set the cancellation bit until
                                # the unwind window itself expires: cancellation is semantically
                                # different from a deadline and some nested providers check it
                                # before their deadline.
                                unwind_seconds = max(0.25, min(10.0, float(os.getenv(
                                    "SCHEMATIC_ELECTRICAL_REALIZATION_WORKER_UNWIND_SECONDS", "4"
                                ))))
                                try:
                                    action_future.result(timeout=unwind_seconds)
                                except FutureTimeoutError:
                                    # The hard deadline is an admission-control boundary,
                                    # not a reason to throw away a result that is already
                                    # unwinding on the isolated worker copy. Signal
                                    # cancellation, then wait a second bounded interval for
                                    # cooperative providers/parsers to return. If they do,
                                    # salvage the completed ElectricalDesignRevision before
                                    # starting any other action. This preserves safety (no
                                    # overlap with a still-running worker) without converting
                                    # a one- or two-second late completion into an INTERNAL
                                    # orchestration failure.
                                    post_cancel_join_seconds = _realization_post_cancel_join_seconds()
                                    worker_terminated = _cancel_and_wait_for_isolated_realization_worker(
                                        action_future,
                                        action_cancel_event,
                                        timeout_seconds=post_cancel_join_seconds,
                                    )
                                    action_timed_out = not worker_terminated
                                    if worker_terminated:
                                        print(
                                            "ELECTRICAL REALIZATION WORKER LATE_COMPLETE "
                                            f"action={action} deadline_overrun_seconds="
                                            f"{max(0.0, time.monotonic() - hard_action_deadline):.1f}"
                                        )
                                except Exception:
                                    # _advance_electrical_realization normally converts
                                    # bounded provider/deadline failures into diagnostics.
                                    # If an unexpected exception escapes, leave the future
                                    # completed so the normal result path below can classify
                                    # it instead of relabeling it as an outer timeout.
                                    pass
                                break
                            if not emitted_provider_event and now - last_heartbeat >= heartbeat_interval_seconds:
                                current_stage = current_realization_stage(
                                    electrical_design,
                                    realization_blockers,
                                )
                                heartbeat_action = next_realization_action(
                                    electrical_design,
                                    recovery_context,
                                    realization_blockers,
                                )
                                heartbeat_message = progress_message_for_action(
                                    heartbeat_action,
                                    electrical_design,
                                    realization_blockers,
                                    stage_name=_text(current_stage.get("stage")),
                                )
                                if heartbeat_action in {"resolve_primary_parts", "resolve_evidence"}:
                                    heartbeat_message = live_part_heartbeat_message(
                                        heartbeat_action,
                                        heartbeat_message,
                                    )
                                elif heartbeat_action == action and latest_live_action_message:
                                    heartbeat_message = latest_live_action_message
                                yield _packet(_progress(
                                    "electrical_realization_heartbeat",
                                    f"{heartbeat_message} · {int(round(recovery_context.elapsed_seconds))}s elapsed · {int(round(recovery_context.remaining_seconds))}s remaining",
                                    int(round(recovery_context.elapsed_seconds)),
                                    "active",
                                    **latest_live_part_progress,
                                ))
                                last_heartbeat = now
                            try:
                                action_future.result(timeout=0.5)
                            except FutureTimeoutError:
                                continue

                        if action_cancelled_by_user:
                            realization_diagnostics = {
                                "action": action,
                                "operation_performed": False,
                                "cancelled": True,
                                "internal_errors": [{
                                    "operation": action,
                                    "error_type": "GenerationCancelled",
                                    "message": "The schematic generation job was cancelled by the user.",
                                }],
                            }
                        elif action_timed_out:
                            # The worker's internal target locals are unavailable on
                            # timeout. Build diagnostics exclusively from the
                            # scheduler-owned work item so bounded exhaustion stays
                            # recoverable instead of raising an orchestration error.
                            realization_diagnostics = build_realization_action_timeout_diagnostics(
                                action, work_item
                            )
                            realization_diagnostics["before_revision_hash"] = before_revision_hash
                            realization_diagnostics["after_revision_hash"] = before_revision_hash
                            realization_diagnostics["checkpoint_promoted"] = False
                            realization_diagnostics["discard_reason"] = "bounded_action_timeout"
                            realization_diagnostics["noncooperative_worker"] = not action_future.done()
                            proof_tasks = {
                                _text(value) for value in _dict(work_item.get("proof_task_by_component")).values() if _text(value)
                            }
                            # Network-backed part/evidence actions run against an isolated
                            # architecture copy and a fresh provider instance for each outer
                            # action. If one of those workers ignores its cooperative deadline,
                            # its late result has no authority over the request's working copy.
                            # Quarantine it, record a scoped provider failure, and rotate to the
                            # next dependency island instead of turning a provider stall into an
                            # INTERNAL_REALIZATION_ERROR. This is safe for evidence actions too:
                            # any durable cache writes are monotonic/provenance-scoped, while the
                            # ElectricalDesignRevision itself is discarded.
                            quarantinable_network_worker = bool(
                                realization_diagnostics["noncooperative_worker"]
                                and action in {"resolve_primary_parts", "resolve_evidence"}
                                and proof_tasks
                            )
                            quarantinable_selection_worker = bool(
                                quarantinable_network_worker
                                and action == "resolve_primary_parts"
                                and proof_tasks.issubset({"SELECT_EXACT_PRODUCT", "SELECT_COMPATIBLE_REPLACEMENT"})
                            )
                            realization_diagnostics["quarantined_network_worker"] = quarantinable_network_worker
                            realization_diagnostics["quarantined_selection_worker"] = quarantinable_selection_worker
                            if quarantinable_network_worker:
                                timeout_error_type = (
                                    "HardSelectionWorkerTimeout"
                                    if action == "resolve_primary_parts"
                                    else "HardEvidenceWorkerTimeout"
                                )
                                realization_diagnostics["provider_failures"] = [
                                    {
                                        "operation": _text(_dict(work_item.get("proof_task_by_component")).get(component_id)) or action,
                                        "component_id": component_id,
                                        "provider_attempt": 1,
                                        "retry_exhausted": False,
                                        "error_type": timeout_error_type,
                                        "error": (
                                            "Isolated network worker exceeded its hard action deadline; "
                                            "late result quarantined and the scoped proof task will rotate."
                                        ),
                                    }
                                    for component_id in dict.fromkeys(
                                        _text(value) for value in _list(work_item.get("component_ids")) if _text(value)
                                    )
                                ]
                            print(
                                (
                                    "ELECTRICAL REALIZATION WORKER QUARANTINED "
                                    if quarantinable_network_worker
                                    else "ELECTRICAL REALIZATION WORKER DISCARDED "
                                )
                                + f"action={action} reason=bounded_action_timeout "
                                f"resolved={before_resolved_count} revision_hash={before_revision_hash[:12]} "
                                f"future_done={action_future.done()}"
                            )
                        else:
                            electrical_design, realization_diagnostics = action_future.result()
                            realization_diagnostics = dict(realization_diagnostics or {})
                            after_revision_hash = meaningful_revision_hash(electrical_design)
                            after_part_summary = _dict(electrical_design.get("part_resolution_summary"))
                            after_resolved_count = int(after_part_summary.get("resolved_component_count") or 0)
                            realization_diagnostics["input_signature"] = _text(
                                realization_diagnostics.get("input_signature") or work_item.get("input_signature")
                            )
                            realization_diagnostics["before_revision_hash"] = before_revision_hash
                            realization_diagnostics["after_revision_hash"] = after_revision_hash
                            realization_diagnostics["worker_completed"] = True
                            print(
                                "ELECTRICAL REALIZATION WORKER COMPLETE "
                                f"action={action} resolved={before_resolved_count}->{after_resolved_count} "
                                f"revision_hash={before_revision_hash[:12]}->{after_revision_hash[:12]}"
                            )
                            # Always adopt the worker's completed revision. A refresh may
                            # leave the coarse engineering hash unchanged while still
                            # advancing scheduler-authoritative readiness, durable source
                            # candidates, proof prerequisites, or compatibility/ERC state.
                            # Discarding such a revision can regress the next scheduler turn.
                            #
                            # We still distinguish *engineering progress* from a durable
                            # no-progress checkpoint: the latter is saved for monotonic state
                            # continuity but is never advertised/countable as successful
                            # engineering progress. Recovery-context state signatures remain
                            # authoritative for stall suppression.
                            _sync_electrical_design_into_architecture(architecture, electrical_design)
                            latest_checkpoint_meta = save_realization_checkpoint(
                                workspace_id=workspace_id,
                                request_id=request_id,
                                architecture=architecture,
                                electrical_design=electrical_design,
                            )
                            engineering_progress = (
                                after_revision_hash != before_revision_hash
                                or after_resolved_count != before_resolved_count
                            )
                            realization_diagnostics["checkpoint_promoted"] = bool(engineering_progress)
                            realization_diagnostics["checkpoint_saved"] = True
                            realization_diagnostics["no_engineering_progress"] = not engineering_progress
                            if engineering_progress:
                                print(
                                    "ELECTRICAL REALIZATION CHECKPOINT PROMOTED "
                                    f"action={action} resolved={before_resolved_count}->{after_resolved_count} "
                                    f"checkpoint={_text(latest_checkpoint_meta.get('checkpoint_id')) or '-'} "
                                    f"revision_hash={after_revision_hash[:12]}"
                                )
                            else:
                                print(
                                    "ELECTRICAL REALIZATION CHECKPOINT SAVED_NO_PROGRESS "
                                    f"action={action} resolved={before_resolved_count}->{after_resolved_count} "
                                    f"checkpoint={_text(latest_checkpoint_meta.get('checkpoint_id')) or '-'} "
                                    f"revision_hash={after_revision_hash[:12]}"
                                )
                    finally:
                        # Do not wait indefinitely for a wedged worker. Cooperative
                        # cancellation/deadline checks stop normal operations; a
                        # non-cooperative thread is isolated from authoritative
                        # request state and is allowed to unwind independently.
                        action_cancel_event.set() if (action_timed_out or action_cancelled_by_user) else None
                        action_executor.shutdown(wait=False, cancel_futures=True)
                        recovery_context.finish_action(action)

                    if action_cancelled_by_user:
                        yield _packet({"type": "final", "data": {
                            "status": "cancelled",
                            "generation_status": "partial",
                            "working_candidate": True,
                            "canonical": False,
                            "can_commit": False,
                            "schematic_plan": plan,
                            "message": "Schematic generation stopped. The last server-side Electrical Realization checkpoint was preserved.",
                            "blockers": realization_blockers,
                            "progress": schematic_progress_summary(electrical_design, blockers=realization_blockers, status="cancelled"),
                            "realization_checkpoint_id": _text(latest_checkpoint_meta.get("checkpoint_id")),
                            "architecture_fingerprint": architecture_fingerprint(architecture),
                        }})
                        return
                    while True:
                        try:
                            provider_event = provider_progress_events.get_nowait()
                        except queue.Empty:
                            break
                        provider_message = _text(provider_event.get("message")) or stage_message
                        latest_live_action_message = provider_message
                        live_counts = live_part_progress_from_event(provider_event)
                        if live_counts:
                            latest_live_part_progress = live_counts
                        yield _packet(_progress(
                            _text(provider_event.get("stage")) or stage_id,
                            provider_message,
                            int(round(recovery_context.elapsed_seconds)),
                            _text(provider_event.get("status")) or "active",
                            **live_counts,
                        ))
                    operation_performed = realization_diagnostics.get("operation_performed") is not False
                    recovery_context.record_action(
                        action,
                        performed=operation_performed,
                        diagnostics=realization_diagnostics,
                    )
                    for completed_stage in _list(realization_diagnostics.get("completed_stages")):
                        if not isinstance(completed_stage, Mapping):
                            continue
                        completed_stage_id = _text(completed_stage.get("stage_id"))
                        completed_stage_message = _text(completed_stage.get("message"))
                        if completed_stage_id and completed_stage_message:
                            yield _packet(_progress(
                                completed_stage_id,
                                completed_stage_message,
                                0,
                                "done",
                            ))
                    if operation_performed:
                        # Gate/validation work follows a real operation. A no-op
                        # observation must not trigger another unchanged
                        # readiness/ERC validation pass.
                        realization_ready, electrical_design, realization_blockers = _electrical_realization_gate(architecture)
                    recovery_context.record_state(
                        electrical_design,
                        realization_blockers,
                        action=action,
                        diagnostics=realization_diagnostics,
                        before_metrics=before_metrics,
                    )

                    # Stream the same stage's updated count before moving to the
                    # next stage so users see terminal states such as 4/4 or
                    # 47/47 rather than only the next stage's 0/N state.
                    stage_after = next(
                        (
                            item for item in realization_stage_snapshot(
                                electrical_design,
                                realization_blockers,
                            )
                            if _text(item.get("stage")) == active_stage_name
                        ),
                        active_stage_before,
                    )
                    yield _packet(_progress(
                        stage_id,
                        progress_message_for_action(
                            action,
                            electrical_design,
                            realization_blockers,
                            stage_name=active_stage_name,
                        ),
                        0,
                        "done" if _text(stage_after.get("status")) == "complete" else "active",
                    ))

                    yield _packet(_progress(
                        "electrical_realization_recheck",
                        "Re-checking electrical realization",
                        0,
                        "done" if realization_ready else "active",
                    ))

                    progressive_status = progressive_schematic_status(
                        electrical_design,
                        has_renderable_projection=True,
                    )
                    progress_summary = schematic_progress_summary(
                        electrical_design,
                        blockers=realization_blockers,
                        status=progressive_status,
                    )
                    progress_summary["realization_stages"] = realization_stage_snapshot(
                        electrical_design,
                        realization_blockers,
                    )
                    progress_summary["active_realization_stage"] = current_realization_stage(
                        electrical_design,
                        realization_blockers,
                    )
                    progress_summary["realization_stages"] = realization_stage_snapshot(
                        electrical_design,
                        realization_blockers,
                    )
                    progress_summary["active_realization_stage"] = current_realization_stage(
                        electrical_design,
                        realization_blockers,
                    )
                    recovery_stop = termination_for_context(
                        electrical_design,
                        realization_blockers,
                        recovery_context,
                    )
                    if (
                        realization_diagnostics.get("noncooperative_worker") is True
                        and realization_diagnostics.get("quarantined_network_worker") is not True
                    ):
                        # A worker that is still alive after its action-local unwind
                        # remains a safety stop. If the request-global envelope is
                        # already exhausted, however, this is bounded recovery
                        # exhaustion rather than an orchestration-classification
                        # failure. Do not tell the user the orchestrator failed when
                        # the actual terminal condition is the advertised 600 s cap.
                        if recovery_context.remaining_seconds <= 0.0:
                            recovery_context.stop_category = AUTOMATIC_RECOVERY_EXHAUSTED
                            recovery_context.stop_reason = "global_wall_clock_budget_exhausted_with_unresolved_parts"
                            recovery_stop = (AUTOMATIC_RECOVERY_EXHAUSTED, recovery_context.stop_reason)
                        else:
                            recovery_context.stop_category = INTERNAL_REALIZATION_ERROR
                            recovery_context.stop_reason = "noncooperative_action_worker_after_deadline"
                            recovery_stop = (INTERNAL_REALIZATION_ERROR, recovery_context.stop_reason)
                    elif realization_diagnostics.get("quarantined_network_worker") is True:
                        # Selection/evidence network work is isolated per action. A late
                        # result is discarded from request state, while timeout diagnostics
                        # remain scoped to the exact component/proof task so the scheduler
                        # can rotate and eventually escalate only that island to external
                        # evidence wait after bounded no-progress attempts.
                        recovery_stop = termination_for_context(
                            electrical_design, realization_blockers, recovery_context
                        )
                    progress_summary["maverick_continuing_automatically"] = bool(
                        not realization_ready and recovery_stop is None
                    )
                    progress_summary["recovery"] = recovery_context.to_dict(
                        electrical_design, realization_blockers
                    )
                    plan["diagnostics"] = {
                        **_dict(plan.get("diagnostics")),
                        "electrical_realization_attempt": realization_diagnostics,
                        "electrical_realization_recovery": recovery_context.to_dict(
                            electrical_design, realization_blockers
                        ),
                        "electrical_realization_revision_id": _text(electrical_design.get("electrical_design_revision_id")),
                        "part_resolution_status": _text(electrical_design.get("part_resolution_status")),
                        "terminal_resolution_status": _text(electrical_design.get("terminal_resolution_status")),
                        "support_synthesis_status": _text(electrical_design.get("support_synthesis_status")),
                        "semantic_netlist_status": _text(electrical_design.get("semantic_netlist_status")),
                        "erc_status": _text(electrical_design.get("erc_status")),
                    }
                    iteration_message = (
                        "Electrical realization release gates now pass; the working candidate is ready for canonical physical-net compilation."
                        if realization_ready
                        else f"Electrical realization iteration {recovery_context.iteration_count} completed. The best working schematic candidate remains visible while Maverick continues bounded recovery."
                    )
                    yield _packet({
                        "type": "candidate",
                        "data": {
                            **candidate_stream_payload(
                                plan,
                                electrical_design,
                                blockers=realization_blockers,
                                status=progressive_status,
                                message=iteration_message,
                                compiled_architecture=architecture,
                            ),
                            "realization_checkpoint_id": _text(latest_checkpoint_meta.get("checkpoint_id")),
                            "architecture_fingerprint": architecture_fingerprint(architecture),
                            "architecture_blockers": [],
                            "architecture_change_proposals": [],
                            "source_architecture_authority": conversion_authority,
                            "draft_from_working_architecture": working_draft,
                        "preview_only": True,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                            "progress": progress_summary,
                            "electrical_realization_recovery": recovery_context.to_dict(
                                electrical_design, realization_blockers
                            ),
                        },
                    })

                if realization_ready:
                    recovery_context.stop_category = COMPLETE_REVIEWABLE
                    recovery_context.stop_reason = "all_release_gates_passed"
                    yield _packet(_progress(
                        "electrical_realization",
                        "Electrical realization complete",
                        0,
                        "done",
                    ))
                    yield _packet(_progress(
                        "complete_reviewable",
                        "Complete reviewable schematic",
                        0,
                        "done",
                    ))
                else:
                    if recovery_stop is None:
                        recovery_stop = (
                            INTERNAL_REALIZATION_ERROR,
                            "recovery_loop_exited_without_terminal_reason",
                        )
                    recovery_context.stop_category, recovery_context.stop_reason = recovery_stop
                    progressive_status = progressive_schematic_status(
                        electrical_design,
                        has_renderable_projection=True,
                    )
                    progress_summary = schematic_progress_summary(
                        electrical_design,
                        blockers=realization_blockers,
                        status=progressive_status,
                    )
                    progress_summary["maverick_continuing_automatically"] = False
                    progress_summary["automatic_realization_stalled"] = True
                    recovery_snapshot = recovery_context.to_dict(
                        electrical_design, realization_blockers
                    )
                    progress_summary["recovery"] = recovery_snapshot
                    plan["diagnostics"] = {
                        **_dict(plan.get("diagnostics")),
                        "electrical_realization_attempt": realization_diagnostics,
                        "electrical_realization_recovery": recovery_snapshot,
                    }
                    stop_category, stop_reason = recovery_stop
                    print(
                        "ELECTRICAL REALIZATION STOP "
                        f"category={stop_category} reason={stop_reason} "
                        f"operations={recovery_context.operation_count}/{recovery_context.max_global_operations} "
                        f"elapsed={recovery_context.elapsed_seconds:.1f}/{recovery_context.max_elapsed_seconds:.1f}s "
                        f"budget_usage={recovery_context.budget_usage()}"
                    )
                    if stop_category == WAITING_FOR_USER_DECISION:
                        stop_message = "Automatic Electrical Realization stopped because a genuine engineering decision is required."
                    elif stop_category == WAITING_FOR_EXTERNAL_EVIDENCE:
                        stop_message = "Automatic Electrical Realization exhausted bounded evidence/provider attempts; required external evidence remains unavailable."
                    elif stop_category == INTERNAL_REALIZATION_ERROR:
                        stop_message = "Electrical Realization could not safely continue because its orchestration failed to execute or classify the required recovery operation."
                    else:
                        stop_message = "Automatic Electrical Realization exhausted its bounded recovery budget after real recovery operations without closing the remaining actionable roots."
                    yield _packet({
                        "type": "final",
                        "data": {
                            "status": progressive_status,
                            "generation_status": "partial",
                            "working_candidate": True,
                            "canonical": False,
                            "can_commit": False,
                            "schematic_plan": plan,
                            "message": f"Automatic electrical realization did not converge. {stop_message} The best working candidate remains visible and the previous canonical schematic is preserved.",
                            "blockers": realization_blockers,
                            "root_blockers": schematic_root_blockers(electrical_design, findings=realization_blockers),
                            "release_blockers": schematic_release_blockers(electrical_design, findings=realization_blockers),
                            "verification_blockers": schematic_verification_blockers(electrical_design, findings=realization_blockers),
                            "architecture_blockers": [],
                            "architecture_change_proposals": [],
                            "progress": progress_summary,
                            "electrical_realization": {
                                "revision_id": _text(electrical_design.get("electrical_design_revision_id")),
                                "parts_ready": electrical_design.get("parts_ready") is True,
                                "schematic_parts_ready": electrical_design.get("schematic_parts_ready") is True,
                                "part_resolution_status": _text(electrical_design.get("part_resolution_status")),
                                "terminal_resolution_status": _text(electrical_design.get("terminal_resolution_status") or "terminals_unresolved"),
                                "support_synthesis_status": _text(electrical_design.get("support_synthesis_status")),
                                "semantic_netlist_status": _text(electrical_design.get("semantic_netlist_status")),
                                "wiring_ready": electrical_design.get("wiring_ready") is True,
                                "erc_status": _text(electrical_design.get("erc_status")),
                                "complete_reviewable": electrical_design.get("complete_reviewable") is True,
                                "deterministic_gates": deepcopy(_list(electrical_design.get("deterministic_gates"))),
                                "part_resolution_summary": deepcopy(_dict(electrical_design.get("part_resolution_summary"))),
                                "terminal_resolution_summary": deepcopy(_dict(electrical_design.get("terminal_resolution_summary"))),
                                "support_synthesis_summary": deepcopy(_dict(electrical_design.get("support_synthesis_summary"))),
                                "semantic_netlist_summary": deepcopy(_dict(electrical_design.get("semantic_netlist_summary"))),
                            },
                            "electrical_realization_recovery": recovery_snapshot,
                            "realization_checkpoint_id": _text(latest_checkpoint_meta.get("checkpoint_id")),
                            "architecture_fingerprint": architecture_fingerprint(architecture),
                            "automatic_stop": {
                                "category": stop_category,
                                "reason": stop_reason,
                                "actual_actions_attempted": recovery_snapshot.get("actual_actions_attempted", []),
                                "remaining_actionable_root_causes": recovery_snapshot.get("remaining_actionable_root_causes", []),
                                "provider_exhaustion": recovery_snapshot.get("provider_exhaustion", {}),
                                "unresolved_failure_classifications": recovery_snapshot.get("unresolved_failure_classifications", []),
                                "repeat_evidence": recovery_snapshot.get("repeat_evidence", {}),
                                "retry_metadata": recovery_snapshot.get("retry_metadata", {}),
                            },
                            "diagnostics": _dict(plan.get("diagnostics")),
                            "source_architecture_authority": conversion_authority,
                            "draft_from_working_architecture": working_draft,
                        "preview_only": True,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                        },
                    })
                    return

            inspect_message = (
                "Inspecting the working architecture and its blocker ledger"
                if working_draft
                else "Inspecting system-model components, pins, and power paths"
            )
            yield _packet(_progress("inspect_architecture", inspect_message, 0, "active"))
            generation_mode = _text(os.getenv("SCHEMATIC_GENERATION_MODE", "compiler")).lower()
            if generation_mode not in {"legacy_ai", "ai_first"}:
                from schematic_compiler import compile_architecture_schematic, compiler_issues, review_compiled_schematic

                user_request = _text(payload.get("user_request"))
                yield _packet(_progress("compile_power_domains", "Projecting canonical SemanticNet connectivity in dependency order", 0, "active"))
                if compiler_invocation_count:
                    raise RuntimeError("Production schematic compiler was scheduled more than once for the same final candidate.")
                compiler_invocation_count += 1
                if recovery_context is not None:
                    recovery_context.begin_action("compile_schematic")
                try:
                    plan = compile_architecture_schematic(architecture, user_request)
                finally:
                    if recovery_context is not None:
                        recovery_context.finish_action("compile_schematic")
                compiled_architecture = _dict(plan.get("compiled_architecture")) or architecture
                initial_critical_issues = compiler_issues(plan, compiled_architecture)
                review_enabled = str(os.getenv("SCHEMATIC_COMPILER_INDEPENDENT_REVIEW", "false")).strip().lower() in {"1", "true", "yes", "on"}
                preliminary_status = "electrically_blocked" if initial_critical_issues else "reviewing"
                preliminary_candidate = candidate_stream_payload(
                    plan,
                    electrical_design,
                    blockers=initial_critical_issues,
                    status=preliminary_status,
                    message="Semantic-netlist projection is renderable. Maverick is validating the working candidate before canonical release.",
                    compiled_architecture=compiled_architecture,
                )
                preliminary_candidate.update({
                    "architecture_blockers": [],
                    "architecture_change_proposals": [],
                    "source_architecture_authority": conversion_authority,
                    "draft_from_working_architecture": working_draft,
                        "preview_only": True,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                })
                yield _packet({"type": "candidate", "data": preliminary_candidate})
                if review_enabled:
                    yield _packet(_progress("independent_review", "Launching a fresh zero-memory schematic reviewer", 0, "active"))
                    try:
                        plan, compiler_review = review_compiled_schematic(
                            plan,
                            compiled_architecture,
                            user_requirements=user_request or _text(architecture.get("summary")),
                            max_cycles=int(os.getenv("SCHEMATIC_COMPILER_REVIEW_MAX_CYCLES", "1")),
                        )
                    except Exception as review_error:
                        log_backend_exception("Compiled schematic independent review", review_error)
                        compiler_review = {
                            "status": "review_failed",
                            "verdict": "architecture_change_required",
                            "approved": False,
                            "zero_memory_reviewer": True,
                            "fresh_context_per_cycle": True,
                            "cycles": [],
                            "reviewer_summary": "The deterministic circuit compiled successfully, but the optional independent review request failed. The compiled result remains available for inspection.",
                            "pending_architecture_proposal": None,
                            "remaining_issues": initial_critical_issues,
                        }
                        plan["compiler_review"] = compiler_review
                else:
                    compiler_review = {
                        "status": "deterministic_complete" if not initial_critical_issues else "deterministic_review_required",
                        "verdict": "pass" if not initial_critical_issues else "architecture_change_required",
                        "approved": not initial_critical_issues,
                        "zero_memory_reviewer": False,
                        "fresh_context_per_cycle": False,
                        "cycles": [],
                        "reviewer_summary": "Initial schematic released from deterministic compilation. Optional semantic review can be run from the audit panel.",
                        "pending_architecture_proposal": None,
                        "remaining_issues": initial_critical_issues,
                        "deferred": True,
                    }
                    plan["compiler_review"] = compiler_review

                critical_issues = compiler_issues(plan, compiled_architecture)
                diagnostics = _dict(plan.get("diagnostics"))
                diagnostics["compiler_invocation_count"] = compiler_invocation_count
                diagnostics["compiler_review"] = compiler_review
                diagnostics["repair_attempted"] = bool(any(_list(item.get("applied_operations")) for item in _list(compiler_review.get("cycles")) if isinstance(item, Mapping)))
                plan["diagnostics"] = diagnostics
                architecture_blockers = architecture_blockers_for_schematic(compiled_architecture)
                deterministic_proposals = _derive_architecture_change_proposals(compiled_architecture, critical_issues, architecture_blockers)
                review_proposal = _dict(compiler_review.get("pending_architecture_proposal"))
                if review_proposal:
                    affected = [_text(value) for value in _list(review_proposal.get("affected_component_ids")) if _text(value)]
                    deterministic_proposals.insert(0, {
                        "id": _safe_id(review_proposal.get("id") or "compiler_review_architecture_change"),
                        "title": _text(review_proposal.get("title")) or "Architecture clarification required",
                        "summary": _text(review_proposal.get("summary")) or _text(compiler_review.get("reviewer_summary")),
                        "rationale": _text(review_proposal.get("rationale")) or "The independent schematic reviewer found a blocker that cannot be repaired without changing the source architecture.",
                        "affected_component_ids": affected,
                        "suggested_changes": deepcopy(_list(review_proposal.get("suggested_changes"))),
                        "blocker_codes": ["SCHEMATIC_COMPILER_REVIEW"],
                        "user_decision_required": True,
                    })
                proposals_by_id: Dict[str, Dict[str, Any]] = {}
                for proposal in deterministic_proposals:
                    if not isinstance(proposal, Mapping):
                        continue
                    proposal_id = _safe_id(proposal.get("id")) or f"architecture_change_{len(proposals_by_id) + 1}"
                    proposals_by_id[proposal_id] = {**dict(proposal), "id": proposal_id}
                architecture_change_proposals = list(proposals_by_id.values())[:8]
                plan["architecture_change_proposals"] = architecture_change_proposals

                has_useful_plan = bool(_list(plan.get("parts"))) and bool(_list(plan.get("nets")))
                review_approved = bool(compiler_review.get("approved"))
                needs_review = bool(critical_issues or architecture_blockers or architecture_change_proposals or working_draft)
                can_commit = bool(
                    has_useful_plan
                    and not working_draft
                    and review_approved
                    and not needs_review
                    and deterministic_release_ready(electrical_design)
                )
                status = (
                    "complete_reviewable"
                    if can_commit
                    else "electrically_blocked"
                    if (critical_issues or architecture_blockers or architecture_change_proposals or not review_approved)
                    else progressive_schematic_status(electrical_design, has_renderable_projection=has_useful_plan)
                )
                plan["generation_status"] = "complete" if can_commit else "partial"
                plan["schematic_status"] = status
                plan["source_architecture_authority"] = conversion_authority
                if can_commit:
                    message = (
                        f"Projected a canonical schematic with {len(_list(plan.get('parts')))} parts and "
                        f"{len(_list(plan.get('nets')))} Electrical Realization semantic nets."
                    )
                elif working_draft:
                    message = (
                        f"Converted the working architecture into an editable grounded draft with {len(_list(plan.get('parts')))} parts and "
                        f"{len(_list(plan.get('nets')))} electrical nets. Architecture-dependent blockers remain attached for review, but they did not prevent conversion."
                    )
                else:
                    message = (
                        f"Compiled the safe grounded portion with {len(_list(plan.get('parts')))} parts and {len(_list(plan.get('nets')))} electrical nets. "
                        "Deterministic validation left unresolved architecture-dependent blockers for approval or clarification."
                    )
                progress_summary = schematic_progress_summary(
                    electrical_design,
                    blockers=[*critical_issues, *architecture_blockers],
                    status=status,
                )
                progress_summary["realization_stages"] = realization_stage_snapshot(
                    electrical_design,
                    [*critical_issues, *architecture_blockers],
                )
                progress_summary["active_realization_stage"] = current_realization_stage(
                    electrical_design,
                    [*critical_issues, *architecture_blockers],
                )
                progress_summary["maverick_continuing_automatically"] = False
                generation_receipt = build_generation_receipt(
                    architecture_revision_id=compiled_architecture.get("architecture_revision_id") or compiled_architecture.get("system_revision_id") or architecture.get("architecture_revision_id") or architecture.get("system_revision_id") or compiled_architecture.get("architecture_revision") or architecture.get("architecture_revision"),
                    electrical_design=electrical_design,
                    review_status=_text(compiler_review.get("status")),
                    release_status="canonical_ready" if can_commit else "working_candidate",
                )
                yield _packet(_progress("plan_ready", "Working schematic candidate is ready for geometry-only layout and round-trip review", 0))
                yield _packet({
                    "type": "final",
                    "data": {
                        "status": status,
                        "generation_status": "complete" if can_commit else "partial",
                        "working_candidate": not can_commit,
                        "canonical": can_commit,
                        "can_commit": can_commit,
                        "schematic_plan": plan if has_useful_plan else None,
                        "message": message,
                        "blockers": critical_issues,
                        "architecture_blockers": architecture_blockers,
                        "architecture_change_proposals": architecture_change_proposals,
                        "progress": progress_summary,
                        "diagnostics": {**diagnostics, "source_architecture_authority": conversion_authority},
                        "source_architecture_authority": conversion_authority,
                        "draft_from_working_architecture": working_draft,
                        "preview_only": working_draft or not can_commit,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                        "compiler_review": compiler_review,
                        "generation_receipt": generation_receipt,
                        "compiled_architecture": compiled_architecture,
                    },
                })
                return

            yield _packet(_progress("build_context", "Building a focused electrical dependency context", 0))
            yield _packet(_progress("reason_topology", "Reasoning about circuit topology and shared nets", 0, "active"))
            raw = call_llm_json(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=build_schematic_generation_prompt(architecture, _text(payload.get("user_request"))),
                temperature=0.0,
                max_tokens=int(os.getenv("SCHEMATIC_GENERATION_MAX_TOKENS", "14000")),
                purpose="schematic_generation",
            )
            yield _packet(_progress("normalize_plan", "Grounding every part and pin against the architecture", 0, "active"))
            plan = normalize_schematic_plan(raw, architecture)
            repair_issues = _repair_plan_issues(plan)
            initial_status = "electrically_blocked" if repair_issues else "reviewing"
            initial_candidate = candidate_stream_payload(
                plan, electrical_design, blockers=repair_issues, status=initial_status,
                message="Initial grounded schematic candidate is visible while Maverick validates and repairs it.",
                compiled_architecture=architecture,
            )
            initial_candidate.update({
                "architecture_blockers": [],
                "architecture_change_proposals": [],
                "source_architecture_authority": conversion_authority,
                "draft_from_working_architecture": working_draft,
                        "preview_only": working_draft or not can_commit,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
            })
            yield _packet({"type": "candidate", "data": initial_candidate})
            best_plan = plan
            best_repair_issues = repair_issues
            max_repairs = max(1, min(5, int(os.getenv("SCHEMATIC_GENERATION_MAX_REPAIR_PASSES", "3"))))
            repair_history: List[Dict[str, Any]] = []
            for repair_index in range(max_repairs):
                if not repair_issues:
                    break
                yield _packet(_progress(
                    f"repair_plan_{repair_index + 1}",
                    f"Reviewing and repairing {len(repair_issues)} remaining circuit-completeness issue(s) (pass {repair_index + 1}/{max_repairs})",
                    0,
                    "active",
                ))
                repaired_raw = call_llm_json(
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt=build_schematic_repair_prompt(
                        architecture,
                        _text(payload.get("user_request")),
                        plan,
                        repair_issues,
                    ),
                    temperature=0.0,
                    max_tokens=int(os.getenv("SCHEMATIC_GENERATION_REPAIR_MAX_TOKENS", "16000")),
                    purpose=f"schematic_generation_repair_{repair_index + 1}",
                )
                candidate = normalize_schematic_plan(repaired_raw, architecture)
                candidate_repair_issues = _repair_plan_issues(candidate)
                candidate_status = "electrically_blocked" if candidate_repair_issues else "reviewing"
                streamed_candidate = candidate_stream_payload(
                    candidate, electrical_design, blockers=candidate_repair_issues, status=candidate_status,
                    message=f"Working candidate updated after bounded repair pass {repair_index + 1}.",
                    compiled_architecture=architecture,
                )
                streamed_candidate.update({
                    "architecture_blockers": [],
                    "architecture_change_proposals": [],
                    "source_architecture_authority": conversion_authority,
                    "draft_from_working_architecture": working_draft,
                        "preview_only": working_draft or not can_commit,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                })
                yield _packet({"type": "candidate", "data": streamed_candidate})
                repair_history.append({
                    "pass": repair_index + 1,
                    "before_issue_count": len(repair_issues),
                    "after_issue_count": len(candidate_repair_issues),
                    "net_count": len(_list(candidate.get("nets"))),
                    "dropped_endpoint_count": len(_list(_dict(candidate.get("diagnostics")).get("dropped_endpoints"))),
                    "dropped_net_count": len(_list(_dict(candidate.get("diagnostics")).get("dropped_nets"))),
                    "motor_output_net_count": sum(1 for net in _list(candidate.get("nets")) if isinstance(net, Mapping) and _text(net.get("net_class")).upper() == "MOTOR_OUTPUT"),
                    "score": list(_plan_score(candidate, candidate_repair_issues)),
                    "generation_status": _text(candidate.get("generation_status")),
                })
                if _plan_score(candidate, candidate_repair_issues) >= _plan_score(best_plan, best_repair_issues):
                    best_plan, best_repair_issues = candidate, candidate_repair_issues
                plan, repair_issues = candidate, candidate_repair_issues
                if len(candidate_repair_issues) >= repair_history[-1]["before_issue_count"] and repair_index >= 1:
                    # The model has converged. Keep the best grounded candidate rather
                    # than spending more calls repeating the same incomplete topology.
                    break
            plan = best_plan
            plan["source_architecture_authority"] = conversion_authority
            critical_issues = _semantic_plan_issues(plan)
            repaired_diagnostics = _dict(plan.get("diagnostics"))
            if endpoint_repairs:
                repaired_diagnostics["recovered_architecture_components"] = endpoint_repairs
            repaired_diagnostics["repair_attempted"] = bool(repair_history)
            repaired_diagnostics["repair_history"] = repair_history
            plan["diagnostics"] = repaired_diagnostics
            if critical_issues:
                plan = _prune_floating_parts(plan, critical_issues)
            diagnostics = _dict(plan.get("diagnostics"))
            architecture_blockers = architecture_blockers_for_schematic(architecture)
            ai_proposals = _list(plan.get("architecture_change_proposals"))
            deterministic_proposals = _derive_architecture_change_proposals(architecture, critical_issues, architecture_blockers)
            proposals_by_id: Dict[str, Dict[str, Any]] = {}
            resolved_agent_proposals: List[Dict[str, Any]] = []
            for proposal in [*ai_proposals, *deterministic_proposals]:
                if isinstance(proposal, Mapping):
                    if proposal in ai_proposals and _proposal_is_resolved_by_plan(plan, proposal, critical_issues):
                        resolved_agent_proposals.append(dict(proposal))
                        continue
                    proposal_id = _safe_id(proposal.get("id")) or f"architecture_change_{len(proposals_by_id) + 1}"
                    proposals_by_id[proposal_id] = {**dict(proposal), "id": proposal_id}
            if resolved_agent_proposals:
                diagnostics["resolved_agent_proposals"] = resolved_agent_proposals
                plan["diagnostics"] = diagnostics
            merged_change_proposals = list(proposals_by_id.values())[:8]
            advisory_change_proposals = [
                proposal for proposal in merged_change_proposals
                if isinstance(proposal, Mapping) and _proposal_is_advisory(proposal)
            ]
            architecture_change_proposals = [
                proposal for proposal in merged_change_proposals
                if isinstance(proposal, Mapping) and not _proposal_is_advisory(proposal)
            ]
            plan["architecture_change_proposals"] = architecture_change_proposals
            _remove_resolved_component_absence_questions(plan)
            diagnostics = _dict(plan.get("diagnostics"))
            if advisory_change_proposals:
                diagnostics["nonblocking_agent_suggestions"] = advisory_change_proposals
                plan["diagnostics"] = diagnostics

            has_useful_plan = bool(_list(plan.get("parts"))) and bool(_list(plan.get("nets")))
            requested_status = _text(plan.get("generation_status")).lower()
            blocking_change_proposals = architecture_change_proposals
            needs_review = bool(critical_issues or architecture_blockers or blocking_change_proposals)
            can_commit = bool(
                has_useful_plan
                and not working_draft
                and not needs_review
                and deterministic_release_ready(electrical_design)
            )
            status = (
                "complete_reviewable"
                if can_commit
                else "electrically_blocked"
                if needs_review
                else progressive_schematic_status(electrical_design, has_renderable_projection=has_useful_plan)
            )
            plan["generation_status"] = "complete" if can_commit else "partial"
            plan["schematic_status"] = status
            if critical_issues:
                affected = sorted({
                    _text(issue.get("part_id") or issue.get("id"))
                    for issue in critical_issues
                    if _text(issue.get("part_id") or issue.get("id"))
                })
                detail = f" The incomplete architecture elements are: {', '.join(affected[:8])}." if affected else ""
                message = (
                    f"I generated the grounded portion of the schematic with {len(_list(plan.get('parts')))} parts and {len(_list(plan.get('nets')))} valid nets, "
                    "but I could not safely claim a complete circuit." + detail +
                    " The unresolved blockers and proposed architecture changes are listed below. Components that still had no grounded terminal path were omitted instead of being drawn as floating symbols."
                )
            else:
                message = (
                    f"Generated a grounded schematic plan with {len(_list(plan.get('parts')))} parts and "
                    f"{len(_list(plan.get('nets')))} electrical nets."
                )
            progress_summary = schematic_progress_summary(
                electrical_design, blockers=[*critical_issues, *architecture_blockers], status=status
            )
            progress_summary["realization_stages"] = realization_stage_snapshot(
                electrical_design,
                [*critical_issues, *architecture_blockers],
            )
            progress_summary["active_realization_stage"] = current_realization_stage(
                electrical_design,
                [*critical_issues, *architecture_blockers],
            )
            progress_summary["maverick_continuing_automatically"] = False
            generation_receipt = build_generation_receipt(
                architecture_revision_id=architecture.get("architecture_revision_id") or architecture.get("architecture_revision"),
                electrical_design=electrical_design,
                review_status="deterministic_generation",
                release_status="canonical_ready" if can_commit else "working_candidate",
            )
            yield _packet(_progress("support_networks", "Reviewing pull-ups, decoupling, protection, and unresolved assumptions", 0))
            yield _packet(_progress("plan_ready", "Working schematic candidate ready for layout and validation", 0))
            yield _packet({
                "type": "final",
                "data": {
                    "status": status,
                    "generation_status": "complete" if can_commit else "partial",
                    "working_candidate": not can_commit,
                    "canonical": can_commit,
                    "can_commit": can_commit,
                    "schematic_plan": plan if has_useful_plan else None,
                    "message": message,
                    "blockers": critical_issues,
                    "architecture_blockers": architecture_blockers,
                    "architecture_change_proposals": architecture_change_proposals,
                    "progress": progress_summary,
                    "diagnostics": {**diagnostics, "source_architecture_authority": conversion_authority},
                    "source_architecture_authority": conversion_authority,
                    "draft_from_working_architecture": working_draft,
                        "preview_only": working_draft or not can_commit,
                        "source_architecture_blockers": deepcopy(source_architecture_blockers),
                    "generation_receipt": generation_receipt,
                    "realization_checkpoint_id": _text(latest_checkpoint_meta.get("checkpoint_id")),
                    "architecture_fingerprint": architecture_fingerprint(architecture),
                },
            })
            if can_commit:
                clear_realization_checkpoint(workspace_id=workspace_id, architecture=architecture)
        except Exception as error:
            log_backend_exception("AI schematic generation", error)
            safe = frontend_safe_error(
                "The Schematic Agent stopped because of an internal realization error. "
                "The last saved electrical checkpoint was preserved when available.",
                "schematic_generation_internal_error",
            )
            yield _packet({
                "type": "error",
                "error": safe.get("error") or safe.get("message"),
                "code": safe.get("code") or "schematic_generation_internal_error",
                "recoverable": bool(_text(latest_checkpoint_meta.get("checkpoint_id"))),
                "realization_checkpoint_id": _text(latest_checkpoint_meta.get("checkpoint_id")),
            })
        finally:
            # A renderer/tab crash closes the stream without necessarily calling
            # the explicit cancel endpoint. Propagate that disconnect into any
            # cooperative realization/browser work before unregistering the job.
            generation_job.cancel_event.set()
            unregister_generation_job(request_id, generation_job)

    return Response(generate(), mimetype="application/x-ndjson")

"""Domain specialization and interface-mode normalization.

This pass runs after component/interface typing but before validators. It turns
physical-domain facts into canonical operating contracts so generic strings do
not accidentally create protocol obligations.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping

from .semantic_contracts import (
    classify_energy_source_contract,
    normalize_source_output_interfaces,
)


def _token(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _identity(component: Mapping[str, Any]) -> str:
    return _token(" ".join(
        str(component.get(key) or "")
        for key in (
            "id", "label", "name", "exact_part", "part_id", "type", "category",
            "normalized_category", "role", "description",
        )
    ))


def _connection_text(connection: Mapping[str, Any]) -> str:
    return _token(" ".join(
        str(connection.get(key) or "")
        for key in (
            "protocol", "label", "interface", "description", "wire", "from_pin",
            "to_pin", "source_pin", "target_pin", "source_signal_role",
            "target_signal_role", "signal_role", "signal_roles",
        )
    ))


def _verified_status(value: Any) -> bool:
    status = re.sub(r"[^a-z0-9]+", "_", _token(value)).strip("_")
    return status in {
        "verified", "document_supported", "datasheet_verified", "test_verified",
        "deterministically_checked", "simulation_verified",
    }


def _evidence_proves_full_duplex_uart(component: Mapping[str, Any]) -> bool:
    """Require evidence, not generic UART/TX/RX strings or a bare flag."""
    verified_roles: set[str] = set()
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping) or str(interface.get("protocol") or "") != "uart":
            continue
        source = _token(interface.get("source_of_truth") or interface.get("source"))
        verified = _verified_status(interface.get("verification_status") or interface.get("evidence_status"))
        verified = verified and source not in {"", "legacy_interface", "inferred", "model_inferred"}
        if not verified:
            for evidence in interface.get("evidence") or []:
                if isinstance(evidence, Mapping) and (
                    evidence.get("verified") is True or _verified_status(evidence.get("status"))
                ):
                    verified = True
                    break
        if verified:
            verified_roles.update(str(role).upper() for role in interface.get("signal_roles") or [])
            text = _token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "signal_role")))
            if re.search(r"\btxd?\b", text):
                verified_roles.add("TX")
            if re.search(r"\brxd?\b", text):
                verified_roles.add("RX")
    if {"TX", "RX"}.issubset(verified_roles):
        return True
    for evidence in component.get("evidence") or component.get("evidence_summaries") or []:
        if not isinstance(evidence, Mapping):
            continue
        text = _token(" ".join(str(value or "") for value in evidence.values()))
        if (
            (evidence.get("verified") is True or _verified_status(evidence.get("status")))
            and re.search(r"\bfull[ -]?duplex\b.*\buart\b|\buart\b.*\bfull[ -]?duplex\b", text)
        ):
            return True
    return False


def _is_analog_video_camera(component: Mapping[str, Any], incident: list[Mapping[str, Any]]) -> bool:
    identity = _identity(component)
    if not re.search(r"\bcamera\b", identity):
        return False
    if re.search(r"\b(?:mipi|csi(?:-?2)?|usb camera|ethernet camera|gige|dvp|parallel camera)\b", identity):
        return False
    analog_identity = bool(re.search(r"\b(?:analog|cvbs|composite|fpv camera|ntsc|pal)\b", identity))
    interface_text = _token(" ".join(
        str(interface.get(key) or "")
        for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping)
        for key in ("name", "pin", "protocol", "signal_role", "signal_roles")
    ))
    analog_interface = bool(re.search(
        r"\b(?:cvbs|composite|video out|video output|cam out|analog video)\b",
        interface_text,
    ))
    analog_edge = any(
        str(edge.get("protocol") or "") == "analog"
        or re.search(r"\b(?:cvbs|composite|video out|cam in|analog video)\b", _connection_text(edge))
        for edge in incident
    )
    return analog_identity or analog_interface or analog_edge


def _video_interface(interface: Mapping[str, Any]) -> bool:
    text = _token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "pin", "signal_role")))
    return bool(re.search(r"\b(?:cvbs|composite|video out|video output|cam out|camera out)\b", text))


def _control_interface(interface: Mapping[str, Any]) -> bool:
    text = _token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "pin", "signal_role", "protocol")))
    return bool(re.search(r"\b(?:menu|camera control|cam control|osd control|control|ctrl|uart|serial|txd?|rxd?)\b", text))


def _normalize_analog_camera(component: dict[str, Any], connections: list[dict[str, Any]]) -> None:
    component_id = str(component.get("id") or "")
    incident = [
        edge for edge in connections
        if component_id in {
            str(edge.get("source_component_id") or edge.get("from") or ""),
            str(edge.get("target_component_id") or edge.get("to") or ""),
        }
    ]
    if not _is_analog_video_camera(component, incident):
        return

    verified_uart = _evidence_proves_full_duplex_uart(component)
    component["domain_specialization"] = "analog_video_camera"
    component["analog_video_contract"] = {
        "primary_data_path": "VIDEO_OUT->downstream_video_input",
        "control_default": "dedicated_simplex_or_one_wire",
        "full_duplex_uart_verified": verified_uart,
        "contract_version": "1.0",
    }
    if verified_uart:
        component["uart_mode"] = "full_duplex"
        component["link_mode"] = "full_duplex"

    has_control = False
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, dict):
            continue
        if _video_interface(interface):
            interface["protocol"] = "analog"
            interface["interface_kind"] = "data"
            interface["kind"] = "data"
            interface["direction"] = "output"
            interface["signal_role"] = "ANALOG"
            interface["signal_roles"] = ["ANALOG"]
            interface["required_companion_interfaces"] = []
            continue
        if not verified_uart and _control_interface(interface):
            has_control = True
            interface["protocol"] = "camera_control"
            interface["interface_kind"] = "control"
            interface["kind"] = "control"
            interface["required_companion_interfaces"] = []
            interface["signal_role"] = "CONTROL"
            interface["signal_roles"] = ["CONTROL"]
            text = _token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "id")))
            if re.search(r"\b(?:menu|control|ctrl|rx|input)\b", text):
                interface["direction"] = "input"
            # Bare generated TX/RX/UART capability pins are not proof that the
            # camera uses them in the selected build. Keep them optional unless
            # they are explicitly a menu/control input.
            if not re.search(r"\b(?:menu|camera control|cam control|osd control|control|ctrl)\b", text):
                interface["optional"] = True
                interface["required"] = False
                interface["required_for_operation"] = False
                interface["selection_status"] = "supported_not_selected"

    for edge in incident:
        text = _connection_text(edge)
        source_id = str(edge.get("source_component_id") or edge.get("from") or "")
        source_pin = _token(edge.get("source_pin") or edge.get("from_pin"))
        target_pin = _token(edge.get("target_pin") or edge.get("to_pin"))
        video_path = bool(re.search(r"\b(?:cvbs|composite|video|cam in|cam_in|video out|video_out)\b", text))
        if video_path and (
            re.search(r"\b(?:video|cvbs|cam)\b", source_pin)
            or re.search(r"\b(?:video|cvbs|cam)\b", target_pin)
            or str(edge.get("protocol") or "") == "analog"
        ):
            edge["protocol"] = "analog"
            edge["classification"] = "signal"
            edge["connection_kind"] = "signal"
            edge["kind"] = "signal"
            edge["wire_kind"] = "data"
            edge["link_mode"] = "simplex_tx"
            edge["signal_role"] = "ANALOG"
            edge["signal_roles"] = ["ANALOG"]
            if source_id == component_id:
                edge["source_signal_role"] = "ANALOG"
            else:
                edge["target_signal_role"] = "ANALOG"
            continue
        if verified_uart:
            continue
        serialish = (
            str(edge.get("protocol") or "") in {"uart", "crsf", "crossfire", "crossfire_serial"}
            or bool(re.search(r"\b(?:uart|serial|camera control|cam control|menu control|txd?|rxd?)\b", text))
        )
        if serialish:
            has_control = True
            edge["protocol"] = "camera_control"
            edge["classification"] = "control"
            edge["connection_kind"] = "control"
            edge["kind"] = "control"
            edge["wire_kind"] = "data"
            edge["link_mode"] = "single_wire"
            edge["signal_role"] = "CONTROL"
            edge["signal_roles"] = ["CONTROL"]
            edge["source_signal_role"] = "CONTROL"
            edge["target_signal_role"] = "CONTROL"
            edge["bus_id"] = f"camera_control_{component_id}"
            if not str(edge.get("net_id") or "").strip() or re.search(
                r"\b(?:uart|crsf|crossfire|elrs)\b", _token(edge.get("net_id"))
            ):
                edge["net_id"] = f"camera_control_{component_id}_{edge.get('id') or 'link'}"

    if not verified_uart:
        active = component.get("active_protocols") or []
        if isinstance(active, str):
            active = [active]
        active = [value for value in active if _token(value) not in {"uart", "serial", "crsf", "crossfire"}]
        if any(_video_interface(interface) for interface in component.get("typed_interfaces") or []):
            active.append("analog")
        if has_control:
            active.append("camera_control")
            component["camera_control_mode"] = "single_wire_or_simplex"
        component["active_protocols"] = list(dict.fromkeys(active))
        component["uart_mode"] = "not_applicable"
        component["link_mode"] = "simplex" if has_control else component.get("link_mode") or ""


def _normalize_special_serial_roles(component: dict[str, Any]) -> None:
    identity = _identity(component)
    if re.search(r"\b(?:expresslrs|elrs|crsf receiver|crossfire receiver|rc receiver)\b", identity):
        # Receiver-side CRSF is a conventional crossed UART relationship.
        component["uart_mode"] = "full_duplex"
        component["link_mode"] = "full_duplex"
        component["serial_contract"] = "crossed_tx_rx"
        return
    if re.search(r"\b(?:smartaudio|smart audio|tramp)\b", identity) and re.search(
        r"\b(?:vtx|video transmitter|video tx)\b", identity
    ):
        if _evidence_proves_full_duplex_uart(component):
            component["uart_mode"] = "full_duplex"
            component["link_mode"] = "full_duplex"
            component["serial_contract"] = "verified_full_duplex_uart"
        else:
            component["uart_mode"] = "simplex_rx"
            component["link_mode"] = "simplex_rx"
            component["serial_contract"] = "controller_tx_to_control_input"


def normalize_architecture_domain_semantics(architecture: Mapping[str, Any]) -> dict[str, Any]:
    normalized = deepcopy(dict(architecture or {}))
    components = [deepcopy(dict(item)) for item in normalized.get("components") or [] if isinstance(item, Mapping)]
    connections = [deepcopy(dict(item)) for item in normalized.get("connections") or [] if isinstance(item, Mapping)]

    # Component-role normalization is completed by interface_semantics before
    # this function is called. Domain specialization then owns transport mode.
    for component in components:
        _normalize_special_serial_roles(component)
    for component in components:
        _normalize_analog_camera(component, connections)

    # Energy-source classification is deliberately last so role/domain repairs
    # and typed power interfaces are already stable when the contract is judged.
    for component in components:
        normalize_source_output_interfaces(component)
        component["energy_source_contract"] = classify_energy_source_contract(component)
        component["energy_source_role"] = component["energy_source_contract"]["source_kind"]
        component["is_operating_energy_source"] = bool(
            component["energy_source_contract"]["root_operating_source"]
        )
        component["is_downstream_power_source"] = bool(
            component["energy_source_contract"]["downstream_power_source"]
        )

    normalized["components"] = components
    normalized["connections"] = connections
    normalized["semantic_normalization_pipeline"] = [
        "component_role_normalization",
        "domain_specialization",
        "interface_mode_normalization",
        "energy_source_classification",
    ]
    return normalized


__all__ = ["normalize_architecture_domain_semantics"]

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ._utils import as_list, clean_id, stable_id, text, unique_strings


def _endpoint_intent(record: Mapping[str, Any], *, source: bool) -> dict:
    """Separate logical endpoint intent from optional physical realization hints.

    Legacy ``from_pin``/``to_pin`` fields are retained as compatibility hints,
    but absence of a physical terminal is explicitly valid at architecture time.
    """
    key = "source_endpoint" if source else "target_endpoint"
    endpoint = deepcopy(dict(record.get(key))) if isinstance(record.get(key), Mapping) else {}
    component_id = text(
        endpoint.get("component_id")
        or record.get("from_component_id" if source else "to_component_id")
        or record.get("from" if source else "to")
        or record.get("source" if source else "target")
    )
    logical_role = text(
        endpoint.get("logical_role")
        or record.get("source_signal_role" if source else "target_signal_role")
        or record.get("from_signal_role" if source else "to_signal_role")
        or record.get("source_role" if source else "target_role")
    )
    physical_terminal = text(
        endpoint.get("physical_terminal")
        or record.get("source_physical_terminal" if source else "target_physical_terminal")
        or record.get("source_pin" if source else "target_pin")
        or record.get("from_pin" if source else "to_pin")
    )
    raw_status = clean_id(
        endpoint.get("physical_terminal_status")
        or record.get("source_physical_terminal_status" if source else "target_physical_terminal_status"),
        "",
    )
    allowed_statuses = {
        "unresolved", "proposed", "document_supported",
        "deterministically_verified", "user_verified",
    }
    status = raw_status if raw_status in allowed_statuses else ("proposed" if physical_terminal else "unresolved")
    protocol = text(endpoint.get("protocol") or record.get("protocol") or record.get("bus") or record.get("interface"))
    direction = clean_id(endpoint.get("direction") or record.get("direction"), "bidirectional")
    voltage_domain = text(
        endpoint.get("voltage_domain")
        or record.get("source_voltage_domain" if source else "target_voltage_domain")
        or record.get("logic_voltage_domain")
        or record.get("voltage_domain")
    )
    evidence_id = text(
        endpoint.get("evidence_id")
        or record.get("source_evidence_id" if source else "target_evidence_id")
    )
    try:
        confidence = max(0.0, min(1.0, float(endpoint.get("confidence", record.get("confidence", 0.0)) or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "component_id": component_id,
        "logical_role": logical_role,
        "protocol": protocol,
        "direction": direction,
        "voltage_domain": voltage_domain,
        "physical_terminal": physical_terminal or None,
        "physical_terminal_status": status,
        "evidence_id": evidence_id,
        "confidence": confidence,
    }


def normalize_interface(item: Mapping[str, Any], index: int = 0, *, default_domain: str = "electrical") -> dict:
    record = deepcopy(dict(item))
    explicit_fields = set(record.get("_legacy_explicit_fields") or record.keys())
    source = text(record.get("from") or record.get("source") or record.get("source_component_id"))
    target = text(record.get("to") or record.get("target") or record.get("target_component_id"))
    interface_id = clean_id(record.get("id"), stable_id("interface", {"index": index, "from": source, "to": target, "label": record.get("label")}))
    domain = clean_id(record.get("domain"), default_domain)
    if domain in {"electronic", "electronics", "hardware"}:
        domain = "electrical"
    record.update({
        "id": interface_id,
        "domain": domain,
        "kind": clean_id(record.get("kind") or record.get("type") or record.get("wire_kind"), "interface"),
        "label": text(record.get("label") or record.get("wire_label") or record.get("net_name") or interface_id),
        "from_component_id": source,
        "to_component_id": target,
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "source_endpoint": _endpoint_intent(record, source=True),
        "target_endpoint": _endpoint_intent(record, source=False),
        "source_artifact": clean_id(record.get("source_artifact"), "electrical_architecture" if domain == "electrical" else "system_model"),
        "_legacy_explicit_fields": sorted(field for field in explicit_fields if not str(field).startswith("_")),
    })
    return record


def interfaces_from_architecture(architecture: Mapping[str, Any]) -> list[dict]:
    return [
        normalize_interface(item, index)
        for index, item in enumerate(as_list(architecture.get("connections")))
        if isinstance(item, Mapping)
    ]


def project_electrical_interfaces(interfaces: list[Mapping[str, Any]], electrical_component_ids: set[str]) -> list[dict]:
    output: list[dict] = []
    for interface in interfaces:
        domain = clean_id(interface.get("domain"), "electrical")
        source = text(interface.get("from_component_id") or interface.get("from") or interface.get("source"))
        target = text(interface.get("to_component_id") or interface.get("to") or interface.get("target"))
        if domain != "electrical" and not ({source, target} <= electrical_component_ids):
            continue
        projected = deepcopy(dict(interface))
        explicit_fields = set(projected.pop("_legacy_explicit_fields", []))
        projected.pop("source_artifact", None)
        projected.pop("from_component_id", None)
        projected.pop("to_component_id", None)
        for canonical_field in (
            "domain", "kind", "requirement_ids", "interface_type", "direction",
            "protocol", "rail_name", "nominal_voltage", "voltage_range",
            "current", "peak_current", "data_rate", "update_rate", "connector",
            "pin_mapping", "mechanical_constraint", "load", "thermal_limit",
            "status", "confidence", "provenance", "verification_obligation_ids",
            "evidence_ids", "source_endpoint", "target_endpoint",
        ):
            if canonical_field not in explicit_fields:
                projected.pop(canonical_field, None)
        if source:
            projected["from"] = source
        if target:
            projected["to"] = target
        output.append(projected)
    return output

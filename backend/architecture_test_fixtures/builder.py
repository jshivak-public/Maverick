"""Semantic test-fixture DSL for electronic architectures.

The helpers in this module deliberately describe electrical intent rather than
copying model response blobs.  They emit the permissive public architecture
shape accepted by :func:`architecture.electronic_engine.run_electronic_engine`
and include legacy aliases so the same fixture can exercise normalization.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any, Iterable


def stable_id(value: str) -> str:
    """Return a deterministic lowercase identifier suitable for fixture IDs."""

    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


@dataclass(frozen=True)
class InterfaceRef:
    component_id: str
    interface_id: str


class ArchitectureBuilder:
    """Small graph builder whose operations correspond to electrical facts."""

    def __init__(self, slug: str, title: str, domain: str) -> None:
        self.slug = stable_id(slug)
        self._components: list[dict[str, Any]] = []
        self._connections: list[dict[str, Any]] = []
        self._nets: dict[str, dict[str, Any]] = {}
        self._materials: list[dict[str, Any]] = []
        self._workflow_steps: list[dict[str, Any]] = []
        self._build_time_tests: list[dict[str, Any]] = []
        self._architecture: dict[str, Any] = {
            "id": self.slug,
            "title": title,
            "summary": f"Canonical semantic fixture for {title}.",
            "domain": domain,
            "difficulty": "Intermediate",
            "estimated_build_time": "fixture-only",
            "assumptions": [],
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": [],
        }

    @property
    def components(self) -> list[dict[str, Any]]:
        return self._components

    @property
    def connections(self) -> list[dict[str, Any]]:
        return self._connections

    def component(self, component_id: str) -> dict[str, Any]:
        component_id = stable_id(component_id)
        return next(item for item in self._components if item["id"] == component_id)

    def add_component(
        self,
        component_id: str,
        label: str,
        category: str,
        role: str,
        *,
        capabilities: Iterable[str] = (),
        layer: str = "compute",
        optional: bool = False,
        active: bool = True,
        passive: bool = False,
        support_only: bool = False,
        tool_only: bool = False,
        mechanical_only: bool = False,
        exact_part: str | None = None,
        voltage_v: float | None = None,
        logic_voltage_v: float | None = None,
        current_a: float | None = None,
        peak_current_a: float | None = None,
        continuous_rating_a: float | None = None,
        requires_positive: bool | None = None,
        requires_return: bool | None = None,
        self_powered: bool = False,
        uncertainties: Iterable[dict[str, Any]] = (),
        constraints: Iterable[dict[str, Any] | str] = (),
        metadata: dict[str, Any] | None = None,
    ) -> str:
        component_id = stable_id(component_id)
        if any(item["id"] == component_id for item in self._components):
            raise ValueError(f"duplicate component id: {component_id}")

        capabilities = list(dict.fromkeys(str(value) for value in capabilities))
        if passive and "passive" not in capabilities:
            capabilities.append("passive")
        if optional and "optional_addon" not in capabilities:
            capabilities.append("optional_addon")
        if support_only and "assembly_support" not in capabilities:
            capabilities.append("assembly_support")
        if tool_only and "bench_tool" not in capabilities:
            capabilities.append("bench_tool")
        if mechanical_only and "mechanical_structure" not in capabilities:
            capabilities.append("mechanical_structure")
        if self_powered and "self_powered" not in capabilities:
            capabilities.append("self_powered")

        consumes_power = "consumes_power" in capabilities
        provides_power = "provides_power" in capabilities
        if requires_positive is None:
            requires_positive = consumes_power and not self_powered
        if requires_return is None:
            requires_return = consumes_power and not self_powered

        part_id = f"part_{component_id}"
        voltage_domains: list[dict[str, Any]] = []
        if voltage_v is not None:
            voltage_domains.append({"id": f"{component_id}_power", "nominal_v": voltage_v, "kind": "power"})
        if logic_voltage_v is not None:
            voltage_domains.append({"id": f"{component_id}_logic", "nominal_v": logic_voltage_v, "kind": "logic"})

        component: dict[str, Any] = {
            "id": component_id,
            "part_id": part_id,
            "label": label,
            "name": label,
            "type": category,
            "category": category,
            "role": role,
            "electrical_role": role,
            "layer": layer,
            "optional": bool(optional),
            "required": not optional,
            "active": bool(active),
            "passive": bool(passive),
            "live": not (support_only or tool_only or mechanical_only),
            "support_only": bool(support_only),
            "tool_only": bool(tool_only),
            "mechanical_only": bool(mechanical_only),
            "self_powered": bool(self_powered),
            "capabilities": capabilities,
            "interfaces": [],
            "typed_interfaces": [],
            "pins": [],
            "power_requirements": {
                "requires_positive_supply": bool(requires_positive),
                "requires_return": bool(requires_return),
                "self_powered": bool(self_powered),
                "nominal_voltage_v": voltage_v,
                "continuous_current_a": current_a,
                "peak_current_a": peak_current_a,
            },
            "voltage_domains": voltage_domains,
            "current_requirements": {
                "continuous_a": current_a,
                "peak_a": peak_current_a,
            },
            "continuous_rating_a": continuous_rating_a,
            "verification_status": "verified" if exact_part else "unverified",
            "uncertainties": list(uncertainties),
            "uncertainty": list(uncertainties),
            "constraints": list(constraints),
            "fixture_metadata": dict(metadata or {}),
        }
        if voltage_v is not None:
            component["voltage"] = f"{voltage_v:g}V"
            component["nominal_voltage_v"] = voltage_v
        if exact_part:
            component["exact_part"] = exact_part

        self._components.append(component)
        self._materials.append({
            "id": part_id,
            "name": exact_part or label,
            "category": category,
            "quantity": 1,
            "required": not optional,
            "selected_status": "optional" if optional else "selected",
            "exact_part": exact_part or label,
            "why": role,
            "notes": "Generated by semantic architecture fixture DSL.",
            "verification_status": "verified" if exact_part else "unverified",
        })
        if provides_power and continuous_rating_a is not None:
            component["output_current_a"] = continuous_rating_a
        return component_id

    def add_interface(
        self,
        component_id: str,
        name: str,
        kind: str,
        direction: str,
        *,
        interface_id: str | None = None,
        protocol: str | None = None,
        required: bool = True,
        bus_id: str | None = None,
        net_id: str | None = None,
        voltage_domain: str | float | None = None,
        logic_level: str | float | None = None,
        current_role: str | None = None,
        signal_role: str | None = None,
        pin: str | None = None,
        companions: Iterable[str] = (),
        multiplicity: str = "one",
        metadata: dict[str, Any] | None = None,
    ) -> InterfaceRef:
        component = self.component(component_id)
        interface_id = stable_id(interface_id or f"{component['id']}_{name}")
        if any(item.get("id") == interface_id for item in component["typed_interfaces"]):
            return InterfaceRef(component["id"], interface_id)
        interface = {
            "id": interface_id,
            "component_id": component["id"],
            "name": name,
            "kind": kind,
            "protocol": protocol,
            "direction": direction,
            "required": bool(required),
            "bus_id": stable_id(bus_id) if bus_id else None,
            "net_id": stable_id(net_id) if net_id else None,
            "voltage_domain": voltage_domain,
            "logic_level": logic_level,
            "current_role": current_role,
            "signal_role": signal_role,
            "multiplicity": multiplicity,
            "required_companion_interfaces": list(companions),
            "confidence": 1.0,
            "source_of_truth": "regression_fixture",
            "verification_status": "verified",
            **dict(metadata or {}),
        }
        component["typed_interfaces"].append(interface)
        component["interfaces"].append(name)
        if pin and pin not in component["pins"]:
            component["pins"].append(pin)
        return InterfaceRef(component["id"], interface_id)

    def interface(self, component_id: str, signal_role: str) -> InterfaceRef:
        component = self.component(component_id)
        for interface in component["typed_interfaces"]:
            if interface.get("signal_role") == signal_role or interface.get("current_role") == signal_role:
                return InterfaceRef(component["id"], interface["id"])
        raise KeyError(f"{component_id} has no {signal_role} interface")

    def add_net(
        self,
        net_id: str,
        *,
        kind: str,
        protocol: str | None = None,
        voltage_v: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        net_id = stable_id(net_id)
        existing = self._nets.get(net_id)
        if existing:
            return net_id
        self._nets[net_id] = {
            "id": net_id,
            "name": net_id.upper(),
            "kind": kind,
            "protocol": protocol,
            "voltage_domain": voltage_v,
            "member_connection_ids": [],
            **dict(metadata or {}),
        }
        return net_id

    def connect(
        self,
        connection_id: str,
        source: InterfaceRef,
        target: InterfaceRef,
        *,
        kind: str,
        classification: str,
        net_id: str,
        protocol: str | None = None,
        bus_id: str | None = None,
        signal_role: str | None = None,
        source_pin: str | None = None,
        target_pin: str | None = None,
        optional: bool = False,
        direction: str = "source_to_target",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        connection_id = stable_id(connection_id)
        if any(item["id"] == connection_id for item in self._connections):
            raise ValueError(f"duplicate connection id: {connection_id}")
        net_id = self.add_net(net_id, kind=kind, protocol=protocol)
        wire_kind = "data" if kind in {"data", "signal", "control", "rf"} else kind
        if kind == "resource":
            wire_kind = "power"
        connection = {
            "id": connection_id,
            "from": source.component_id,
            "to": target.component_id,
            "source_component_id": source.component_id,
            "target_component_id": target.component_id,
            "source_interface_id": source.interface_id,
            "target_interface_id": target.interface_id,
            "from_interface_id": source.interface_id,
            "to_interface_id": target.interface_id,
            "source_pin": source_pin,
            "target_pin": target_pin,
            "from_pin": source_pin,
            "to_pin": target_pin,
            "net_id": net_id,
            "bus_id": stable_id(bus_id) if bus_id else None,
            "kind": kind,
            "connection_kind": kind,
            "protocol": protocol,
            "direction": direction,
            "wire_class": classification,
            "wire_kind": wire_kind,
            "classification": classification,
            "signal_role": signal_role,
            "label": str(signal_role or classification).upper(),
            "optional": bool(optional),
            "confidence": 1.0,
            "compatibility_status": "compatible",
            "assumptions": [],
            "repair_provenance": [],
            **dict(metadata or {}),
        }
        self._connections.append(connection)
        self._nets[net_id]["member_connection_ids"].append(connection_id)
        return connection_id

    def add_build_test(self, test_id: str, subject_id: str, description: str) -> None:
        test_id = stable_id(test_id)
        self._build_time_tests.append({
            "id": test_id,
            "subject_id": stable_id(subject_id),
            "description": description,
            "status": "pending_build_test",
            "evidence": [],
        })
        self._workflow_steps.append({
            "order": len(self._workflow_steps) + 1,
            "title": description,
            "goal": description,
            "description": description,
            "component_ids": [stable_id(subject_id)],
            "material_ids": [],
            "connections_to_make": [],
            "test": description,
            "test_status": "pending_build_test",
            "evidence": [],
        })

    def annotate(self, **values: Any) -> None:
        self._architecture.update(values)

    def build(self) -> dict[str, Any]:
        architecture = {
            **self._architecture,
            "materials": deepcopy(self._materials),
            "components": deepcopy(self._components),
            "connections": deepcopy(self._connections),
            "nets": deepcopy(list(self._nets.values())),
            "workflow_steps": deepcopy(self._workflow_steps),
            "build_time_tests": deepcopy(self._build_time_tests),
        }
        return architecture


def interface_by_id(architecture: dict[str, Any], interface_id: str) -> dict[str, Any] | None:
    for component in architecture.get("components", []):
        for interface in component.get("typed_interfaces", []):
            if interface.get("id") == interface_id:
                return interface
    return None


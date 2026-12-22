from __future__ import annotations

from copy import deepcopy

from architecture.electronic_engine import run_electronic_engine
from architecture.quality_gate import evaluate_candidate_quality
from test_ac_field_switching_canonical_closure import _candidate, _edge, _iface


def _irrigation_candidate():
    candidate = deepcopy(_candidate())
    architecture_components = candidate["components"]

    # Reproduce the model pattern from the user report: required protection is
    # present in the BOM but missing from the live component graph.
    architecture_components[:] = [item for item in architecture_components if item["id"] != "rain_tvs"]

    mcu = next(item for item in architecture_components if item["id"] == "wireless_mcu")
    mcu["typed_interfaces"].extend([
        _iface("mcu_adc_current", "ADC_CURRENT", "analog", "input", 3.3, "analog_input"),
        _iface("mcu_adc_soil", "ADC_SOIL", "analog", "input", 3.3, "analog_input"),
        _iface("mcu_buttons", "BUTTON_INPUTS", "control", "input", role="manual_controls"),
    ])

    current = next(item for item in architecture_components if item["id"] == "field_current_sensor")
    current_adc = next(item for item in current["typed_interfaces"] if item["id"] == "current_adc")
    current_adc.update({
        "interface_kind": "analog",
        "kind": "analog",
        "protocol": "analog",
        "direction": "output",
    })

    architecture_components.extend([
        {
            "id": "soil_input",
            "label": "Capacitive soil moisture probe",
            "type": "Sensor",
            "category": "Sensor",
            "voltage": "5 V supply, 0-3.0 V analog output",
            "capabilities": ["sensor", "consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": ["5V", "GND", "AOUT"],
            "typed_interfaces": [
                _iface("soil_5v", "5V", "power_input", "input", 5.0, "power_input"),
                _iface("soil_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("soil_aout", "AOUT", "analog", "output", 3.0, "analog_output"),
            ],
        },
        {
            "id": "manual_input",
            "label": "Manual buttons",
            "type": "User interface",
            "category": "Manual controls",
            # Deliberately reproduce the model's false powered-load metadata.
            "capabilities": ["consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": ["ZONE", "CANCEL", "COM"],
            "typed_interfaces": [
                _iface("manual_zone", "ZONE", "control", "passive", role="manual_contact"),
                _iface("manual_cancel", "CANCEL", "control", "passive", role="manual_contact"),
                _iface("manual_common", "COM", "ground", "passive", 0.0, "contact_common"),
            ],
        },
    ])

    candidate["connections"].extend([
        _edge("logic_to_soil", "logic_supply_5v", "soil_input", "5V", "5V", "5V_SOIL", "positive_power"),
        _edge("soil_return", "logic_supply_5v", "soil_input", "0V", "GND", "SOIL_RETURN", "ground"),
        _edge("manual_to_mcu", "manual_input", "wireless_mcu", "ZONE,CANCEL", "BUTTON_INPUTS", "MANUAL_BUTTON_CONTACTS", "control"),
        {
            **_edge("c_current_adc", "field_current_sensor", "wireless_mcu", "ADC", "ADC_CURRENT", "CURRENT_ADC", "signal"),
            "protocol": "analog",
            "compatibility_status": "incompatible",
            "source_interface_id": "current_adc",
            "target_interface_id": "mcu_adc_current",
        },
        {
            **_edge("c_soil_adc", "soil_input", "wireless_mcu", "AOUT", "ADC_SOIL", "SOIL_ADC", "signal"),
            "protocol": "analog",
            "compatibility_status": "incompatible",
            "source_interface_id": "soil_aout",
            "target_interface_id": "mcu_adc_soil",
        },
    ])

    candidate["materials"].append({
        "id": "zone_snubber",
        "name": "Eight-zone RC snubber network",
        "exact_part": "100 nF X2 capacitor plus 100 ohm resistor per zone",
        "category": "Protection",
        "required": True,
        "selected_status": "selected",
        "quantity": 8,
        "why": "Required across each switched irrigation solenoid output.",
        "notes": "Place one series RC network across each 24 VAC zone load.",
    })
    return candidate


def test_user_reported_irrigation_candidate_closes_common_false_blockers():
    result = run_electronic_engine(_irrigation_candidate())
    architecture = result["architecture"]
    blockers = architecture.get("structural_blockers") or []
    rules_by_subject = {
        (str(item.get("rule_id") or item.get("code") or ""), str(item.get("subject_id") or ""))
        for item in blockers
        if isinstance(item, dict)
    }

    assert ("POWER.MISSING_POSITIVE", "manual_input") not in rules_by_subject
    assert ("POWER.MISSING_RETURN", "manual_input") not in rules_by_subject
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "c_current_adc") not in rules_by_subject
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "c_soil_adc") not in rules_by_subject

    components = {item["id"]: item for item in architecture["components"]}
    assert "rain_tvs" in components
    assert "zone_snubber" in components
    assert {"passive", "protection"}.issubset(set(components["rain_tvs"].get("capabilities") or []))
    assert len([
        edge for edge in architecture["connections"]
        if "rain_tvs" in {edge.get("from"), edge.get("to")}
    ]) >= 2
    assert len([
        edge for edge in architecture["connections"]
        if "zone_snubber" in {edge.get("from"), edge.get("to")}
    ]) >= 2

    blocker_rules = {rule for rule, _subject in rules_by_subject}
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in blocker_rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in blocker_rules


def test_irrigation_closure_avoids_full_generation_retry_quality_failures():
    result = run_electronic_engine(_irrigation_candidate())
    quality = evaluate_candidate_quality(
        result["architecture"],
        user_prompt=(
            "Design a production-ready smart irrigation controller with eight independently switched "
            "24 VAC zones, Wi-Fi, soil moisture, rain sensing, manual controls, and overcurrent protection."
        ),
        issues=result.get("issues") or result["architecture"].get("structural_blockers") or [],
    )
    failure_codes = {item.get("code") for item in quality.get("failures") or []}
    assert "QUALITY.DRIVER_OUTPUT_MISSING" not in failure_codes


def _relay_recovery_candidate():
    candidate = deepcopy(_candidate())
    candidate["components"] = [
        component for component in candidate["components"]
        if component["id"] not in {"opto_bank", "triac_bank"}
    ]
    mcu = next(component for component in candidate["components"] if component["id"] == "wireless_mcu")
    mcu["typed_interfaces"].append(
        _iface("mcu_fail_off", "FAIL_OFF_GPIO", "control", "output", role="fail_off_command")
    )
    candidate["components"].extend([
        {
            "id": "relay_driver",
            "label": "Eight-channel isolated relay driver",
            "type": "Driver",
            "category": "Driver",
            "channel_count": 8,
            "voltage": "5 V logic; contacts rated for 24 VAC field loads",
            "capabilities": ["driver", "power_switching", "consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": ["VCC", "GND", "IN1..IN8", "COM1..COM8", "NO1..NO8"],
            "typed_interfaces": [
                _iface("relay_vcc", "VCC", "power_input", "input", 5.0, "power_input"),
                _iface("relay_gnd", "GND", "ground", "passive", 0.0, "ground_reference"),
                _iface("relay_inputs", "IN1..IN8", "control", "input", role="relay_control_input"),
                _iface("relay_com", "COM1..COM8", "power_input", "input", 24.0, "relay_contact_common"),
                _iface("relay_no", "NO1..NO8", "power_source", "output", 24.0, "relay_switched_output"),
            ],
        },
        {
            "id": "field_fuse",
            "label": "24 VAC field fuse",
            "type": "Protection",
            "category": "Protection",
            "capabilities": ["passive", "protection"],
            "pins": ["LINE", "LOAD"],
            "typed_interfaces": [
                _iface("fuse_line", "LINE", "power_input", "input", 24.0, "protected_line_input"),
                _iface("fuse_load", "LOAD", "power_source", "output", 24.0, "protected_line_output"),
            ],
        },
        {
            "id": "field_mov",
            "label": "24 VAC field MOV surge suppressor",
            "type": "Passive",
            "category": "Protection",
            "capabilities": ["passive", "protection"],
            "pins": ["T1", "T2"],
            "typed_interfaces": [
                _iface("mov_t1", "T1", "power_input", "passive", 24.0, "protected_net"),
                _iface("mov_t2", "T2", "ground", "passive", 0.0, "protected_return"),
            ],
        },
    ])
    candidate["connections"] = [
        edge for edge in candidate["connections"]
        if edge["id"] not in {"mcu_to_opto", "opto_to_triac"}
    ]
    candidate["connections"].extend([
        _edge("logic_to_relay", "logic_supply_5v", "relay_driver", "5V", "VCC", "5V_RELAY", "positive_power"),
        {
            **_edge("c_safety_actuation", "wireless_mcu", "relay_driver", "FAIL_OFF_GPIO", "IN1..IN8", "FAIL_OFF_COMMAND", "control"),
            "compatibility_status": "incompatible",
            "source_interface_id": "mcu_fail_off",
            "target_interface_id": "relay_inputs",
        },
        _edge("xf_to_fuse", "transformer_24vac", "field_fuse", "SEC_HOT", "LINE", "VAC_HOT", "ac_power"),
        {
            **_edge("c_mov_hot", "field_fuse", "field_mov", "LOAD", "T1", "VAC_HOT_FUSED", "ac_power"),
            "compatibility_status": "incompatible",
            "source_interface_id": "fuse_load",
            "target_interface_id": "mov_t1",
        },
        _edge("mov_common", "transformer_24vac", "field_mov", "SEC_COMMON", "T2", "VAC_COMMON", "ac_return"),
    ])
    for domain in candidate.get("power_domains") or []:
        if domain.get("id") == "field_24vac":
            domain["consumer_component_ids"] = ["relay_driver", "field_load_bank"]
    candidate["safety_functions"][0]["actuation_component_ids"] = ["relay_driver"]
    load = next(component for component in candidate["components"] if component["id"] == "field_load_bank")
    load["part_id"] = "mat_terminal"
    load["bom_part_id"] = "mat_terminal"
    candidate["materials"].append({
        "id": "mat_terminal",
        "name": "Field wiring terminal block",
        "exact_part": "One 9-position pluggable terminal block",
        "category": "Connector",
        "quantity": 1,
        "required": True,
        "selected_status": "selected",
        "why": "Connects field wiring.",
        "notes": "One installed connector block.",
    })
    return candidate


def test_recovery_relay_mov_and_fail_off_paths_close_deterministically():
    result = run_electronic_engine(_relay_recovery_candidate())
    architecture = result["architecture"]
    blockers = architecture.get("structural_blockers") or []
    blocker_pairs = {
        (str(item.get("rule_id") or item.get("code") or ""), str(item.get("subject_id") or ""))
        for item in blockers
        if isinstance(item, dict)
    }
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "c_mov_hot") not in blocker_pairs
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "c_safety_actuation") not in blocker_pairs
    assert not any(rule == "DRIVER.MISSING_OUTPUT" for rule, _subject in blocker_pairs)

    edges = architecture["connections"]
    assert any(
        edge.get("from") == "transformer_24vac"
        and edge.get("to") == "relay_driver"
        and "ac_line" in set(edge.get("power_conductors") or [])
        for edge in edges
    )
    assert any(
        edge.get("from") == "relay_driver"
        and edge.get("to") == "field_load_bank"
        and "ac_line" in set(edge.get("power_conductors") or [])
        for edge in edges
    )
    assert any(
        edge.get("from") == "transformer_24vac"
        and edge.get("to") == "field_load_bank"
        and "ac_return" in set(edge.get("power_conductors") or [])
        for edge in edges
    )
    load = next(component for component in architecture["components"] if component["id"] == "field_load_bank")
    assert load["part_id"] != "mat_terminal"
    load_material = next(material for material in architecture["materials"] if material["id"] == load["part_id"])
    assert int(load_material["quantity"]) == 8
    assert load_material["selected_status"] == "external"


def _reported_second_run_candidate():
    candidate = deepcopy(_candidate())
    components = candidate["components"]
    mcu = next(item for item in components if item["id"] == "wireless_mcu")
    mcu["label"] = "ESP32-C3 Wi-Fi controller"
    mcu["exact_part"] = "ESP32-C3 module; antenna variant to be verified"
    mcu["typed_interfaces"].append(
        _iface("controller_data_uart_4", "UART", "data", "bidirectional", role="uart")
    )

    triac = next(item for item in components if item["id"] == "triac_bank")
    triac["id"] = "zone_output"
    triac["label"] = "Eight optoisolated triac zone channels"
    for interface in triac["typed_interfaces"]:
        interface["component_id"] = "zone_output"
        interface["owner_component_id"] = "zone_output"
    load = next(item for item in components if item["id"] == "field_load_bank")
    load["id"] = "valves"
    load["label"] = "External irrigation valve solenoids"
    for interface in load["typed_interfaces"]:
        interface["component_id"] = "valves"
        interface["owner_component_id"] = "valves"

    # Update references inherited from the base candidate.
    for connection in candidate["connections"]:
        if connection.get("from") == "triac_bank":
            connection["from"] = connection["source_component_id"] = "zone_output"
        if connection.get("to") == "triac_bank":
            connection["to"] = connection["target_component_id"] = "zone_output"
        if connection.get("from") == "field_load_bank":
            connection["from"] = connection["source_component_id"] = "valves"
        if connection.get("to") == "field_load_bank":
            connection["to"] = connection["target_component_id"] = "valves"
    for domain in candidate.get("power_domains") or []:
        domain["consumer_component_ids"] = [
            "zone_output" if value == "triac_bank" else "valves" if value == "field_load_bank" else value
            for value in domain.get("consumer_component_ids") or []
        ]
    for safety in candidate.get("safety_functions") or []:
        safety["actuation_component_ids"] = [
            "zone_output" if value == "triac_bank" else value
            for value in safety.get("actuation_component_ids") or []
        ]

    components.extend([
        {
            "id": "wifi_antenna",
            "label": "Wi-Fi antenna",
            "exact_part": "2.4 GHz U.FL antenna",
            "type": "Antenna",
            "category": "RF",
            "capabilities": ["antenna", "passive"],
            "pins": ["U.FL"],
            "typed_interfaces": [
                _iface("wifi_antenna_unknown_u_fl_1", "U.FL", "unknown", "passive", role="rf_feed")
            ],
        },
        {
            "id": "field_terminal",
            "label": "WAGO 236-408, 8-position 5.0 mm PCB terminal block",
            "exact_part": "WAGO 236-408 terminal block",
            "type": "Component",
            "category": "Component",
            # Reproduce the bad model tag that previously made a passive
            # interconnect look like an isolated powered component.
            "capabilities": ["consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": ["1..8"],
            "typed_interfaces": [],
        },
    ])
    candidate["connections"].extend([
        {
            **_edge(
                "zone_to_valves", "zone_output", "valves", "AC_LINE", "ZONE1..ZONE8,COM",
                "ZONE1..ZONE8_AND_COM", "ac_power",
            ),
            "compatibility_status": "incompatible",
            "source_interface_id": "triac_line",
            "target_interface_id": "load_common",
            "power_conductors": ["ac_line"],
        },
        {
            **_edge("antenna_rf", "wireless_mcu", "wifi_antenna", "UART", "U.FL", "WIFI_RF", "signal"),
            "compatibility_status": "incompatible",
            "source_interface_id": "controller_data_uart_4",
            "target_interface_id": "wifi_antenna_unknown_u_fl_1",
        },
    ])
    return candidate


def test_reported_second_run_terminal_ac_bundle_and_wifi_rf_blockers_close():
    result = run_electronic_engine(_reported_second_run_candidate())
    architecture = result["architecture"]
    blockers = architecture.get("structural_blockers") or []
    blocker_pairs = {
        (str(item.get("rule_id") or item.get("code") or ""), str(item.get("subject_id") or ""))
        for item in blockers
        if isinstance(item, dict)
    }

    assert ("GRAPH.ISOLATED_LIVE_COMPONENT", "field_terminal") not in blocker_pairs
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "zone_to_valves") not in blocker_pairs
    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "antenna_rf") not in blocker_pairs

    components = {item["id"]: item for item in architecture["components"]}
    terminal_caps = set(components["field_terminal"].get("capabilities") or [])
    # The normalized component record may retain original tags, but capability
    # inference must classify this identity as a passive connector and prevent
    # false operating-power requirements.
    from architecture.capabilities import infer_capabilities
    inferred_terminal_caps = set(infer_capabilities(components["field_terminal"]))
    assert {"connector", "passive"}.issubset(inferred_terminal_caps)
    assert not inferred_terminal_caps & {"requires_positive_supply", "requires_return"}

    edges = {edge["id"]: edge for edge in architecture["connections"]}
    assert edges["zone_to_valves"]["compatibility_status"] != "incompatible"
    assert edges["zone_to_valves"]["classification"] == "ac_power"
    assert "ac_line" in set(edges["zone_to_valves"].get("power_conductors") or [])
    assert edges["antenna_rf"]["compatibility_status"] != "incompatible"
    assert edges["antenna_rf"]["protocol"] == "rf"
    assert edges["antenna_rf"]["classification"] == "rf"


def test_zero_quality_score_does_not_erase_a_substantial_working_graph():
    from architecture.service import architecture_result_is_fundamentally_incomplete

    working = {
        "architecture": {
            "components": [{"id": "controller"}, {"id": "load"}],
            "connections": [{"id": "controller_to_load", "from": "controller", "to": "load"}],
            "candidate_quality": {"score": 0, "complete": False, "disposition": "blocked_candidate"},
            "structural_blockers": [{"rule_id": "INTERFACE.INCOMPATIBLE_ENDPOINTS"}],
        }
    }
    assert architecture_result_is_fundamentally_incomplete(working) is False
    assert architecture_result_is_fundamentally_incomplete({"architecture": {"components": [], "connections": []}}) is True


def _reported_third_run_candidate():
    candidate = deepcopy(_candidate())
    components = candidate["components"]
    connections = candidate["connections"]

    mcu = next(item for item in components if item["id"] == "wireless_mcu")
    mcu["label"] = "ESP32-C3 Wi-Fi controller"
    mcu["typed_interfaces"].extend([
        {
            **_iface("mcu_usb_pair", "USB_D+/D-", "data", "bidirectional", role="usb_data"),
            "protocol": "uart",
            "signal_roles": ["TX", "RX"],
        },
        _iface("mcu_manual", "MANUAL_INPUT", "control", "input", role="manual_control_input"),
    ])

    current = next(item for item in components if item["id"] == "field_current_sensor")
    current["label"] = "Shared valve current measurement"
    current["capabilities"] = ["sensor", "consumes_power", "requires_positive_supply", "requires_return"]
    current["power_requirements"] = {"requires_positive_supply": True, "requires_return": True}

    triac = next(item for item in components if item["id"] == "triac_bank")
    triac["label"] = "Eight optically isolated triac zone channels"

    rain = next(item for item in components if item["id"] == "rain_sensor")
    rain["id"] = "rain_sensor_external"
    rain["label"] = "External rain sensor contact"
    for interface in rain["typed_interfaces"]:
        interface["component_id"] = "rain_sensor_external"
        interface["owner_component_id"] = "rain_sensor_external"

    for edge in connections:
        if edge.get("from") == "rain_sensor":
            edge["from"] = edge["source_component_id"] = "rain_sensor_external"
        if edge.get("to") == "rain_sensor":
            edge["to"] = edge["target_component_id"] = "rain_sensor_external"

    # Reproduce the reported contact pattern: only COM/reference was drawn.
    connections[:] = [edge for edge in connections if edge["id"] != "rain_to_mcu"]
    connections.append({
        **_edge(
            "c18", "rain_sensor_external", "wireless_mcu", "COM", "GND",
            "RAIN_CONTACT_REFERENCE", "ground",
        ),
        "source_interface_id": "rain_com",
        "target_interface_id": "mcu_gnd",
        "protocol": "dry_contact",
        "signal_roles": ["COM", "GROUND"],
    })

    components.extend([
        {
            "id": "service_connector",
            "label": "USB-C service port",
            "type": "Connector",
            "category": "Connector",
            "capabilities": ["connector", "protocol_device", "passive"],
            "active_protocols": ["uart"],
            "uart_required": True,
            "uart_mode": "full_duplex",
            "pins": ["D+", "D-", "GND"],
            "typed_interfaces": [
                {
                    **_iface("service_uart_pair", "D+/D-", "data", "bidirectional", role="uart"),
                    "protocol": "uart",
                    "signal_roles": ["TX", "RX"],
                },
            ],
        },
        {
            "id": "manual_controls",
            "label": "Manual controls",
            "type": "User interface",
            "category": "Manual controls",
            "capabilities": ["consumes_power", "requires_positive_supply", "requires_return"],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": ["BUTTON", "COM"],
            "typed_interfaces": [
                _iface("manual_button", "BUTTON", "control", "passive", role="contact_signal"),
                _iface("manual_com", "COM", "ground", "passive", 0.0, "common_reference"),
            ],
        },
    ])
    connections.extend([
        {
            **_edge(
                "c11", "field_current_sensor", "triac_bank", "POWER", "AC_COM",
                "AC_COM_MONITORED", "ac_return",
            ),
            "compatibility_status": "incompatible",
            "source_interface_id": "current_5v",
            "target_interface_id": "triac_line",
            "reason": "One active zone limits current.",
        },
        {
            **_edge(
                "service_usb_data", "service_connector", "wireless_mcu", "D+/D-", "D+/D-",
                "USB_SERVICE_DPLUS_DMINUS", "signal",
            ),
            "protocol": "uart",
            "signal_roles": ["TX", "RX"],
            "member_wires": ["D+", "D-"],
            "compatibility_status": "unverified",
            "source_interface_id": "service_uart_pair",
            "target_interface_id": "mcu_usb_pair",
        },
        {
            **_edge(
                "manual_reference", "manual_controls", "wireless_mcu", "COM", "GND",
                "MANUAL_CONTACT_REFERENCE", "ground",
            ),
            "source_interface_id": "manual_com",
            "target_interface_id": "mcu_gnd",
            "protocol": "dry_contact",
            "signal_roles": ["COM", "GROUND"],
        },
        {
            **_edge(
                "mov_to_rain_port_protected_signal", "rain_tvs", "rain_sensor_external", "K", "RAIN_SIG",
                "RAIN_PORT_PROTECTED_SIGNAL", "control",
            ),
            "source_interface_id": "missing_mov_interface",
            "target_interface_id": "interface_owned_by_another_component",
            "compatibility_status": "unverified",
        },
    ])
    return candidate


def test_reported_third_run_false_blockers_close_and_graph_is_preserved():
    result = run_electronic_engine(_reported_third_run_candidate())
    architecture = result["architecture"]
    blockers = architecture.get("structural_blockers") or []
    blocker_pairs = {
        (str(item.get("rule_id") or item.get("code") or ""), str(item.get("subject_id") or ""))
        for item in blockers
        if isinstance(item, dict)
    }

    assert ("INTERFACE.INCOMPATIBLE_ENDPOINTS", "c11") not in blocker_pairs
    assert ("CONTACT.MISSING_REFERENCE", "rain_sensor_external") not in blocker_pairs
    assert ("CONTACT.MISSING_REFERENCE", "manual_controls") not in blocker_pairs
    assert ("UART.MISSING_TX_RX", "service_connector") not in blocker_pairs
    assert ("GRAPH.INVALID_INTERFACE_ENDPOINT", "mov_to_rain_port_protected_signal") not in blocker_pairs
    assert ("POWER.MISSING_RETURN", "field_current_sensor") not in blocker_pairs

    edges = {edge["id"]: edge for edge in architecture["connections"]}
    assert edges["c11"]["compatibility_status"] == "compatible"
    assert edges["c11"]["classification"] == "ac_power"
    assert edges["service_usb_data"]["protocol"] == "usb"
    assert {"D+", "D-", "GROUND"}.issubset(set(edges["service_usb_data"].get("signal_roles") or []))

    components = {item["id"]: item for item in architecture["components"]}
    assert {"passive", "dry_contact"}.issubset(set(components["manual_controls"].get("capabilities") or []))
    assert any(
        edge.get("from") == "manual_controls"
        and edge.get("to") == "wireless_mcu"
        and str(edge.get("source_pin") or edge.get("from_pin") or "").upper() in {"NO", "NC"}
        for edge in architecture["connections"]
    )
    assert any(
        edge.get("from") == "rain_sensor_external"
        and edge.get("to") == "wireless_mcu"
        and str(edge.get("source_pin") or edge.get("from_pin") or "").upper() in {"NO", "NC"}
        for edge in architecture["connections"]
    )


def test_quality_regeneration_respects_topology_authority():
    from architecture.service import should_run_quality_generation_retry

    substantial_model = {
        "architecture": {
            "synthesis_mode": "model_authored",
            "components": [{"id": "controller"}, {"id": "load"}],
            "connections": [{"id": "control", "from": "controller", "to": "load"}],
        }
    }
    substantial_compiler = {
        "architecture": {
            "synthesis_mode": "pattern_compiler_experimental",
            "components": [{"id": "controller"}, {"id": "load"}],
            "connections": [{"id": "control", "from": "controller", "to": "load"}],
        }
    }
    empty = {"architecture": {"components": [], "connections": []}}

    assert should_run_quality_generation_retry(substantial_model, recommended=True, attempts=1) is True
    assert should_run_quality_generation_retry(substantial_compiler, recommended=True, attempts=1) is False
    assert should_run_quality_generation_retry(empty, recommended=True, attempts=1) is True
    assert should_run_quality_generation_retry(empty, recommended=False, attempts=1) is False

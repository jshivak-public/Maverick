from __future__ import annotations

from copy import deepcopy

from architecture import service
from architecture.pattern_compiler import (
    ARCHITECTURE_PATTERN_SELECTION_SCHEMA,
    PATTERN_COMPILER_VERSION,
    compile_pattern_architecture,
    deterministic_pattern_selection,
    normalize_pattern_selection,
    pattern_selection_prompt,
)
from architecture.quality_gate import evaluate_candidate_quality


IRRIGATION_PROMPT = """
Design a production-ready smart irrigation controller with eight independently
switched 24 VAC irrigation zones, Wi-Fi connectivity, four individually
switched protected 5 V analog soil-moisture sensor ports, a protected rain
contact input, manual controls, shared AC current sensing, and independent
hardware overcurrent protection. Use an external isolated 24 VAC Class 2
transformer; require 40 VA for the full 1.0 A RMS zone rating and permit only
one active zone at a time. Keep the electronics BOM below $45 at 10,000 units.
"""

ENVIRONMENTAL_PROMPT = """
Design a battery-powered environmental monitor that measures temperature,
humidity, and ambient light every 30 seconds, displays the readings, stores at
least 30 days locally, and operates for six months on one battery charge. Use a
low-power microcontroller. Do not include Linux, an FPGA, cloud connectivity,
or an onboard charger.
"""

DRONE_PROMPT = """
Design a 5-inch analog FPV drone under 800 grams with at least seven minutes of
mixed flight, one-kilometer control and video range, a 4S battery, STM32F405
flight controller, ExpressLRS, analog video, GPS rescue, a self-contained
lost-model buzzer, four brushless motors, and a 4-in-1 ESC.
"""

ROVER_PROMPT = """
Design a battery-powered autonomous rover with a microcontroller, two DC gear
motors with wheel encoders, a dual H-bridge motor driver, ultrasonic obstacle
sensor, IMU, self-contained status buzzer, and 2S lithium battery. Include safe
motor power and logic regulation.
"""

INDUSTRIAL_PROMPT = """
Design a 24 VDC industrial controller using an STM32 microcontroller with an
isolated CAN bus, four protected high-side 24 V outputs, four protected digital
inputs, two 0-10 V analog inputs, watchdog, hardware overcurrent protection,
and DIN-rail terminal blocks.
"""


def _compile(prompt: str):
    selection = deterministic_pattern_selection(prompt)
    raw = compile_pattern_architecture(prompt, selection)
    result = service.normalize_architecture_response(raw)
    messages = [{"role": "user", "content": prompt}]
    issues = service.collect_architecture_issues_isolated(result, messages)
    return selection, result, issues


def _structured_blockers(issues):
    return [
        issue
        for issue in issues
        if isinstance(issue, dict)
        and bool(issue.get("blocking", issue.get("severity") == "structural_blocker"))
    ]


def test_pattern_choice_schema_cannot_generate_topology():
    properties = ARCHITECTURE_PATTERN_SELECTION_SCHEMA["properties"]
    for forbidden in ("components", "connections", "interfaces", "materials", "nets", "workflow_steps"):
        assert forbidden not in properties
    system_prompt, user_prompt = pattern_selection_prompt(IRRIGATION_PROMPT)
    combined = f"{system_prompt}\n{user_prompt}".lower()
    assert "do not generate components" in combined
    assert "deterministic compiler owns topology" in combined


def test_irrigation_selection_preserves_authoritative_channel_counts():
    selection = deterministic_pattern_selection(IRRIGATION_PROMPT)
    by_id = {block["id"]: block for block in selection["blocks"]}
    assert by_id["zone_output_bank"]["quantity"] == 8
    assert by_id["zone_valve_bank"]["quantity"] == 8
    assert by_id["soil_moisture_ports"]["quantity"] == 4
    assert not any(block["id"] == "imu" for block in selection["blocks"])


def test_irrigation_compiles_to_zero_structural_blockers():
    _, result, issues = _compile(IRRIGATION_PROMPT)
    architecture = result["architecture"]
    quality = evaluate_candidate_quality(result, IRRIGATION_PROMPT, issues)
    assert _structured_blockers(issues) == []
    assert quality["complete"] is True
    assert architecture["compiler_owned_topology"] is True
    assert architecture["compiler_version"] == PATTERN_COMPILER_VERSION
    assert len(architecture["components"]) >= 15
    assert len(architecture["connections"]) >= 35


def test_environmental_monitor_has_no_false_charging_or_power_domain_blocker():
    selection, result, issues = _compile(ENVIRONMENTAL_PROMPT)
    assert selection["compute"]["pattern"] == "ultra_low_power_mcu"
    assert _structured_blockers(issues) == []
    assert not any("charger" in str(issue).lower() for issue in issues)
    architecture = result["architecture"]
    sensor_edges = [
        edge for edge in architecture["connections"]
        if edge.get("to") == "temperature_humidity_sensor"
        and edge.get("classification") == "positive_power"
    ]
    assert sensor_edges
    assert sensor_edges[0]["from"] == "logic_converter"


def test_drone_compiler_materializes_propulsion_radio_video_and_buzzer():
    selection, result, issues = _compile(DRONE_PROMPT)
    patterns = {block["pattern"] for block in selection["blocks"]}
    assert {"brushless_motor_esc", "radio_control_receiver", "analog_video_camera", "analog_video_transmitter", "status_buzzer"} <= patterns
    assert _structured_blockers(issues) == []
    assert not any("load driver path missing" in str(issue).lower() for issue in issues)
    esc = next(block for block in selection["blocks"] if block["pattern"] == "brushless_motor_esc")
    assert esc["quantity"] == 1
    assert esc["channel_count"] == 4
    component = next(item for item in result["architecture"]["components"] if item["id"] == esc["id"])
    assert component["quantity"] == 1
    assert component["channel_count"] == 4


def test_model_selected_fpv_aliases_are_canonicalized_without_duplicate_or_voltage_blockers():
    raw_selection = {
        "title": "Model-selected FPV quadcopter",
        "summary": "Model output intentionally uses generic aliases and module supply voltages.",
        "architecture_class": "fpv_drone",
        "compute": {
            "pattern": "general_mcu",
            "exact_part": "STM32F405 flight controller",
            "logic_voltage_v": 3.3,
            "reason": "Flight control and DShot generation.",
        },
        "power": {
            "pattern": "battery_regulated",
            "input_voltage_v": 14.8,
            "input_is_ac": False,
            "logic_rail_v": 3.3,
            "sensor_rail_v": 5.0,
            "exact_source": "4S LiPo battery",
            "exact_converter": "5 V BEC plus 3.3 V regulation",
        },
        "blocks": [
            {
                "id": "esc",
                "pattern": "brushless_motor_esc",
                "label": "4-in-1 brushless ESC",
                "quantity": 1,
                "exact_part": "SpeedyBee 50 A 4-in-1 ESC",
                "supply_voltage_v": 14.8,
                "protocol": "dshot",
                "external": False,
                "reason": "Four motor-drive channels.",
            },
            {
                "id": "motor_bank",
                "pattern": "generic_powered_peripheral",
                "label": "4 brushless motors",
                "quantity": 4,
                "exact_part": "T-Motor V2207V2-1750KV brushless motor",
                # This is an intentionally bad model value copied from a
                # supported cell-count/rating interpretation. The operating
                # phase domain must be canonicalized to the selected 4S bus.
                "supply_voltage_v": 7.4,
                "protocol": "three_phase",
                "external": False,
                "reason": "Propulsion.",
            },
            {
                "id": "gps",
                "pattern": "uart_device",
                "label": "GPS receiver",
                "quantity": 1,
                "exact_part": "Matek M10-5883",
                # Module supply is 5 V; UART remains 3.3 V logic.
                "supply_voltage_v": 5.0,
                "protocol": "uart",
                "external": False,
                "reason": "GPS rescue.",
            },
            {
                "id": "receiver",
                "pattern": "uart_device",
                "label": "ExpressLRS radio-control receiver",
                "quantity": 1,
                "exact_part": "RadioMaster RP1",
                "supply_voltage_v": 5.0,
                "protocol": "uart",
                "external": False,
                "reason": "CRSF control link.",
            },
            {
                "id": "camera",
                "pattern": "generic_powered_peripheral",
                "label": "Analog FPV camera",
                "quantity": 1,
                "exact_part": "RunCam Phoenix 2",
                "supply_voltage_v": 5.0,
                "protocol": "analog_video",
                "external": False,
                "reason": "Analog video source.",
            },
        ],
        "safety": {"hazards": [], "safe_state": "motors disabled", "hardware_protection": []},
        "assumptions": [],
        "verification_targets": [],
    }

    selection = normalize_pattern_selection(raw_selection, DRONE_PROMPT)
    roles = [block["pattern"] for block in selection["blocks"]]
    assert roles.count("brushless_motor_esc") == 1
    assert roles.count("radio_control_receiver") == 1
    assert roles.count("analog_video_camera") == 1
    assert any(block["id"] == "gps" for block in selection["blocks"])
    assert any(block["id"] == "receiver" for block in selection["blocks"])

    esc = next(block for block in selection["blocks"] if block["pattern"] == "brushless_motor_esc")
    motors = next(block for block in selection["blocks"] if block["id"] == "motor_bank")
    gps = next(block for block in selection["blocks"] if block["id"] == "gps")
    assert esc["quantity"] == 1 and esc["channel_count"] == 4
    assert motors["quantity"] == 4 and motors["supply_voltage_v"] == 14.8
    assert gps["supply_voltage_v"] == 5.0 and gps["logic_voltage_v"] == 3.3

    raw = compile_pattern_architecture(DRONE_PROMPT, selection)
    result = service.normalize_architecture_response(raw)
    issues = service.collect_architecture_issues_isolated(
        result,
        [{"role": "user", "content": DRONE_PROMPT}],
    )
    assert _structured_blockers(issues) == []
    component_ids = {item["id"] for item in result["architecture"]["components"]}
    assert not ({"camera", "fpv_camera"} <= component_ids)
    assert not ({"receiver", "radio_control_receiver"} <= component_ids)


def test_rover_compiler_materializes_motor_driver_and_feedback_without_blockers():
    selection, _, issues = _compile(ROVER_PROMPT)
    by_pattern = {block["pattern"] for block in selection["blocks"]}
    assert "dc_motor_hbridge" in by_pattern
    assert any(block["id"] == "wheel_encoders" and block["quantity"] == 2 for block in selection["blocks"])
    assert _structured_blockers(issues) == []


def test_industrial_compiler_handles_ranges_isolation_and_output_terminals():
    selection, result, issues = _compile(INDUSTRIAL_PROMPT)
    by_id = {block["id"]: block for block in selection["blocks"]}
    assert by_id["analog_inputs"]["quantity"] == 2  # never the leading zero in 0-10 V
    assert by_id["digital_inputs"]["quantity"] == 4
    assert by_id["high_side_outputs"]["quantity"] == 4
    assert "isolated" in by_id["can_interface"]["label"].lower()
    assert _structured_blockers(issues) == []
    assert any(component.get("id") == "high_side_outputs_terminals" for component in result["architecture"]["components"])


def test_supported_architecture_never_calls_legacy_full_graph_generator(monkeypatch):
    monkeypatch.setattr(service, "USE_PLANNING_PASS", False)
    monkeypatch.setattr(service, "ENABLE_MODEL_PATTERN_SELECTION", False)
    monkeypatch.setattr(service, "ARCHITECTURE_SYNTHESIS_MODE", "pattern_compiler_experimental")
    monkeypatch.setattr(service, "ENABLE_ARCHITECTURE_PATTERN_COMPILER", True)
    monkeypatch.setattr(service, "MAX_READY_REPAIR_ATTEMPTS", 0)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("legacy full-graph LLM generation must not run for supported compiler patterns")

    monkeypatch.setattr(service, "generate_architecture_candidate_text", fail_if_called)
    result = service.ask_llm_for_architecture(
        [{"role": "user", "content": ENVIRONMENTAL_PROMPT}],
        {"nodes": [], "edges": []},
        progress=lambda *_args, **_kwargs: None,
    )
    architecture = result["architecture"]
    assert architecture["compiler_version"] == PATTERN_COMPILER_VERSION
    assert architecture["design_status"] == "buildable_unverified"
    assert architecture["commit_allowed"] is True
    assert (architecture.get("structural_blockers") or []) == []


MATRIX_PROMPTS = {
    "passive_protection": "Design a passive 24 VDC input protection board with reverse-polarity protection, fuse, TVS, LC filter, power LED, and input/output terminal blocks. No MCU or firmware.",
    "smart_pump": "Design a 24 VDC smart pump controller with an STM32 MCU, MOSFET output for a 5 A pump, current sensing, pressure sensor, hardware overcurrent shutdown, CAN, and USB service port.",
    "usb_sensor": "Design a USB sensor device with an STM32 microcontroller, USB-C device port, temperature sensor, status LED, and protected 5 V input.",
}


def test_supported_pattern_matrix_compiles_to_zero_structural_blockers():
    for name, prompt in MATRIX_PROMPTS.items():
        _, result, issues = _compile(prompt)
        quality = evaluate_candidate_quality(result, prompt, issues)
        assert _structured_blockers(issues) == [], name
        assert quality["complete"] is True, (name, quality.get("failures"))
        assert result["architecture"]["compiler_owned_topology"] is True


def test_passive_hardware_safety_chain_uses_physical_threshold_logic():
    _, result, issues = _compile(MATRIX_PROMPTS["passive_protection"])
    assert _structured_blockers(issues) == []
    safety = result["architecture"]["safety_functions"]
    assert safety
    passive = safety[0]
    assert passive["logic_component_ids"]
    assert passive.get("logic_type") == "physical_threshold"
    assert passive.get("safety_function_type") == "passive_fault_clearing"
    assert passive.get("chain_type") == "passive_single_element"
    assert passive.get("active_safety_chain") is False
    # ``hardware_independent`` denotes the active detector/logic/actuator
    # validator contract; passive physical protection has its own typed model.
    assert passive.get("hardware_independent") is not True
    assert "replace" in passive.get("reset_policy", "").lower()


def test_model_aliases_do_not_duplicate_mandatory_compiler_roles():
    raw_selection = {
        "blocks": [
            {
                "id": "zone_outputs",
                "pattern": "opto_triac_ac_output_bank",
                "label": "Eight irrigation zone outputs",
                "quantity": 8,
                "exact_part": "MOC3063M + BTA08-600",
                "supply_voltage_v": 24.0,
                "protocol": "gpio",
                "external": False,
                "reason": "Switch eight 24 VAC irrigation zones.",
            },
            {
                "id": "rain_input",
                "pattern": "dry_contact_input",
                "label": "Rain sensor contact input",
                "quantity": 1,
                "exact_part": "Protected dry-contact terminal",
                "supply_voltage_v": 3.3,
                "protocol": "gpio",
                "external": True,
                "reason": "Accept the external rain switch.",
            },
        ]
    }
    selection = normalize_pattern_selection(raw_selection, IRRIGATION_PROMPT)
    zone_banks = [
        block for block in selection["blocks"]
        if block["pattern"] == "opto_triac_ac_output_bank"
    ]
    rain_inputs = [
        block for block in selection["blocks"]
        if block["pattern"] == "dry_contact_input"
        and "rain" in f"{block['id']} {block['label']}".lower()
    ]
    assert len(zone_banks) == 1
    assert len(rain_inputs) == 1


def test_multiple_spi_peripherals_receive_unique_compiler_owned_chip_selects():
    prompt = """
    Design a USB-connected four-channel strain-gauge data-acquisition instrument
    using an MCU, one SPI calibration-memory device, and one separate SPI local
    storage device. Both peripherals share SCK, MOSI, and MISO but require
    independently controlled inactive-high chip-select lines.
    """
    selection = deterministic_pattern_selection(prompt)
    selection["blocks"] = [
        {
            "id": "calibration_storage",
            "pattern": "local_storage_spi",
            "label": "Calibration storage",
            "quantity": 1,
            "exact_part": "Microchip 25AA512-I/SN",
            "supply_voltage_v": 3.3,
            "protocol": "spi",
            "external": False,
            "reason": "Stores calibration coefficients.",
        },
        {
            "id": "local_storage",
            "pattern": "local_storage_spi",
            "label": "Local measurement storage",
            "quantity": 1,
            "exact_part": "Winbond W25Q32JVSSIQ",
            "supply_voltage_v": 3.3,
            "protocol": "spi",
            "external": False,
            "reason": "Stores captured measurements.",
        },
    ]
    raw = compile_pattern_architecture(prompt, selection)
    result = service.normalize_architecture_response(raw)
    issues = service.collect_architecture_issues_isolated(
        result,
        [{"role": "user", "content": prompt}],
    )
    assert not any(
        isinstance(issue, dict) and issue.get("code") == "SPI.DUPLICATE_CS"
        for issue in issues
    )

    cs_edges = [
        edge
        for edge in result["architecture"]["connections"]
        if edge.get("protocol") == "spi"
        and "CS" in set(edge.get("signal_roles") or [])
    ]
    storage_cs_edges = [
        edge for edge in cs_edges
        if edge.get("to") in {"calibration_storage", "local_storage"}
    ]
    assert len(storage_cs_edges) == 2
    assert {edge.get("bus_id") for edge in storage_cs_edges} == {"spi_primary_controller"}
    assert len({edge.get("chip_select_id") for edge in storage_cs_edges}) == 2
    assert len({edge.get("source_pin") for edge in storage_cs_edges}) == 2
    assert all(str(edge.get("chip_select_id") or "").startswith("SPI_CS_") for edge in storage_cs_edges)

    controller = next(
        component
        for component in result["architecture"]["components"]
        if component.get("id") == "primary_controller"
    )
    compiler_cs = [
        interface
        for interface in controller.get("typed_interfaces") or []
        if str(interface.get("id") or "").startswith("compute_spi_cs_")
        and interface.get("id") != "compute_spi_cs"
    ]
    assert len(compiler_cs) >= 2
    assert len({interface.get("pin") for interface in compiler_cs}) == len(compiler_cs)

FPGA_JESD_PROMPT = """
Design an eight-channel simultaneous 14-bit 125-MSPS JESD204B FPGA-SoC
acquisition system using four dual ADCs, deterministic JESD204B subclass 1
capture, FPGA filtering, trigger and event buffering, DDR storage, and 10GbE
selected-data streaming. Include a low-jitter clock tree, configuration flash,
management I2C, local calibration storage, watchdog/reset supervision, and
production test access.
"""


def _model_like_fpga_selection():
    # Reproduces the reported failure: the model supplied the 0.85 V FPGA core
    # rail as generic logic voltage and used broad block patterns for JESD/DDR.
    return {
        "title": "Eight-Channel JESD204B FPGA-SoC Acquisition System",
        "summary": "Eight simultaneous high-speed acquisition channels.",
        "architecture_class": "fpga_plus_processor_soc",
        "compute": {
            "pattern": "fpga_soc",
            "exact_part": "AMD Xilinx Zynq UltraScale+ XCZU3EG-1SFVC784I",
            "logic_voltage_v": 0.85,
            "reason": "JESD204B capture, deterministic processing, and 10GbE transport.",
        },
        "power": {
            "pattern": "external_dc_buck",
            "input_voltage_v": 12.0,
            "input_is_ac": False,
            "logic_rail_v": 0.85,
            "sensor_rail_v": 3.3,
            "exact_source": "External regulated 12 V DC supply",
            "exact_converter": "Multi-rail FPGA regulator tree",
        },
        "blocks": [
            {
                "id": "adc",
                "pattern": "analog_sensor",
                "label": "Four dual 14-bit 125-MSPS JESD204B ADCs",
                "quantity": 4,
                "exact_part": "Analog Devices AD9250BCPZ-250",
                "supply_voltage_v": 1.8,
                "protocol": "jesd204b",
                "external": False,
                "reason": "Digitizes eight simultaneous channels.",
            },
            {
                "id": "clock_generator",
                "pattern": "spi_sensor",
                "label": "JESD204B clock generator",
                "quantity": 1,
                "exact_part": "Analog Devices HMC7044LP10BE",
                "supply_voltage_v": 3.3,
                "protocol": "spi",
                "external": False,
                "reason": "Generates device clocks and SYSREF.",
            },
            {
                "id": "configuration_flash",
                "pattern": "local_storage_spi",
                "label": "Configuration flash",
                "quantity": 1,
                "exact_part": "Micron MT25QU256ABA1EW9-0SIT",
                "supply_voltage_v": 1.8,
                "protocol": "spi",
                "external": False,
                "reason": "Stores the FPGA boot image.",
            },
            {
                "id": "management_i2c",
                "pattern": "i2c_sensor",
                "label": "Management I2C monitor",
                "quantity": 1,
                "exact_part": "Texas Instruments INA3221AIRGVR",
                "supply_voltage_v": 3.3,
                "protocol": "i2c",
                "external": False,
                "reason": "Monitors board rails and temperatures.",
            },
            {
                "id": "local_storage",
                "pattern": "local_storage_spi",
                "label": "Local calibration storage",
                "quantity": 1,
                "exact_part": "Winbond W25Q32JVSSIQ",
                "supply_voltage_v": 3.3,
                "protocol": "spi",
                "external": False,
                "reason": "Stores calibration and event metadata.",
            },
            {
                "id": "capture_ddr",
                "pattern": "generic_powered_peripheral",
                "label": "DDR3L capture memory",
                "quantity": 1,
                "exact_part": "Micron MT41K256M16TW-107",
                "supply_voltage_v": 1.35,
                "protocol": "ddr3l",
                "external": False,
                "reason": "Buffers acquisition windows.",
            },
            {
                "id": "ten_gigabit_link",
                "pattern": "generic_powered_peripheral",
                "label": "10GbE SFP+ interface",
                "quantity": 1,
                "exact_part": "TE Connectivity 1888247-1",
                "supply_voltage_v": 3.3,
                "protocol": "10gbe",
                "external": True,
                "reason": "Streams selected acquisition data.",
            },
        ],
        "safety": {
            "hazards": ["overtemperature and invalid clocking"],
            "safe_state": "stop acquisition and disable external streaming",
            "hardware_protection": ["independent voltage supervisor"],
        },
        "assumptions": [],
        "verification_targets": [],
    }


def test_fpga_core_voltage_is_not_reused_as_external_io_voltage():
    selection = normalize_pattern_selection(_model_like_fpga_selection(), FPGA_JESD_PROMPT)
    assert selection["compute"]["core_voltage_v"] == 0.85
    assert selection["compute"]["logic_voltage_v"] == 3.3
    assert selection["compute"]["io_voltage_v"] == 3.3
    assert selection["power"]["logic_rail_v"] == 0.85

    raw = compile_pattern_architecture(FPGA_JESD_PROMPT, selection)
    result = service.normalize_architecture_response(raw)
    issues = service.collect_architecture_issues_isolated(
        result,
        [{"role": "user", "content": FPGA_JESD_PROMPT}],
    )
    blockers = _structured_blockers(issues)
    assert blockers == []
    assert not any(issue.get("code") == "LOGIC.VOLTAGE_INCOMPATIBLE" for issue in issues if isinstance(issue, dict))
    assert not any(issue.get("code", "").startswith(("SPI.MISSING_", "I2C.MISSING_")) and issue.get("subject_id") == "sensor_converter" for issue in issues if isinstance(issue, dict))

    architecture = result["architecture"]
    by_id = {component["id"]: component for component in architecture["components"]}
    assert "adc" in by_id
    assert "jesd204b_converter" in set(by_id["adc"].get("capabilities") or [])
    assert any(edge.get("protocol") == "jesd204b" and edge.get("from") == "adc" and edge.get("to") == "primary_controller" for edge in architecture["connections"])
    assert any(component_id.startswith("rail_1v8") for component_id in by_id)
    assert any(component_id.startswith("rail_1v35") for component_id in by_id)


def test_strain_text_does_not_add_irrigation_rain_sensor_pattern():
    prompt = "Design an FPGA strain-gauge acquisition instrument with eight simultaneous channels and no rain sensor."
    selection = deterministic_pattern_selection(prompt)
    assert not any(
        block.get("pattern") == "dry_contact_input"
        and "rain" in f"{block.get('id')} {block.get('label')}".lower()
        for block in selection["blocks"]
    )

VISION_PLATFORM_PROMPT = """
Design an FPGA-SoC embedded vision platform with four synchronized 1080p60
YUV422 automotive FPD-Link camera streams. Put deterministic camera transport,
frame synchronization, preprocessing, 640x640 tensor generation, DMA, 4K60
2x2 mosaic composition, frame-aligned overlay, HDMI/DisplayPort formatting,
clock/reset/CDC, and video fault isolation in programmable logic. Put camera
configuration, inference scheduling, model lifecycle, tracking, health policy,
and UI/network behavior in processor software. Use an external PCIe AI
accelerator sustaining 120 inferences/s, DDR frame/tensor buffering, chassis-
conducted cooling at 0-50 C, and optional forced air for a 240 inference/s
stretch mode. Include explicit input-video bandwidth, memory-bandwidth,
frame-buffer, and tensor-bandwidth calculations.
"""

STRAIN_DAQ_PROMPT = """
Design a four-channel simultaneous strain-gauge USB data-acquisition instrument
with four shielded full-bridge inputs, ratiometric bridge excitation and
reference, a simultaneous-sampling 24-bit delta-sigma ADC, MCU DMA capture,
USB high-speed streaming, and local nonvolatile calibration storage.
"""


def _assert_compiler_success(prompt: str):
    selection, result, issues = _compile(prompt)
    architecture = result["architecture"]
    blockers = _structured_blockers(issues)
    assert blockers == [], [(item.get("code"), item.get("message")) for item in blockers]
    assert architecture.get("compiler_acceptance_passed") is True
    audit = architecture.get("compiler_semantic_audit") or {}
    assert audit.get("passed") is True
    assert (audit.get("blockers") or []) == []

    material_ids = {
        str(item.get("id") or "")
        for item in architecture.get("materials") or []
        if isinstance(item, dict)
    }
    for component in architecture.get("components") or []:
        if not isinstance(component, dict):
            continue
        part_id = str(component.get("part_id") or component.get("bom_part_id") or "")
        assert part_id in material_ids, (component.get("id"), part_id)

    labels = [
        " ".join(str(component.get("label") or "").lower().split())
        for component in architecture.get("components") or []
        if isinstance(component, dict) and str(component.get("label") or "").strip()
    ]
    assert len(labels) == len(set(labels)), labels
    return selection, architecture


def test_vision_platform_uses_fpga_management_io_voltage_for_watchdog_and_reset():
    selection, architecture = _assert_compiler_success(VISION_PLATFORM_PROMPT)
    assert selection["compute"]["pattern"] == "fpga_soc"
    assert selection["compute"]["core_voltage_v"] == 0.85
    assert selection["compute"]["io_voltage_v"] == 1.8

    connection_ids = {
        edge.get("id"): edge for edge in architecture.get("connections") or []
        if isinstance(edge, dict)
    }
    components = {
        component.get("id"): component
        for component in architecture.get("components") or []
        if isinstance(component, dict)
    }
    for connection_id in ("controller_to_supervisor_watchdog", "supervisor_to_controller_reset"):
        edge = connection_ids[connection_id]
        source = components[edge["from"]]
        target = components[edge["to"]]
        source_iface = next(item for item in source.get("typed_interfaces") or [] if item.get("id") == edge["source_interface_id"])
        target_iface = next(item for item in target.get("typed_interfaces") or [] if item.get("id") == edge["target_interface_id"])
        assert source_iface.get("voltage_domain") == 1.8
        assert target_iface.get("voltage_domain") == 1.8
        assert edge.get("compatibility_status") == "compatible"

    semantic = architecture["compiler_semantic_audit"]
    assert semantic["passed"] is True
    assert not any(
        issue.get("code") == "LOGIC.VOLTAGE_INCOMPATIBLE"
        for issue in semantic.get("blockers") or []
    )


def test_vision_platform_contains_required_domain_contracts_and_no_domain_leakage():
    selection, architecture = _assert_compiler_success(VISION_PLATFORM_PROMPT)
    patterns = {block.get("pattern") for block in selection.get("blocks") or []}
    assert {
        "automotive_serdes_camera_bank",
        "video_pl_pipeline",
        "ddr_memory",
        "ai_accelerator_pcie",
        "display_output_hdmi_dp",
    } <= patterns
    camera = next(block for block in selection["blocks"] if block["pattern"] == "automotive_serdes_camera_bank")
    assert camera["quantity"] == 4

    calculation_ids = {item.get("id") for item in architecture.get("calculations") or []}
    assert {
        "CALC-VIDEO-INPUT-BANDWIDTH",
        "CALC-VIDEO-MEMORY-BANDWIDTH",
        "CALC-VIDEO-FRAME-BUFFER",
        "CALC-AI-TENSOR-BANDWIDTH",
    } <= calculation_ids
    assert {item.get("id") for item in architecture.get("functional_partitions") or []} >= {
        "programmable_logic", "processor_software", "external_ai_accelerator"
    }
    assert {item.get("id") for item in architecture.get("fabric_interfaces") or []} >= {
        "processor_to_fabric_control", "video_dma", "clock_reset_cdc", "interrupt_event_queue"
    }
    component_text = " ".join(
        f"{item.get('id')} {item.get('label')}".lower()
        for item in architecture.get("components") or [] if isinstance(item, dict)
    )
    assert "strain" not in component_text
    assert "rain_sensor" not in component_text
    assert "can_adapter" not in component_text


def test_strain_daq_zero_blocker_result_is_functionally_complete_not_merely_connected():
    selection, architecture = _assert_compiler_success(STRAIN_DAQ_PROMPT)
    patterns = {block.get("pattern") for block in selection.get("blocks") or []}
    assert {
        "strain_gauge_frontend_bank",
        "simultaneous_adc_bank",
        "bridge_excitation_reference",
        "usb_device",
        "local_storage_spi",
    } <= patterns
    assert any(item.get("id") == "precision_acquisition_chain" for item in architecture.get("functional_partitions") or [])


def test_reported_success_matrix_passes_structural_and_semantic_acceptance():
    prompts = {
        "irrigation": IRRIGATION_PROMPT,
        "environmental": ENVIRONMENTAL_PROMPT,
        "strain_daq": STRAIN_DAQ_PROMPT,
        "fpga_jesd": FPGA_JESD_PROMPT,
        "fpga_vision": VISION_PLATFORM_PROMPT,
        "drone": DRONE_PROMPT,
        "rover": ROVER_PROMPT,
        "industrial": INDUSTRIAL_PROMPT,
    }
    for name, prompt in prompts.items():
        try:
            _assert_compiler_success(prompt)
        except AssertionError as exc:
            raise AssertionError(f"{name} was labeled successful without passing full compiler acceptance: {exc}") from exc

MOTOR_CONTROLLER_PROMPT = """
Design a 48 V, 2 kW brushless DC motor controller with field-oriented control,
regenerative braking, isolated CAN, three phase-current channels, DC-bus
voltage and current sensing, three Hall rotor sensors, precharge/main contactor,
hardware overcurrent/overvoltage/overtemperature shutdown, emergency shutdown,
and an external brake chopper resistor. Use a 13-series lithium-ion battery
with a 36-60 V functional bus, 100 A peak phase current, 60 A continuous battery
current, 20 kHz FOC current loop, IP65 aluminum baseplate enclosure, and 100 W
heat-rejection design target. Hardware protection must remain independent of
firmware. A 2 kW condition may last 60 seconds; a 100 A condition may last 5 s.
"""


def test_motor_controller_selection_cannot_confuse_duration_with_cell_count_or_bldc_with_brushed_motor():
    selection = deterministic_pattern_selection(MOTOR_CONTROLLER_PROMPT)
    assert selection["compute"]["pattern"] == "motor_control_mcu"
    assert selection["power"]["input_voltage_v"] == 48.0
    assert selection["power"]["exact_source"].startswith("13S lithium-ion")
    patterns = [block["pattern"] for block in selection["blocks"]]
    assert "three_phase_inverter" in patterns
    assert "three_phase_motor_load" in patterns
    assert "dc_motor_hbridge" not in patterns
    assert "display_i2c" not in patterns
    assert "display_spi" not in patterns
    assert not any("brushed dc motor" in str(block.get("label") or "").lower() for block in selection["blocks"])


def test_motor_controller_compiles_complete_power_sensing_safety_and_thermal_contract_with_zero_blockers():
    selection, result, issues = _compile(MOTOR_CONTROLLER_PROMPT)
    architecture = result["architecture"]
    assert _structured_blockers(issues) == []
    assert architecture["compiler_semantic_audit"]["passed"] is True

    ids = {component["id"] for component in architecture["components"]}
    assert {
        "precharge", "inverter", "inverter_gate_driver", "inverter_fault_latch",
        "phase_current", "bus_voltage", "bus_current", "motor_bank",
        "rotor_hall", "temperature_monitor", "brake_chopper",
        "brake_chopper_resistor", "emergency_shutdown", "cooling_baseplate",
    } <= ids

    calculations = {item["id"] for item in architecture.get("calculations") or []}
    assert {
        "CALC-MOTOR-BUS-CURRENT", "CALC-MOTOR-CONTROL-RATES",
        "CALC-MOTOR-THERMAL-LOSS",
    } <= calculations
    partitions = {item["id"] for item in architecture.get("functional_partitions") or []}
    assert {
        "motor_fast_control", "motor_supervisory_software",
        "motor_hardware_safety", "motor_power_and_mechanics",
    } <= partitions

    connections = {edge["id"]: edge for edge in architecture["connections"]}
    assert connections["precharge_to_inverter_dc_link"]["source_interface_id"] == "precharge_bus_out"
    assert connections["inverter_to_phase_current_paths"]["source_interface_id"] == "inverter_phase"
    assert connections["phase_current_to_motor_phase_input"]["target_interface_id"] == "motor_bank_phase"

    bus_current = next(component for component in architecture["components"] if component["id"] == "bus_current")
    interface_by_id = {item["id"]: item for item in bus_current["typed_interfaces"]}
    assert interface_by_id["bus_current_ip_in"]["voltage_domain"] == 48.0
    assert interface_by_id["bus_current_aout"]["voltage_domain"] == 3.0


def test_motor_model_aliases_are_recompiled_to_canonical_three_phase_contract():
    raw_selection = {
        "compute": {"pattern": "wireless_mcu", "exact_part": "ESP32-C3", "logic_voltage_v": 3.3},
        "power": {"pattern": "battery_regulated", "input_voltage_v": 18.5, "logic_rail_v": 3.3, "sensor_rail_v": 5.0},
        "blocks": [
            {"id": "motors", "pattern": "generic_powered_peripheral", "label": "2 brushed DC motors", "quantity": 2, "exact_part": "3.7 V brushed motors", "supply_voltage_v": 3.7, "protocol": "hbridge_output"},
            {"id": "motor_driver", "pattern": "dc_motor_hbridge", "label": "Dual H-bridge", "quantity": 1, "exact_part": "DRV8833", "supply_voltage_v": 12.0, "protocol": "pwm"},
        ],
    }
    normalized = normalize_pattern_selection(raw_selection, MOTOR_CONTROLLER_PROMPT)
    assert normalized["compute"]["pattern"] == "motor_control_mcu"
    assert normalized["power"]["input_voltage_v"] == 48.0
    patterns = [block["pattern"] for block in normalized["blocks"]]
    assert patterns == [pattern for pattern in __import__('architecture.pattern_compiler', fromlist=['MOTOR_CONTROL_PATTERN_ORDER']).MOTOR_CONTROL_PATTERN_ORDER]
    assert all("brushed" not in f"{block.get('label')} {block.get('exact_part')}".lower() for block in normalized["blocks"])


def test_final_display_gate_cannot_drop_compiler_semantic_blockers_when_messages_are_present():
    selection = deterministic_pattern_selection(MOTOR_CONTROLLER_PROMPT)
    raw = compile_pattern_architecture(MOTOR_CONTROLLER_PROMPT, selection)
    raw["architecture"]["calculations"] = [
        item for item in raw["architecture"]["calculations"]
        if item.get("id") != "CALC-MOTOR-CONTROL-RATES"
    ]
    normalized = service.normalize_architecture_response(raw)
    final = service.apply_design_gate(
        normalized,
        [],
        messages=[{"role": "user", "content": MOTOR_CONTROLLER_PROMPT}],
    )
    blockers = final["architecture"].get("structural_blockers") or []
    assert any(
        isinstance(issue, dict)
        and issue.get("code") == "COMPILER.REQUIRED_CALCULATION_MISSING"
        and issue.get("subject_id") == "calc_motor_control_rates"
        for issue in blockers
    )
    assert final["architecture"]["compiler_acceptance_passed"] is False
    assert final["architecture"]["blocked"] is True


def test_pattern_compiler_emits_atomic_watchdog_and_reset_supervisor_identities():
    selection, result, issues = _compile(DRONE_PROMPT)
    architecture = result["architecture"]
    assert _structured_blockers(issues) == []

    components = {item.get("id"): item for item in architecture.get("components") or []}
    materials = {item.get("id"): item for item in architecture.get("materials") or []}
    assert "hardware_supervisor" not in components
    assert {"hardware_watchdog", "voltage_reset_supervisor"} <= set(components)

    watchdog = components["hardware_watchdog"]
    watchdog_material = materials["hardware_watchdog"]
    assert watchdog_material.get("exact_part") == "Texas Instruments TPS3431SDRBR"
    assert " plus " not in str(watchdog.get("exact_part") or "").lower()

    reset_supervisor = components["voltage_reset_supervisor"]
    reset_material = materials["voltage_reset_supervisor"]
    assert reset_supervisor.get("exact_part") == ""
    assert reset_material.get("exact_part") == ""
    assert "open-drain" in str(reset_supervisor.get("part_search_query") or "").lower()
    assert "reset supervisor" in str(reset_supervisor.get("part_search_query") or "").lower()
    assert reset_material.get("part_search_query") == reset_supervisor.get("part_search_query")
    assert not str(reset_material.get("manufacturer") or "").strip()
    assert not str(reset_material.get("mpn") or "").strip()

    from architecture.implementation_identity import find_composite_implementation_identities
    assert find_composite_implementation_identities(architecture) == []

    edges = {item.get("id"): item for item in architecture.get("connections") or []}
    assert edges["controller_to_supervisor_watchdog"]["to"] == "hardware_watchdog"
    assert edges["watchdog_to_controller_reset"]["from"] == "hardware_watchdog"
    assert edges["supervisor_to_controller_reset"]["from"] == "voltage_reset_supervisor"


def test_drone_selection_requirements_do_not_masquerade_as_exact_products():
    selection = deterministic_pattern_selection(DRONE_PROMPT)
    esc = next(block for block in selection["blocks"] if block["id"] == "esc")
    assert esc["exact_part"] == ""
    assert "BLHeli_32-compatible" in esc["part_search_query"]

    raw = compile_pattern_architecture(DRONE_PROMPT, selection)
    architecture = raw["architecture"]
    esc_component = next(item for item in architecture["components"] if item["id"] == "esc")
    esc_material = next(item for item in architecture["materials"] if item["id"] == esc_component["part_id"])
    battery_component = next(item for item in architecture["components"] if item["id"] == "operating_source")
    battery_material = next(item for item in architecture["materials"] if item["id"] == battery_component["part_id"])

    assert esc_component["exact_part"] == ""
    assert esc_material["exact_part"] == ""
    assert "BLHeli_32-compatible" in esc_component["part_search_query"]
    assert battery_component["exact_part"] == ""
    assert battery_material["exact_part"] == ""
    assert "battery" in battery_component["part_search_query"].lower()
    assert "protected" not in battery_component["part_search_query"].lower()
    assert "4s" in battery_component["part_search_query"].lower()

    normalized = service.normalize_architecture_response(raw)
    normalized_esc = next(item for item in normalized["architecture"]["components"] if item["id"] == "esc")
    normalized_battery = next(item for item in normalized["architecture"]["components"] if item["id"] == "operating_source")
    assert normalized_esc["exact_part"] == ""
    assert normalized_esc["normalized_identity"]["exact_product"] == ""
    assert "BLHeli_32-compatible" in normalized_esc["part_search_query"]
    assert normalized_battery["exact_part"] == ""
    assert normalized_battery["normalized_identity"]["exact_product"] == ""
    assert "battery" in normalized_battery["part_search_query"].lower()

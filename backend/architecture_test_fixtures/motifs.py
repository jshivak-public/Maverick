"""Composable electronic motifs used by the 75-archetype catalog."""

from __future__ import annotations

from typing import Any

from .builder import ArchitectureBuilder, InterfaceRef, stable_id


def _has_component(builder: ArchitectureBuilder, component_id: str) -> bool:
    try:
        builder.component(component_id)
    except (KeyError, StopIteration):
        return False
    return True


def add_power_source(
    builder: ArchitectureBuilder,
    *,
    voltage_v: float,
    current_a: float = 8.0,
    external: bool = False,
) -> str:
    capabilities = ["provides_power", "energy_storage" if not external else "external_interface"]
    builder.add_component(
        "source",
        "External regulated source" if external else "Selected energy source",
        "Power Source",
        "Provides operating energy to the live architecture.",
        capabilities=capabilities,
        layer="power",
        voltage_v=voltage_v,
        continuous_rating_a=current_a,
        exact_part=f"Fixture {voltage_v:g} V source",
        self_powered=True,
        metadata={"actual_energy_source_present": True, "external": external},
    )
    builder.add_interface(
        "source", "positive output", "resource", "output",
        interface_id="source_positive", current_role="positive_output",
        voltage_domain=voltage_v, pin="+",
    )
    builder.add_interface(
        "source", "return output", "resource", "bidirectional",
        interface_id="source_return", current_role="return",
        voltage_domain=0.0, pin="-",
    )
    return "source"


def add_protection(
    builder: ArchitectureBuilder,
    *,
    voltage_v: float,
    current_a: float = 5.0,
    blade: bool = False,
) -> str:
    label = "Automotive blade fuse" if blade else "Inline overcurrent fuse"
    builder.add_component(
        "fuse", label, "Protection / Power Distribution",
        "Series overcurrent protection in the positive supply path.",
        capabilities=["overcurrent_protection", "power_distribution", "passive"],
        layer="power", active=False, passive=True, voltage_v=voltage_v,
        continuous_rating_a=current_a, exact_part=f"Fixture {current_a:g} A fuse",
        requires_positive=False, requires_return=False,
        metadata={"moving_part": False, "blade_is_fuse_element": blade},
    )
    builder.add_interface(
        "fuse", "fuse input", "resource", "input",
        interface_id="fuse_positive_in", current_role="positive_input",
        voltage_domain=voltage_v, pin="IN",
    )
    builder.add_interface(
        "fuse", "fused output", "resource", "output",
        interface_id="fuse_positive_out", current_role="positive_output",
        voltage_domain=voltage_v, pin="OUT",
    )
    builder.connect(
        "source_to_fuse", builder.interface("source", "positive_output"),
        builder.interface("fuse", "positive_input"), kind="resource",
        classification="positive_power", net_id="source_raw_positive",
        signal_role="positive_supply", source_pin="+", target_pin="IN",
    )
    return "fuse"


def add_regulator(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    *,
    input_voltage_v: float,
    output_voltage_v: float,
    current_a: float = 3.0,
) -> str:
    builder.add_component(
        "regulator", "DC power converter", "Regulator",
        "Converts the protected raw rail into the logic rail.",
        capabilities=["consumes_power", "provides_power", "power_conversion"],
        layer="power", voltage_v=output_voltage_v, current_a=0.05,
        continuous_rating_a=current_a,
        exact_part=f"Fixture {input_voltage_v:g} V to {output_voltage_v:g} V converter",
        metadata={"input_voltage_v": input_voltage_v, "output_voltage_v": output_voltage_v},
    )
    builder.add_interface(
        "regulator", "raw positive input", "resource", "input",
        interface_id="regulator_positive_in", current_role="positive_input",
        voltage_domain=input_voltage_v, pin="VIN",
    )
    builder.add_interface(
        "regulator", "regulated positive output", "resource", "output",
        interface_id="regulator_positive_out", current_role="positive_output",
        voltage_domain=output_voltage_v, pin="VOUT",
    )
    builder.add_interface(
        "regulator", "common return", "resource", "bidirectional",
        interface_id="regulator_return", current_role="return",
        voltage_domain=0.0, pin="GND",
    )
    builder.connect(
        "protected_to_regulator", builder.interface(positive_source, "positive_output"),
        builder.interface("regulator", "positive_input"), kind="resource",
        classification="positive_power", net_id="protected_raw_positive",
        signal_role="positive_supply",
    )
    builder.connect(
        "source_return_to_regulator", builder.interface(return_source, "return"),
        builder.interface("regulator", "return"), kind="resource",
        classification="ground_return", net_id="common_return",
        signal_role="return",
    )
    return "regulator"


def add_powered_component(
    builder: ArchitectureBuilder,
    component_id: str,
    label: str,
    category: str,
    role: str,
    *,
    voltage_v: float,
    current_a: float,
    capabilities: list[str],
    layer: str,
    exact_part: str | None = None,
    optional: bool = False,
    metadata: dict[str, Any] | None = None,
) -> str:
    component_id = builder.add_component(
        component_id, label, category, role,
        capabilities=["consumes_power", *capabilities], layer=layer,
        voltage_v=voltage_v, current_a=current_a, optional=optional,
        exact_part=exact_part or f"Fixture {label}", metadata=metadata,
    )
    builder.add_interface(
        component_id, "positive supply input", "resource", "input",
        interface_id=f"{component_id}_positive", current_role="positive_input",
        voltage_domain=voltage_v, pin="VCC",
    )
    builder.add_interface(
        component_id, "return reference", "resource", "input",
        interface_id=f"{component_id}_return", current_role="return",
        voltage_domain=0.0, pin="GND",
    )
    return component_id


def connect_power(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    target: str,
    *,
    rail_name: str = "logic",
) -> None:
    builder.connect(
        f"{positive_source}_to_{target}_positive",
        builder.interface(positive_source, "positive_output"),
        builder.interface(target, "positive_input"),
        kind="resource", classification="positive_power",
        net_id=f"{rail_name}_positive", signal_role="positive_supply",
    )
    builder.connect(
        f"{return_source}_to_{target}_return",
        builder.interface(return_source, "return"),
        builder.interface(target, "return"),
        kind="resource", classification="ground_return",
        net_id="common_return", signal_role="return",
    )


def add_controller(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    *,
    voltage_v: float,
) -> str:
    add_powered_component(
        builder, "controller", "Main controller", "Controller",
        "Coordinates sensing, communication, and output behavior.",
        voltage_v=voltage_v, current_a=0.18,
        capabilities=["controller", "protocol_host"], layer="compute",
    )
    connect_power(builder, positive_source, return_source, "controller")
    return "controller"


def add_dry_contact(builder: ArchitectureBuilder, component_id: str = "endpoint") -> str:
    builder.add_component(
        component_id, "Dry-contact input", "Sensor",
        "Passive contact closure sensed by a controller pull-up.",
        capabilities=["sensor", "dry_contact", "passive"], layer="sensor",
        active=False, passive=True, exact_part="Fixture dry-contact reed switch",
        requires_positive=False, requires_return=False,
    )
    builder.add_interface(
        component_id, "contact terminal A", "signal", "passive",
        interface_id=f"{component_id}_contact_a", signal_role="contact_a", pin="NO",
    )
    builder.add_interface(
        component_id, "contact terminal B", "signal", "passive",
        interface_id=f"{component_id}_contact_b", signal_role="contact_b", pin="COM",
    )
    builder.add_interface(
        "controller", "contact sense input", "signal", "input",
        interface_id="controller_contact_input", signal_role="gpio_input", pin="GPIO_IN",
    )
    builder.add_interface(
        "controller", "contact reference", "resource", "bidirectional",
        interface_id="controller_contact_return", current_role="return", pin="GND",
    )
    builder.connect(
        "contact_signal", builder.interface(component_id, "contact_a"),
        InterfaceRef("controller", "controller_contact_input"), kind="signal",
        classification="digital_control", net_id="contact_signal",
        signal_role="gpio", source_pin="NO", target_pin="GPIO_IN",
    )
    builder.connect(
        "contact_return", builder.interface(component_id, "contact_b"),
        InterfaceRef("controller", "controller_contact_return"), kind="resource",
        classification="ground_return", net_id="common_return",
        signal_role="return", source_pin="COM", target_pin="GND",
    )
    return component_id


def add_protocol_endpoint(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    *,
    component_id: str = "endpoint",
    label: str = "Peripheral endpoint",
    category: str = "Sensor",
    voltage_v: float = 5.0,
    capability: str = "sensor",
    current_a: float = 0.08,
) -> str:
    add_powered_component(
        builder, component_id, label, category,
        "Powered protocol endpoint in the functional data path.",
        voltage_v=voltage_v, current_a=current_a,
        capabilities=[capability, "protocol_device"], layer="sensor" if capability == "sensor" else "communication",
    )
    connect_power(builder, positive_source, return_source, component_id)
    return component_id


def connect_spi(
    builder: ArchitectureBuilder,
    host: str,
    device: str,
    *,
    bus_id: str = "spi_bus",
    cs_name: str | None = None,
) -> None:
    bus_id = stable_id(bus_id)
    cs_name = stable_id(cs_name or f"cs_{device}")
    signal_specs = (
        ("sck", host, "output", device, "input"),
        ("mosi", host, "output", device, "input"),
        ("miso", device, "output", host, "input"),
        ("cs", host, "output", device, "input"),
    )
    for role, source_id, source_direction, target_id, target_direction in signal_specs:
        suffix = cs_name if role == "cs" else role
        source_interface = builder.add_interface(
            source_id, f"SPI {role.upper()}", "data", source_direction,
            interface_id=f"{source_id}_{suffix}_{'out' if source_direction == 'output' else 'in'}",
            protocol="SPI", bus_id=bus_id, signal_role=role,
            companions=["sck", "mosi", "miso", "cs"], pin=suffix.upper(),
        )
        target_interface = builder.add_interface(
            target_id, f"SPI {role.upper()}", "data", target_direction,
            interface_id=f"{target_id}_{suffix}_{'in' if target_direction == 'input' else 'out'}",
            protocol="SPI", bus_id=bus_id, signal_role=role,
            companions=["sck", "mosi", "miso", "cs"], pin=suffix.upper(),
        )
        net_id = f"{bus_id}_{suffix if role == 'cs' else role}"
        builder.add_net(net_id, kind="data", protocol="SPI", metadata={"bus_id": bus_id, "signal_role": role})
        builder.connect(
            f"{bus_id}_{device}_{role}", source_interface, target_interface,
            kind="data", classification="spi", protocol="SPI",
            net_id=net_id, bus_id=bus_id, signal_role=role,
        )


def connect_i2c(
    builder: ArchitectureBuilder,
    host: str,
    device: str,
    positive_source: str,
    *,
    bus_id: str = "i2c_bus",
    address: str = "0x40",
) -> None:
    bus_id = stable_id(bus_id)
    builder.component(device)["protocol_metadata"] = {"i2c_address": address}
    for role, host_direction, device_direction in (("sda", "bidirectional", "bidirectional"), ("scl", "output", "input")):
        host_if = builder.add_interface(
            host, f"I2C {role.upper()}", "data", host_direction,
            interface_id=f"{host}_{bus_id}_{role}", protocol="I2C",
            bus_id=bus_id, signal_role=role, companions=["sda", "scl"], pin=role.upper(),
        )
        device_if = builder.add_interface(
            device, f"I2C {role.upper()}", "data", device_direction,
            interface_id=f"{device}_{bus_id}_{role}", protocol="I2C",
            bus_id=bus_id, signal_role=role, companions=["sda", "scl"], pin=role.upper(),
        )
        net_id = f"{bus_id}_{role}"
        builder.add_net(
            net_id, kind="data", protocol="I2C",
            metadata={"bus_id": bus_id, "signal_role": role, "pullups_present": True},
        )
        builder.connect(
            f"{bus_id}_{device}_{role}", host_if, device_if,
            kind="data", classification="i2c", protocol="I2C",
            net_id=net_id, bus_id=bus_id, signal_role=role,
        )

    if not _has_component(builder, "i2c_pullups"):
        builder.add_component(
            "i2c_pullups", "I2C pull-up resistor pair", "Passive",
            "Provides one pull-up pair for the shared I2C bus.",
            capabilities=["passive", "bus_biasing", "i2c_pullups"],
            layer="communication", active=False, passive=True,
            exact_part="Fixture 4.7 kohm pull-up resistor pair",
            requires_positive=False, requires_return=False,
            metadata={"bus_id": bus_id, "pullups_present": True},
        )
        rail_if = builder.add_interface(
            "i2c_pullups", "pull-up rail", "resource", "input",
            interface_id="i2c_pullups_rail", current_role="positive_input", pin="VPU",
        )
        builder.connect(
            "i2c_pullups_to_rail", builder.interface(positive_source, "positive_output"),
            rail_if, kind="resource", classification="positive_power",
            net_id="logic_positive", signal_role="bus_bias",
        )
        for role in ("sda", "scl"):
            pull_if = builder.add_interface(
                "i2c_pullups", f"{role.upper()} pull-up", "data", "passive",
                interface_id=f"i2c_pullups_{role}", protocol="I2C",
                bus_id=bus_id, signal_role=f"pullup_{role}", pin=role.upper(),
            )
            host_if = InterfaceRef(host, f"{host}_{bus_id}_{role}")
            builder.connect(
                f"i2c_pullups_{role}_tap", pull_if, host_if,
                kind="data", classification="bus_bias", protocol="I2C",
                net_id=f"{bus_id}_{role}", bus_id=bus_id,
                signal_role=f"pullup_{role}",
            )


def connect_uart(builder: ArchitectureBuilder, host: str, device: str, *, bus_id: str = "uart_bus") -> None:
    pairs = ((host, "tx", device, "rx"), (device, "tx", host, "rx"))
    for source_id, source_role, target_id, target_role in pairs:
        source_if = builder.add_interface(
            source_id, f"UART {source_role.upper()}", "data", "output",
            interface_id=f"{source_id}_uart_{source_role}", protocol="UART",
            bus_id=bus_id, signal_role=source_role, companions=["tx", "rx"], pin=source_role.upper(),
        )
        target_if = builder.add_interface(
            target_id, f"UART {target_role.upper()}", "data", "input",
            interface_id=f"{target_id}_uart_{target_role}", protocol="UART",
            bus_id=bus_id, signal_role=target_role, companions=["tx", "rx"], pin=target_role.upper(),
        )
        builder.connect(
            f"{source_id}_tx_to_{target_id}_rx", source_if, target_if,
            kind="data", classification="uart_serial", protocol="UART",
            net_id=f"{bus_id}_{source_id}_tx", bus_id=bus_id, signal_role="tx_rx",
            metadata={"source_signal_role": "tx", "target_signal_role": "rx"},
        )


def connect_digital(builder: ArchitectureBuilder, source: str, target: str, *, pwm: bool = False) -> None:
    protocol = "PWM" if pwm else "GPIO"
    source_if = builder.add_interface(
        source, f"{protocol} output", "control", "output",
        interface_id=f"{source}_{protocol.lower()}_out", protocol=protocol,
        signal_role="pwm" if pwm else "digital_control", pin="CTRL_OUT",
    )
    target_if = builder.add_interface(
        target, f"{protocol} input", "control", "input",
        interface_id=f"{target}_{protocol.lower()}_in", protocol=protocol,
        signal_role="control_input", pin="CTRL_IN",
    )
    builder.connect(
        f"{source}_to_{target}_{protocol.lower()}", source_if, target_if,
        kind="control", classification="pwm" if pwm else "digital_control",
        protocol=protocol, net_id=f"{target}_{protocol.lower()}_control",
        signal_role="control",
    )


def connect_analog(builder: ArchitectureBuilder, source: str, target: str) -> None:
    source_if = builder.add_interface(
        source, "analog output", "signal", "output",
        interface_id=f"{source}_analog_out", protocol="ANALOG",
        signal_role="analog_output", voltage_domain="0-3.3V", pin="AOUT",
    )
    target_if = builder.add_interface(
        target, "ADC input", "signal", "input",
        interface_id=f"{target}_adc_in", protocol="ANALOG",
        signal_role="analog_input", voltage_domain="0-3.3V", pin="ADC",
        metadata={"input_range_v": [0.0, 3.3]},
    )
    builder.connect(
        f"{source}_to_{target}_analog", source_if, target_if,
        kind="signal", classification="analog_signal", protocol="ANALOG",
        net_id="analog_signal", signal_role="analog",
    )


def add_driver_chain(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    *,
    voltage_v: float,
    load_label: str = "Actuator load",
    pwm: bool = True,
    inductive: bool = True,
) -> None:
    add_powered_component(
        builder, "driver", "Power driver stage", "Driver",
        "Receives control and switches power to the actuator.",
        voltage_v=voltage_v, current_a=0.08,
        capabilities=["driver", "inductive_driver" if inductive else "load_driver"],
        layer="actuator", metadata={"flyback_protection_present": inductive},
    )
    connect_power(builder, positive_source, return_source, "driver", rail_name="load")
    builder.add_component(
        "load", load_label, "Actuator",
        "Consumes the driver's controlled output power.",
        capabilities=["consumes_power", "actuator"], layer="actuator",
        voltage_v=voltage_v, current_a=1.0, peak_current_a=2.0,
        exact_part=f"Fixture {load_label}",
    )
    builder.add_interface(
        "driver", "controlled load output", "resource", "output",
        interface_id="driver_load_output", current_role="load_output",
        voltage_domain=voltage_v, pin="OUT+",
    )
    builder.add_interface(
        "driver", "controlled load return", "resource", "output",
        interface_id="driver_load_return", current_role="load_return",
        voltage_domain=0.0, pin="OUT-",
    )
    builder.add_interface(
        "load", "driven positive input", "resource", "input",
        interface_id="load_positive", current_role="positive_input",
        voltage_domain=voltage_v, pin="+",
    )
    builder.add_interface(
        "load", "driven return input", "resource", "input",
        interface_id="load_return", current_role="return",
        voltage_domain=0.0, pin="-",
    )
    connect_digital(builder, "controller", "driver", pwm=pwm)
    builder.connect(
        "driver_to_load_output", InterfaceRef("driver", "driver_load_output"),
        InterfaceRef("load", "load_positive"), kind="resource",
        classification="positive_power", net_id="controlled_load_positive",
        signal_role="load_output",
    )
    builder.connect(
        "driver_to_load_return", InterfaceRef("driver", "driver_load_return"),
        InterfaceRef("load", "load_return"), kind="resource",
        classification="ground_return", net_id="controlled_load_return",
        signal_role="load_return",
    )
    if inductive:
        builder.component("driver")["capabilities"].append("flyback_protection")


def connect_mechanical_drive(builder: ArchitectureBuilder, source: str = "load") -> None:
    builder.add_component(
        "mechanism", "Mechanical driven element", "Mechanical Load",
        "Receives shaft/linkage motion from the actuator.",
        capabilities=["mechanical_structure"], layer="mechanical",
        active=False, mechanical_only=True, exact_part="Fixture mechanical load",
        requires_positive=False, requires_return=False,
    )
    source_if = builder.add_interface(
        source, "mechanical output", "mechanical", "output",
        interface_id=f"{source}_mechanical_out", signal_role="shaft", pin="SHAFT",
    )
    target_if = builder.add_interface(
        "mechanism", "mechanical input", "mechanical", "input",
        interface_id="mechanism_mechanical_in", signal_role="shaft", pin="HUB",
    )
    builder.connect(
        "load_to_mechanism", source_if, target_if,
        kind="mechanical", classification="mechanical", net_id="mechanical_shaft",
        signal_role="shaft",
    )


def add_can_path(
    builder: ArchitectureBuilder,
    positive_source: str,
    return_source: str,
    *,
    termination: bool = False,
) -> None:
    add_powered_component(
        builder, "transceiver", "Physical CAN transceiver", "Communication / CAN Transceiver",
        "Translates controller logic into the CAN differential physical layer.",
        voltage_v=5.0, current_a=0.06,
        capabilities=["physical_transceiver", "protocol_device"], layer="communication",
    )
    connect_power(builder, positive_source, return_source, "transceiver")
    builder.add_component(
        "connector", "CAN bus connector", "Connector",
        "External CANH/CANL interface.",
        capabilities=["connector", "external_interface"], layer="communication",
        active=False, passive=True, exact_part="Fixture two-wire CAN connector",
        requires_positive=False, requires_return=False,
    )
    endpoints = {
        "tx": (
            builder.add_interface("controller", "CAN TX", "data", "output", interface_id="controller_can_tx", protocol="CAN", bus_id="can_bus", signal_role="txcan", pin="TXCAN"),
            builder.add_interface("transceiver", "CAN TX input", "data", "input", interface_id="transceiver_can_tx", protocol="CAN", bus_id="can_bus", signal_role="txcan", pin="TXD"),
        ),
        "rx": (
            builder.add_interface("transceiver", "CAN RX output", "data", "output", interface_id="transceiver_can_rx", protocol="CAN", bus_id="can_bus", signal_role="rxcan", pin="RXD"),
            builder.add_interface("controller", "CAN RX", "data", "input", interface_id="controller_can_rx", protocol="CAN", bus_id="can_bus", signal_role="rxcan", pin="RXCAN"),
        ),
        "canh": (
            builder.add_interface("transceiver", "CANH", "data", "bidirectional", interface_id="transceiver_canh", protocol="CAN", bus_id="can_bus", signal_role="canh", pin="CANH"),
            builder.add_interface("connector", "CANH", "data", "bidirectional", interface_id="connector_canh", protocol="CAN", bus_id="can_bus", signal_role="canh", pin="CANH"),
        ),
        "canl": (
            builder.add_interface("transceiver", "CANL", "data", "bidirectional", interface_id="transceiver_canl", protocol="CAN", bus_id="can_bus", signal_role="canl", pin="CANL"),
            builder.add_interface("connector", "CANL", "data", "bidirectional", interface_id="connector_canl", protocol="CAN", bus_id="can_bus", signal_role="canl", pin="CANL"),
        ),
    }
    for role, (source_if, target_if) in endpoints.items():
        builder.connect(
            f"can_{role}", source_if, target_if,
            kind="data", classification="differential_data" if role in {"canh", "canl"} else "can_logic",
            protocol="CAN", net_id=f"can_bus_{role}", bus_id="can_bus", signal_role=role,
        )
    if termination:
        builder.add_component(
            "termination", "Optional CAN termination", "Passive",
            "Optional end-of-bus resistor spanning CANH and CANL.",
            capabilities=["passive", "bus_termination", "optional_addon"],
            layer="communication", optional=True, active=False, passive=True,
            exact_part="Fixture 120 ohm termination resistor",
            requires_positive=False, requires_return=False,
            constraints=[{"across_nets": ["can_bus_canh", "can_bus_canl"]}],
        )
        term_h = builder.add_interface("termination", "terminal H", "data", "passive", interface_id="termination_h", protocol="CAN", bus_id="can_bus", signal_role="canh", pin="1")
        term_l = builder.add_interface("termination", "terminal L", "data", "passive", interface_id="termination_l", protocol="CAN", bus_id="can_bus", signal_role="canl", pin="2")
        builder.connect("termination_to_canh", term_h, InterfaceRef("connector", "connector_canh"), kind="data", classification="termination", protocol="CAN", net_id="can_bus_canh", bus_id="can_bus", signal_role="canh", optional=True)
        builder.connect("termination_to_canl", term_l, InterfaceRef("connector", "connector_canl"), kind="data", classification="termination", protocol="CAN", net_id="can_bus_canl", bus_id="can_bus", signal_role="canl", optional=True)


def add_rs485_path(builder: ArchitectureBuilder, positive_source: str, return_source: str) -> None:
    add_powered_component(
        builder, "transceiver", "RS-485 transceiver", "Communication / RS-485 Transceiver",
        "Bridges UART logic to the RS-485 differential pair.",
        voltage_v=5.0, current_a=0.05,
        capabilities=["physical_transceiver", "protocol_device"], layer="communication",
    )
    connect_power(builder, positive_source, return_source, "transceiver")
    builder.add_component(
        "connector", "RS-485 network connector", "Connector",
        "External differential pair connector.", capabilities=["connector", "external_interface"],
        layer="communication", active=False, passive=True,
        exact_part="Fixture RS-485 connector", requires_positive=False, requires_return=False,
    )
    connect_uart(builder, "controller", "transceiver", bus_id="rs485_logic")
    de_source = builder.add_interface("controller", "RS-485 direction output", "control", "output", interface_id="controller_rs485_de", protocol="RS-485", signal_role="direction_enable", pin="DE")
    de_target = builder.add_interface("transceiver", "driver enable", "control", "input", interface_id="transceiver_rs485_de", protocol="RS-485", signal_role="direction_enable", pin="DE/RE")
    builder.connect("rs485_direction", de_source, de_target, kind="control", classification="digital_control", protocol="RS-485", net_id="rs485_direction", bus_id="rs485_bus", signal_role="direction")
    for role in ("a", "b"):
        transceiver_if = builder.add_interface("transceiver", f"RS-485 {role.upper()}", "data", "bidirectional", interface_id=f"transceiver_rs485_{role}", protocol="RS-485", bus_id="rs485_bus", signal_role=role, pin=role.upper())
        connector_if = builder.add_interface("connector", f"RS-485 {role.upper()}", "data", "bidirectional", interface_id=f"connector_rs485_{role}", protocol="RS-485", bus_id="rs485_bus", signal_role=role, pin=role.upper())
        builder.connect(f"rs485_{role}", transceiver_if, connector_if, kind="data", classification="differential_data", protocol="RS-485", net_id=f"rs485_bus_{role}", bus_id="rs485_bus", signal_role=role)


def add_usb_path(
    builder: ArchitectureBuilder,
    *,
    device_label: str = "USB peripheral",
    usb_c: bool = True,
) -> None:
    builder.add_component(
        "endpoint", device_label, "Communication / USB Device",
        "USB-powered protocol device.",
        capabilities=["consumes_power", "protocol_device"], layer="communication",
        voltage_v=5.0, current_a=0.15, exact_part=f"Fixture {device_label}",
    )
    signals = (
        ("vbus", "resource", "output", "input", "positive_power"),
        ("gnd", "resource", "bidirectional", "input", "ground_return"),
        ("dplus", "data", "bidirectional", "bidirectional", "usb_data"),
        ("dminus", "data", "bidirectional", "bidirectional", "usb_data"),
    )
    for role, kind, host_direction, device_direction, classification in signals:
        current_role = "positive_output" if role == "vbus" else "return" if role == "gnd" else None
        target_current_role = "positive_input" if role == "vbus" else "return" if role == "gnd" else None
        host_if = builder.add_interface("controller", f"USB {role.upper()}", kind, host_direction, interface_id=f"controller_usb_{role}", protocol="USB", bus_id="usb_bus", signal_role=role, current_role=current_role, pin=role.upper())
        endpoint_if = builder.add_interface("endpoint", f"USB {role.upper()}", kind, device_direction, interface_id=f"endpoint_usb_{role}", protocol="USB", bus_id="usb_bus", signal_role=role, current_role=target_current_role, pin=role.upper())
        builder.connect(f"usb_{role}", host_if, endpoint_if, kind=kind, classification=classification, protocol="USB", net_id=f"usb_bus_{role}", bus_id="usb_bus", signal_role=role)
    if usb_c:
        host_if = builder.add_interface("controller", "USB-C CC source", "control", "output", interface_id="controller_usb_cc", protocol="USB", bus_id="usb_bus", signal_role="cc", pin="CC")
        device_if = builder.add_interface("endpoint", "USB-C CC sink", "control", "input", interface_id="endpoint_usb_cc", protocol="USB", bus_id="usb_bus", signal_role="cc", pin="CC")
        builder.connect("usb_cc", host_if, device_if, kind="control", classification="usb_configuration", protocol="USB", net_id="usb_bus_cc", bus_id="usb_bus", signal_role="cc")


def add_rf_link(builder: ArchitectureBuilder, positive_source: str, return_source: str, *, protocol: str = "RF") -> None:
    add_powered_component(
        builder, "transceiver", f"{protocol} radio", "Communication / RF Transceiver",
        "Exchanges data with the controller and sends it over a non-conductive air link.",
        voltage_v=5.0, current_a=0.12,
        capabilities=["physical_transceiver", "rf_transceiver"], layer="communication",
    )
    connect_power(builder, positive_source, return_source, "transceiver")
    connect_uart(builder, "controller", "transceiver", bus_id="radio_host_bus")
    builder.add_component(
        "external_peer", "Remote wireless peer", "External Interface",
        "Self-powered remote endpoint reached over the air.",
        capabilities=["external_interface", "self_powered"], layer="communication",
        active=True, self_powered=True, exact_part="Fixture external wireless peer",
        requires_positive=False, requires_return=False,
    )
    radio_if = builder.add_interface("transceiver", "antenna air interface", "rf", "bidirectional", interface_id="transceiver_rf", protocol=protocol, signal_role="air_link", pin="ANT")
    peer_if = builder.add_interface("external_peer", "wireless air interface", "rf", "bidirectional", interface_id="external_peer_rf", protocol=protocol, signal_role="air_link", pin="AIR")
    builder.connect("wireless_air_link", radio_if, peer_if, kind="rf", classification="rf_wireless", protocol=protocol, net_id="wireless_air_link", bus_id="wireless_link", signal_role="air_link", metadata={"conductive": False})


def add_audio_chain(builder: ArchitectureBuilder, positive_source: str, return_source: str) -> None:
    builder.add_component(
        "signal_source", "Audio source", "External Interface",
        "Self-powered source of line-level audio.",
        capabilities=["external_interface", "self_powered"], layer="sensor",
        self_powered=True, exact_part="Fixture audio source",
        requires_positive=False, requires_return=False,
    )
    add_powered_component(
        builder, "driver", "Audio amplifier", "Driver / Audio Amplifier",
        "Amplifies the audio signal into speaker drive power.",
        voltage_v=5.0, current_a=0.5,
        capabilities=["driver", "audio_amplifier"], layer="actuator",
    )
    connect_power(builder, positive_source, return_source, "driver")
    builder.add_component(
        "load", "Speaker or headphone load", "Actuator / Audio Load",
        "Converts amplifier output into sound.",
        capabilities=["actuator", "passive"], layer="actuator",
        active=False, passive=True, exact_part="Fixture matched audio load",
        requires_positive=False, requires_return=False,
        uncertainties=(), metadata={"impedance_ohms": 8.0, "power_rating_w": 3.0},
    )
    source_if = builder.add_interface("signal_source", "line audio output", "signal", "output", interface_id="audio_source_out", protocol="ANALOG_AUDIO", signal_role="audio_signal", pin="LINE_OUT")
    amp_in = builder.add_interface("driver", "line audio input", "signal", "input", interface_id="audio_amp_in", protocol="ANALOG_AUDIO", signal_role="control_input", pin="AUDIO_IN")
    amp_out = builder.add_interface("driver", "speaker output", "resource", "output", interface_id="audio_amp_out", protocol="ANALOG_AUDIO", signal_role="load_output", current_role="load_output", pin="SPK_OUT")
    load_in = builder.add_interface("load", "speaker terminals", "resource", "input", interface_id="audio_load_in", protocol="ANALOG_AUDIO", signal_role="audio_load", current_role="positive_input", pin="+/-")
    builder.connect("audio_source_to_amp", source_if, amp_in, kind="signal", classification="analog_signal", protocol="ANALOG_AUDIO", net_id="audio_line", signal_role="audio")
    builder.connect("audio_amp_to_load", amp_out, load_in, kind="resource", classification="audio_power", protocol="ANALOG_AUDIO", net_id="audio_output", signal_role="load_output")


def add_support_items(builder: ArchitectureBuilder) -> None:
    builder.add_component(
        "protoboard", "Assembly protoboard", "Assembly Support",
        "Physical assembly platform, not an operating electrical subsystem.",
        capabilities=["assembly_support"], layer="support", active=False,
        support_only=True, exact_part="Fixture protoboard",
        requires_positive=False, requires_return=False,
    )
    builder.add_component(
        "multimeter", "Digital multimeter", "Tool",
        "Bench measurement tool used only during build and test.",
        capabilities=["bench_tool"], layer="support", active=False,
        tool_only=True, exact_part="Fixture multimeter",
        requires_positive=False, requires_return=False,
    )


def compile_archetype(spec: Any) -> dict[str, Any]:
    """Compile one declarative catalog record into a complete architecture."""

    features = set(spec.features)
    raw_voltage = 12.0 if ({"automotive", "motor", "power_conversion"} & features or spec.family in {"actuation", "power"}) else 5.0
    logic_voltage = 5.0
    builder = ArchitectureBuilder(spec.slug, spec.name, spec.domain)
    add_power_source(builder, voltage_v=raw_voltage, current_a=12.0 if "motor" in features else 6.0, external="external_source" in features)
    add_protection(builder, voltage_v=raw_voltage, current_a=5.0, blade="blade_fuse" in features)
    positive_source = "fuse"
    return_source = "source"
    if raw_voltage != logic_voltage or "power_conversion" in features:
        positive_source = add_regulator(
            builder, positive_source, return_source,
            input_voltage_v=raw_voltage, output_voltage_v=logic_voltage, current_a=3.0,
        )
        return_source = "regulator"
    add_controller(builder, positive_source, return_source, voltage_v=logic_voltage)

    protocol = (spec.protocol or "").lower()
    if spec.family == "actuation" or "actuator" in features:
        add_driver_chain(
            builder, "fuse" if raw_voltage > logic_voltage else positive_source,
            "source" if raw_voltage > logic_voltage else return_source,
            voltage_v=raw_voltage, load_label=spec.load_label or "Actuator load",
            pwm="non_pwm_control" not in features, inductive="non_inductive" not in features,
        )
        if "mechanical" in features or "motor" in features:
            connect_mechanical_drive(builder)
        if "led" in features:
            builder.component("driver")["capabilities"].extend(
                ["led_current_limiting", "regulated_led_driver"]
            )
            builder.component("load")["requires_current_limiting"] = True
    elif spec.family == "audio":
        add_audio_chain(builder, positive_source, return_source)
    elif protocol == "can":
        add_can_path(builder, positive_source, return_source, termination="termination" in features)
    elif protocol == "rs485":
        add_rs485_path(builder, positive_source, return_source)
    elif protocol == "usb":
        add_usb_path(builder, device_label=spec.endpoint_label or "USB peripheral", usb_c="usb_legacy" not in features)
    elif protocol in {"rf", "ble", "lora", "wifi", "cellular", "gnss", "infrared"}:
        add_rf_link(builder, positive_source, return_source, protocol=protocol.upper())
    else:
        if "dry_contact" in features:
            add_dry_contact(builder)
        else:
            endpoint_category = "Storage" if "storage" in features else "Display" if "display" in features else "Sensor"
            endpoint_capability = "storage" if "storage" in features else "display" if "display" in features else "sensor"
            add_protocol_endpoint(
                builder, positive_source, return_source,
                label=spec.endpoint_label or f"{spec.name} endpoint",
                category=endpoint_category, voltage_v=logic_voltage,
                capability=endpoint_capability,
            )
            if protocol == "spi":
                connect_spi(builder, "controller", "endpoint")
            elif protocol == "i2c":
                connect_i2c(builder, "controller", "endpoint", positive_source)
            elif protocol == "uart":
                connect_uart(builder, "controller", "endpoint")
            elif protocol == "analog":
                connect_analog(builder, "endpoint", "controller")
            else:
                connect_digital(builder, "endpoint", "controller")

        if "shared_spi" in features:
            add_protocol_endpoint(
                builder, positive_source, return_source,
                component_id="storage", label="Shared-bus storage", category="Storage",
                voltage_v=logic_voltage, capability="storage",
            )
            connect_spi(builder, "controller", "storage", cs_name="cs_storage")

    if "charger" in features:
        builder.add_component(
            "charger", "Battery charger", "Power / Charger",
            "Charges the source only in charging mode and is not the operating energy source.",
            capabilities=["battery_charging", "external_interface"], layer="power",
            active=False, support_only=True, exact_part="Fixture battery charger",
            requires_positive=False, requires_return=False,
            metadata={"operating_path": False, "charging_only": True},
        )
    if "optional_addon" in features:
        builder.add_component(
            "optional_addon", "Optional accessory", "Optional Add-on",
            "Optional feature that is absent from the required base graph.",
            capabilities=["optional_addon"], layer="support", optional=True,
            active=False, support_only=True, exact_part="Fixture optional accessory",
            requires_positive=False, requires_return=False,
        )
    if "support_items" in features:
        add_support_items(builder)

    builder.add_build_test("first_power_test", "controller", "Measure rails during first power-up")
    builder.annotate(
        archetype_id=spec.slug,
        archetype_name=spec.name,
        archetype_family=spec.family,
        archetype_features=sorted(features),
        prompt_fixture=f"Design a {spec.name.lower()}.",
    )
    return builder.build()

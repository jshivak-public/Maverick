"""Declarative 75-archetype regression catalog.

Each record selects reusable graph motifs and a single-fault mutation.  The
records intentionally contain no components or connections themselves.
"""

from __future__ import annotations

from dataclasses import dataclass

from .builder import stable_id


@dataclass(frozen=True)
class ArchetypeSpec:
    slug: str
    name: str
    domain: str
    family: str
    protocol: str | None
    mutation: str
    features: tuple[str, ...] = ()
    endpoint_label: str | None = None
    load_label: str | None = None


def _spec(
    name: str,
    domain: str,
    family: str,
    protocol: str | None,
    mutation: str,
    *features: str,
    endpoint: str | None = None,
    load: str | None = None,
) -> ArchetypeSpec:
    return ArchetypeSpec(
        slug=stable_id(name),
        name=name,
        domain=domain,
        family=family,
        protocol=protocol,
        mutation=mutation,
        features=tuple(features),
        endpoint_label=endpoint,
        load_label=load,
    )


ARCHETYPE_SPECS: tuple[ArchetypeSpec, ...] = (
    # Embedded and IoT (1-15)
    _spec("Temperature data logger", "embedded_iot", "embedded", "i2c", "missing_return", "storage", endpoint="Temperature sensor and logger"),
    _spec("Weather station", "embedded_iot", "embedded", "i2c", "missing_scl", endpoint="Weather sensor"),
    _spec("Air-quality monitor", "embedded_iot", "embedded", "i2c", "missing_sda", endpoint="Air-quality sensor"),
    _spec("Soil-moisture irrigation controller", "embedded_iot", "actuation", "analog", "driver_missing_control", "actuator", "motor", load="Irrigation valve"),
    _spec("Water-leak alarm", "embedded_iot", "actuation", "gpio", "driver_missing_output", "actuator", load="Alarm sounder"),
    _spec("Door occupancy indicator", "embedded_iot", "embedded", "gpio", "missing_return", "dry_contact", "display", endpoint="Door reed contact"),
    _spec("Smart lock", "embedded_iot", "actuation", "pwm", "driver_missing_power", "actuator", "mechanical", load="Lock solenoid"),
    _spec("RFID access controller", "embedded_iot", "embedded", "spi", "missing_sck", endpoint="RFID reader"),
    _spec("NFC reader", "embedded_iot", "embedded", "i2c", "missing_scl", endpoint="NFC reader"),
    _spec("BLE beacon", "embedded_iot", "communication", "ble", "rf_conductive", endpoint="BLE radio"),
    _spec("GPS tracker", "embedded_iot", "embedded", "uart", "uart_tx_to_tx", endpoint="GPS receiver"),
    _spec("LoRa remote sensor", "embedded_iot", "communication", "lora", "rf_conductive", endpoint="LoRa radio"),
    _spec("Wi-Fi relay controller", "embedded_iot", "actuation", "wifi", "driver_missing_control", "actuator", load="Relay-switched load"),
    _spec("SPI microSD sensor logger", "embedded_iot", "embedded", "spi", "missing_sck", "storage", endpoint="microSD storage module"),
    _spec("USB environmental sensor", "embedded_iot", "communication", "usb", "usb_missing_dplus", endpoint="USB environmental sensor"),

    # Robotics and actuation (16-30)
    _spec("Brushed DC motor speed controller", "robotics_actuation", "actuation", "pwm", "driver_missing_control", "actuator", "motor", "mechanical", load="Brushed DC motor"),
    _spec("BLDC motor with ESC", "robotics_actuation", "actuation", "pwm", "driver_missing_output", "actuator", "motor", "mechanical", load="BLDC motor"),
    _spec("Stepper-motor axis", "robotics_actuation", "actuation", "gpio", "driver_missing_power", "actuator", "motor", "mechanical", load="Stepper motor"),
    _spec("Servo pan-tilt mechanism", "robotics_actuation", "actuation", "pwm", "mechanical_electrical", "actuator", "motor", "mechanical", load="Pan-tilt servo"),
    _spec("Solenoid lock controller", "robotics_actuation", "actuation", "gpio", "driver_missing_output", "actuator", "mechanical", load="Lock solenoid"),
    _spec("Relay-controlled pump", "robotics_actuation", "actuation", "gpio", "driver_missing_control", "actuator", "motor", load="DC pump"),
    _spec("Temperature-controlled fan", "robotics_actuation", "actuation", "pwm", "missing_return", "actuator", "motor", load="Cooling fan"),
    _spec("PID heater controller", "robotics_actuation", "actuation", "pwm", "driver_missing_power", "actuator", "non_inductive", load="Resistive heater"),
    _spec("Multi-servo robotic arm", "robotics_actuation", "actuation", "pwm", "parallel_overload", "actuator", "motor", "mechanical", load="Servo bank"),
    _spec("Line-following robot", "robotics_actuation", "actuation", "pwm", "driver_missing_control", "actuator", "motor", "mechanical", load="Drive motor pair"),
    _spec("Differential-drive rover", "robotics_actuation", "actuation", "pwm", "driver_missing_output", "actuator", "motor", "mechanical", load="Differential motor pair"),
    _spec("Quadcopter", "robotics_actuation", "actuation", "pwm", "series_capacity", "actuator", "motor", "mechanical", load="Four-motor propulsion set"),
    _spec("Camera gimbal", "robotics_actuation", "actuation", "pwm", "mechanical_electrical", "actuator", "motor", "mechanical", load="Gimbal motor set"),
    _spec("Conveyor object counter", "robotics_actuation", "actuation", "gpio", "driver_missing_output", "actuator", "motor", "mechanical", load="Conveyor motor"),
    _spec("Load-cell dispensing system", "robotics_actuation", "actuation", "pwm", "driver_missing_control", "actuator", "motor", "mechanical", load="Dispensing actuator"),

    # Power and energy (31-45)
    _spec("Li-ion battery monitor", "power_energy", "power", "analog", "holder_without_battery", "power_conversion", endpoint="Battery monitor front end"),
    _spec("Single-cell Li-ion charger", "power_energy", "power", "analog", "charger_operating_path", "charger", endpoint="Charge-status monitor"),
    _spec("Multi-cell BMS system", "power_energy", "power", "analog", "missing_return", "power_conversion", endpoint="BMS measurement front end"),
    _spec("Solar-panel monitor", "power_energy", "power", "analog", "missing_positive", "external_source", endpoint="Solar measurement front end"),
    _spec("Solar battery charger", "power_energy", "power", "analog", "charger_operating_path", "charger", "external_source", endpoint="Solar charge controller"),
    _spec("12 V to 5 V embedded supply", "power_energy", "power", "analog", "series_capacity", "power_conversion", endpoint="Embedded logic load"),
    _spec("Bench-supply telemetry monitor", "power_energy", "power", "analog", "no_source", "external_source", endpoint="Supply telemetry front end"),
    _spec("Small DC UPS", "power_energy", "power", "i2c", "parallel_overload", "charger", "power_conversion", endpoint="UPS supervisor"),
    _spec("USB power bank", "power_energy", "power", "usb", "usb_missing_vbus", "charger", endpoint="USB power-bank load"),
    _spec("Current and energy logger", "power_energy", "power", "i2c", "missing_scl", endpoint="Current monitor"),
    _spec("Isolated AC mains sensor", "power_energy", "power", "analog", "voltage_incompatible", "external_source", endpoint="Isolated mains sensing front end"),
    _spec("PoE-powered embedded node", "power_energy", "power", "ethernet", "missing_positive", "power_conversion", "external_source", endpoint="PoE powered endpoint"),
    _spec("Constant-current LED driver", "power_energy", "actuation", "pwm", "led_missing_limiting", "actuator", "led", "non_inductive", load="High-power LED string"),
    _spec("Boost-converter-powered system", "power_energy", "power", "analog", "series_capacity", "power_conversion", endpoint="Boost-converter load"),
    _spec("Motor battery power-distribution system", "power_energy", "actuation", "pwm", "parallel_overload", "actuator", "motor", load="Parallel motor bank"),

    # Communications and instrumentation (46-60)
    _spec("CAN telemetry logger", "communications_instrumentation", "communication", "can", "can_missing_canl", "automotive", "blade_fuse", "termination", endpoint="Vehicle CAN connector"),
    _spec("OBD-II reader", "communications_instrumentation", "communication", "can", "can_missing_transceiver", "automotive", "blade_fuse", endpoint="OBD-II connector"),
    _spec("RS-485 sensor network", "communications_instrumentation", "communication", "rs485", "rs485_missing_pair", endpoint="RS-485 network"),
    _spec("Modbus RTU node", "communications_instrumentation", "communication", "rs485", "rs485_missing_direction", endpoint="Modbus RTU interface"),
    _spec("UART protocol bridge", "communications_instrumentation", "embedded", "uart", "uart_tx_to_tx", endpoint="UART bridge endpoint"),
    _spec("I2C sensor hub", "communications_instrumentation", "embedded", "i2c", "i2c_missing_pullups", endpoint="I2C sensor hub"),
    _spec("Shared SPI display and storage system", "communications_instrumentation", "embedded", "spi", "duplicate_cs", "display", "shared_spi", endpoint="SPI display"),
    _spec("USB-to-UART adapter", "communications_instrumentation", "communication", "usb", "usb_missing_dminus", endpoint="USB-UART bridge"),
    _spec("Ethernet sensor node", "communications_instrumentation", "embedded", "uart", "missing_return", endpoint="Ethernet controller"),
    _spec("Cellular GPS tracker", "communications_instrumentation", "communication", "cellular", "rf_conductive", endpoint="Cellular modem"),
    _spec("GNSS time server", "communications_instrumentation", "communication", "gnss", "rf_conductive", endpoint="GNSS receiver"),
    _spec("RF remote-control receiver", "communications_instrumentation", "communication", "rf", "rf_conductive", endpoint="RF receiver"),
    _spec("Infrared remote receiver", "communications_instrumentation", "communication", "infrared", "rf_conductive", endpoint="Infrared receiver"),
    _spec("Oscilloscope input front end", "communications_instrumentation", "embedded", "analog", "analog_missing_signal", endpoint="Protected analog front end"),
    _spec("Multi-channel ADC data-acquisition system", "communications_instrumentation", "embedded", "analog", "analog_missing_signal", endpoint="Multi-channel ADC front end"),

    # Audio, display, consumer, and automotive (61-75)
    _spec("Microphone audio recorder", "consumer_audio_automotive", "audio", "analog", "driver_missing_power", "storage", endpoint="Microphone input"),
    _spec("Bluetooth speaker", "consumer_audio_automotive", "audio", "ble", "driver_missing_output", endpoint="Bluetooth audio input"),
    _spec("Headphone amplifier", "consumer_audio_automotive", "audio", "analog", "driver_missing_control", endpoint="Line audio input"),
    _spec("Guitar effects pedal", "consumer_audio_automotive", "audio", "analog", "missing_return", endpoint="Instrument input"),
    _spec("Class-D speaker system", "consumer_audio_automotive", "audio", "analog", "driver_missing_output", endpoint="Class-D audio source"),
    _spec("LED matrix display", "consumer_audio_automotive", "actuation", "spi", "led_missing_limiting", "actuator", "led", "non_inductive", load="LED matrix"),
    _spec("Addressable LED strip controller", "consumer_audio_automotive", "actuation", "gpio", "driver_missing_control", "actuator", "led", "non_inductive", load="Addressable LED strip"),
    _spec("Camera module data logger", "consumer_audio_automotive", "embedded", "spi", "missing_miso", "storage", endpoint="Camera and storage endpoint"),
    _spec("E-paper status display", "consumer_audio_automotive", "embedded", "spi", "missing_cs", "display", endpoint="E-paper display"),
    _spec("Automotive instrument display", "consumer_audio_automotive", "communication", "can", "can_missing_canh", "automotive", "blade_fuse", endpoint="Instrument display CAN interface"),
    _spec("Reverse-camera interface", "consumer_audio_automotive", "embedded", "analog", "analog_missing_signal", "automotive", "blade_fuse", endpoint="Reverse-camera video front end"),
    _spec("Vehicle battery monitor", "consumer_audio_automotive", "power", "analog", "series_capacity", "automotive", "blade_fuse", endpoint="Vehicle battery measurement front end"),
    _spec("Smart doorbell", "consumer_audio_automotive", "actuation", "pwm", "driver_missing_power", "actuator", load="Doorbell chime"),
    _spec("Alarm and siren controller", "consumer_audio_automotive", "actuation", "pwm", "driver_missing_output", "actuator", load="Alarm siren"),
    _spec("Appliance controller with relays and sensors", "consumer_audio_automotive", "actuation", "gpio", "driver_missing_control", "actuator", load="Relay-switched appliance load"),
)


if len(ARCHETYPE_SPECS) != 75:
    raise AssertionError(f"Expected exactly 75 archetype specs, got {len(ARCHETYPE_SPECS)}")
if len({spec.slug for spec in ARCHETYPE_SPECS}) != len(ARCHETYPE_SPECS):
    raise AssertionError("Archetype slugs must be unique")
if len({spec.name for spec in ARCHETYPE_SPECS}) != len(ARCHETYPE_SPECS):
    raise AssertionError("Archetype names must be unique")


ARCHETYPE_BY_SLUG = {spec.slug: spec for spec in ARCHETYPE_SPECS}

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from chatbot_backend import (  # noqa: E402
    apply_design_gate,
    architecture_schema_invalid_result,
    classify_architecture_issues,
    collect_architecture_issues,
    component_kind,
    extract_requested_external_interfaces,
    is_high_current_or_moving_context,
    normalize_architecture_response,
    safe_canvas_for_generation,
    salvage_architecture_envelope,
    salvage_architecture_schema,
    validate_driver_interface_invariants,
    validate_generic_compatibility,
    validate_generic_build_readiness,
    validate_graph_cardinality_generic,
    validate_raw_architecture_schema,
    validate_interface_model,
    validate_role_paths,
)


def messages(prompt):
    return [{"role": "user", "content": prompt}]


def joined_issue_text(issues):
    return "\n".join(
        str(
            issue.get("message")
            or issue.get("problem")
            or issue.get("issue")
            or issue
        )
        if isinstance(issue, dict)
        else str(issue)
        for issue in issues
    ).lower()


def passed_requirements():
    return [
        {
            "id": "ratings_selected",
            "requirement": "Source, driver, load, wiring, and mounting ratings are selected.",
            "status": "passed",
            "reason": "The architecture lists conservative voltage/current/power/impedance ratings.",
            "related_material_ids": [],
            "related_component_ids": [],
        }
    ]


def workflow_step(component_ids, material_ids):
    return [
        {
            "order": 1,
            "title": "Assemble and test chain",
            "goal": "Build the functional path and verify the output safely.",
            "description": "Wire the listed modules in order, mount them, then test at low power first.",
            "component_ids": component_ids,
            "material_ids": material_ids,
            "connections_to_make": ["Make the listed power, signal, and mechanical connections."],
            "test": "Confirm the input path controls the output and no module overheats.",
        }
    ]


def json_with_connection(raw, connection):
    architecture = raw["architecture"]
    return {
        "architecture": {
            **architecture,
            "connections": [*architecture.get("connections", []), connection],
        }
    }


def normalize_architecture(prompt, architecture):
    result = normalize_architecture_response(
        {
            "mode": "architecture",
            "message": architecture.get("summary", "Validated draft."),
            "questions": [],
            "architecture": architecture,
        }
    )
    return result, collect_architecture_issues(result, messages(prompt))


def iphone_speaker_architecture(model="iPhone 13"):
    phone_id = model.lower().replace(" ", "_") + "_audio_source"
    material_ids = [
        "phone_audio_source",
        "lightning_audio_adapter",
        "pam8403_amplifier",
        "speaker_set",
        "usb_power_bank",
        "speaker_enclosure",
        "hookup_wire",
    ]
    component_ids = [
        phone_id,
        "lightning_audio_adapter",
        "pam8403_amplifier",
        "speaker_pair",
        "usb_power_bank",
        "speaker_enclosure",
    ]
    return {
        "title": f"Portable speaker for {model}",
        "summary": f"{model} audio feeds a Lightning audio adapter, then a PAM8403 amplifier drives matched speakers from a 5V power bank.",
        "difficulty": "Beginner",
        "estimated_build_time": "1-2 hours",
        "assumptions": ["The phone uses a user-provided Lightning to 3.5 mm audio adapter for analog line-level audio."],
        "materials": [
            {
                "id": "phone_audio_source",
                "name": f"User-provided {model}",
                "category": "Communication",
                "quantity": 1,
                "required": True,
                "exact_part": f"User-provided {model}",
                "why": "Provides the external audio source named in the request.",
                "notes": "External source; not powered by this build.",
            },
            {
                "id": "lightning_audio_adapter",
                "name": "Apple Lightning to 3.5 mm audio adapter",
                "category": "Connector",
                "quantity": 1,
                "required": True,
                "exact_part": "Apple Lightning to 3.5 mm Headphone Jack Adapter",
                "why": "Adapts the phone audio output into a line-level input for the amplifier.",
                "notes": "Analog stereo audio connector.",
            },
            {
                "id": "pam8403_amplifier",
                "name": "PAM8403 class D audio amplifier module",
                "category": "Driver",
                "quantity": 1,
                "required": True,
                "exact_part": "PAM8403 5V 2x3W Class D Audio Amplifier Module",
                "why": "Amplifies line-level audio into speaker drive power.",
                "notes": "5V supply, about 2A max, 3W per channel into 4 ohm speakers.",
            },
            {
                "id": "speaker_set",
                "name": "Matched set of two 4 ohm speakers",
                "category": "Actuator",
                "quantity": 1,
                "required": True,
                "exact_part": "Matched pair of 4 ohm 3W full-range speakers",
                "why": "Converts amplifier output into sound.",
                "notes": "4 ohm impedance, 3W rated power per speaker.",
            },
            {
                "id": "usb_power_bank",
                "name": "5V USB power bank with 2A output",
                "category": "Power Source",
                "quantity": 1,
                "required": True,
                "exact_part": "5V USB power bank rated 2A output",
                "why": "Provides isolated low-voltage power for the amplifier.",
                "notes": "5V regulated output, 2A current rating.",
            },
            {
                "id": "speaker_enclosure",
                "name": "Small MDF speaker enclosure",
                "category": "Mechanical Structure",
                "quantity": 1,
                "required": True,
                "exact_part": "Small MDF stereo speaker enclosure kit",
                "why": "Holds the speakers, amplifier, and input adapter mechanically.",
                "notes": "Mechanical mounting only; no electrical role.",
            },
            {
                "id": "hookup_wire",
                "name": "22 AWG stranded hookup wire and heat shrink",
                "category": "Wiring",
                "quantity": 1,
                "required": True,
                "exact_part": "22 AWG stranded hookup wire kit",
                "why": "Connects low-voltage power and speaker outputs safely.",
                "notes": "Rated for this small 5V 2A speaker build.",
            },
        ],
        "components": [
            {
                "id": phone_id,
                "label": f"{model} audio source",
                "type": "Communication",
                "layer": "communication",
                "role": "User-named external phone audio source.",
                "part_id": "phone_audio_source",
                "voltage": "external self-powered device",
                "interfaces": ["Lightning", "Analog audio via adapter"],
                "pins": ["Lightning audio output"],
            },
            {
                "id": "lightning_audio_adapter",
                "label": "Lightning to 3.5 mm audio adapter",
                "type": "Connector",
                "layer": "communication",
                "role": "Converts phone audio connector to analog line-level audio input.",
                "part_id": "lightning_audio_adapter",
                "voltage": "line-level audio",
                "interfaces": ["Lightning", "3.5 mm TRS", "Analog audio"],
                "pins": ["Tip", "Ring", "Sleeve"],
            },
            {
                "id": "pam8403_amplifier",
                "label": "PAM8403 Class D amplifier module",
                "type": "Driver",
                "layer": "actuator",
                "role": "Audio driver stage that powers the speaker load.",
                "part_id": "pam8403_amplifier",
                "voltage": "5V, 2A max",
                "interfaces": ["Analog audio input", "Speaker output", "Power"],
                "pins": ["L-IN", "R-IN", "5V", "GND", "L+/L-", "R+/R-"],
            },
            {
                "id": "speaker_pair",
                "label": "Matched 4 ohm speaker set",
                "type": "Actuator",
                "layer": "actuator",
                "role": "Speaker load that converts amplifier output power into sound.",
                "part_id": "speaker_set",
                "voltage": "3W per speaker, 4 ohm impedance",
                "interfaces": ["Speaker terminals"],
                "pins": ["L+", "L-", "R+", "R-"],
            },
            {
                "id": "usb_power_bank",
                "label": "5V USB power bank",
                "type": "Power Source",
                "layer": "power",
                "role": "Regulated 5V source for the amplifier module.",
                "part_id": "usb_power_bank",
                "voltage": "5V 2A output",
                "interfaces": ["USB power"],
                "pins": ["5V", "GND"],
            },
            {
                "id": "speaker_enclosure",
                "label": "Small speaker enclosure",
                "type": "Mechanical Structure",
                "layer": "mechanical",
                "role": "Mechanical box that mounts the speakers, amplifier, and input adapter.",
                "part_id": "speaker_enclosure",
                "voltage": "none",
                "interfaces": ["Mechanical"],
                "pins": [],
            },
        ],
        "connections": [
            {
                "from": phone_id,
                "to": "lightning_audio_adapter",
                "label": "Lightning analog audio",
                "interface": "Analog audio",
                "wire_kind": "data",
                "from_pin": "Lightning audio output",
                "to_pin": "Lightning plug",
                "wire": "Lightning adapter audio signal",
                "description": "The user phone feeds line-level audio into the adapter.",
            },
            {
                "from": "lightning_audio_adapter",
                "to": "pam8403_amplifier",
                "label": "Line-level audio input",
                "interface": "Analog audio",
                "wire_kind": "data",
                "from_pin": "3.5 mm TRS",
                "to_pin": "L-IN/R-IN/GND",
                "wire": "shielded stereo audio lead",
                "description": "The adapter sends low-level audio signal into the amplifier input.",
            },
            {
                "from": "usb_power_bank",
                "to": "pam8403_amplifier",
                "label": "5V amplifier power",
                "interface": "Power",
                "wire_kind": "power",
                "from_pin": "USB 5V/GND",
                "to_pin": "5V/GND",
                "wire": "5V and ground power pair",
                "description": "The power bank supplies the amplifier module only.",
            },
            {
                "from": "pam8403_amplifier",
                "to": "speaker_pair",
                "label": "Speaker output L/R",
                "interface": "Power",
                "wire_kind": "power",
                "from_pin": "L+/L-/R+/R-",
                "to_pin": "speaker terminals",
                "wire": "short speaker wire pairs",
                "description": "The amplifier output drives the 4 ohm speaker load.",
            },
            {
                "from": "speaker_enclosure",
                "to": "speaker_pair",
                "label": "Mechanical mounting",
                "interface": "Mechanical",
                "wire_kind": "mechanical",
                "from_pin": "front baffle",
                "to_pin": "speaker frame screws",
                "wire": "mounting screws",
                "description": "The enclosure physically holds the speakers.",
            },
            {
                "from": "speaker_enclosure",
                "to": "pam8403_amplifier",
                "label": "Mechanical mounting",
                "interface": "Mechanical",
                "wire_kind": "mechanical",
                "from_pin": "inside panel",
                "to_pin": "module standoffs",
                "wire": "standoffs",
                "description": "The amplifier mounts inside the enclosure.",
            },
            {
                "from": "speaker_enclosure",
                "to": "lightning_audio_adapter",
                "label": "Panel jack mounting",
                "interface": "Mechanical",
                "wire_kind": "mechanical",
                "from_pin": "rear panel",
                "to_pin": "adapter strain relief",
                "wire": "panel mount strain relief",
                "description": "The enclosure mechanically supports the input adapter.",
            },
        ],
        "workflow_steps": workflow_step(component_ids, material_ids),
        "safety_notes": ["Keep volume low for first test and disconnect power if the amplifier gets hot."],
        "next_steps": ["Test with low volume before closing the enclosure."],
        "validation_requirements": passed_requirements(),
    }


def weather_station_architecture():
    material_ids = ["bme280_sensor", "esp32_devkit", "oled_display", "usb_power", "weather_enclosure", "jumper_wires"]
    component_ids = ["bme280_sensor", "esp32_devkit", "oled_display", "usb_power", "weather_enclosure"]
    return {
        "title": "Weather station",
        "summary": "A BME280 weather sensor feeds an ESP32 controller, which displays temperature, humidity, and pressure on an OLED.",
        "difficulty": "Beginner",
        "estimated_build_time": "1 hour",
        "assumptions": ["Indoor starter weather station powered from a 5V USB adapter."],
        "materials": [
            {"id": "bme280_sensor", "name": "Adafruit BME280 sensor breakout", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "Adafruit BME280 I2C/SPI Sensor Breakout", "why": "Measures weather data.", "notes": "3.3V I2C sensor module."},
            {"id": "esp32_devkit", "name": "ESP32 DevKitC controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "ESP32-DevKitC V4", "why": "Reads the sensor and updates the display.", "notes": "3.3V logic, powered from 5V USB."},
            {"id": "oled_display", "name": "0.96 inch SSD1306 OLED display", "category": "Display", "quantity": 1, "required": True, "exact_part": "SSD1306 128x64 I2C OLED Display Module", "why": "Shows weather readings.", "notes": "3.3V I2C display."},
            {"id": "usb_power", "name": "5V USB wall adapter", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V 1A USB wall adapter", "why": "Powers the controller and modules.", "notes": "5V 1A regulated output."},
            {"id": "weather_enclosure", "name": "vented plastic weather enclosure", "category": "Mechanical Structure", "quantity": 1, "required": True, "exact_part": "Vented plastic electronics enclosure", "why": "Holds the electronics while allowing airflow.", "notes": "Mechanical mounting only."},
            {"id": "jumper_wires", "name": "Dupont jumper wire set", "category": "Wiring", "quantity": 1, "required": True, "exact_part": "Female-female Dupont jumper wire kit", "why": "Connects I2C and low-current power.", "notes": "For low-current 3.3V signals."},
        ],
        "components": [
            {"id": "usb_power", "label": "5V USB wall adapter", "type": "Power Source", "layer": "power", "role": "5V input power.", "part_id": "usb_power", "voltage": "5V 1A", "interfaces": ["Power"], "pins": ["5V", "GND"]},
            {"id": "esp32_devkit", "label": "ESP32 DevKitC controller", "type": "Controller", "layer": "compute", "role": "Reads sensor and updates display.", "part_id": "esp32_devkit", "voltage": "5V USB input, 3.3V logic", "interfaces": ["I2C", "Power"], "pins": ["3V3", "GND", "GPIO21 SDA", "GPIO22 SCL"]},
            {"id": "bme280_sensor", "label": "BME280 weather sensor", "type": "Sensor", "layer": "sensor", "role": "Measures temperature, humidity, and pressure.", "part_id": "bme280_sensor", "voltage": "3.3V", "interfaces": ["I2C", "Power"], "pins": ["VIN", "GND", "SDA", "SCL"]},
            {"id": "oled_display", "label": "SSD1306 OLED display", "type": "Display", "layer": "display", "role": "Displays readings.", "part_id": "oled_display", "voltage": "3.3V", "interfaces": ["I2C", "Power"], "pins": ["VCC", "GND", "SDA", "SCL"]},
            {"id": "weather_enclosure", "label": "Vented weather enclosure", "type": "Mechanical Structure", "layer": "mechanical", "role": "Mechanical housing.", "part_id": "weather_enclosure", "voltage": "none", "interfaces": ["Mechanical"], "pins": []},
        ],
        "connections": [
            {"from": "usb_power", "to": "esp32_devkit", "label": "5V power", "interface": "Power", "wire_kind": "power", "from_pin": "5V/GND", "to_pin": "USB/5V/GND", "wire": "USB power", "description": "Adapter powers the ESP32."},
            {"from": "esp32_devkit", "to": "bme280_sensor", "label": "I2C sensor bus", "interface": "I2C", "wire_kind": "data", "from_pin": "GPIO21/GPIO22", "to_pin": "SDA/SCL", "wire": "I2C signal wires", "description": "ESP32 reads the BME280 over I2C."},
            {"from": "esp32_devkit", "to": "oled_display", "label": "I2C display bus", "interface": "I2C", "wire_kind": "data", "from_pin": "GPIO21/GPIO22", "to_pin": "SDA/SCL", "wire": "I2C signal wires", "description": "ESP32 updates the OLED over I2C."},
            {"from": "esp32_devkit", "to": "bme280_sensor", "label": "3.3V sensor power", "interface": "Power", "wire_kind": "power", "from_pin": "3V3/GND", "to_pin": "VIN/GND", "wire": "3.3V and ground", "description": "ESP32 3.3V rail powers the sensor."},
            {"from": "esp32_devkit", "to": "oled_display", "label": "3.3V display power", "interface": "Power", "wire_kind": "power", "from_pin": "3V3/GND", "to_pin": "VCC/GND", "wire": "3.3V and ground", "description": "ESP32 3.3V rail powers the display."},
            {"from": "weather_enclosure", "to": "esp32_devkit", "label": "Mechanical mounting", "interface": "Mechanical", "wire_kind": "mechanical", "from_pin": "standoffs", "to_pin": "mounting holes", "wire": "standoffs", "description": "The enclosure holds the controller."},
            {"from": "weather_enclosure", "to": "bme280_sensor", "label": "Mechanical airflow mount", "interface": "Mechanical", "wire_kind": "mechanical", "from_pin": "vent", "to_pin": "sensor bracket", "wire": "bracket", "description": "The enclosure holds the sensor near airflow."},
        ],
        "workflow_steps": workflow_step(component_ids, material_ids),
        "safety_notes": ["Use indoor low-voltage power for this starter build."],
        "next_steps": ["Add logging or wireless upload after the local display works."],
        "validation_requirements": passed_requirements(),
    }


def drone_architecture():
    material_ids = ["lipo_battery", "fused_pdb", "bec_regulator", "flight_controller", "esc_set", "motor_set", "propeller_set", "frame", "power_wire"]
    component_ids = ["lipo_battery", "fused_pdb", "bec_regulator", "flight_controller", "esc_set", "motor_set", "propeller_set", "frame"]
    return {
        "title": "Starter drone propulsion architecture",
        "summary": "A 3S LiPo feeds a fused PDB, ESC power stage, flight controller, brushless motors, and matched CW/CCW propellers on a 210 mm frame.",
        "difficulty": "Intermediate",
        "estimated_build_time": "4-6 hours",
        "assumptions": ["Small 210 mm quadcopter starter architecture with conservative current ratings."],
        "materials": [
            {"id": "lipo_battery", "name": "3S 1500mAh 75C LiPo battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "Tattu 3S 11.1V 1500mAh 75C LiPo pack", "why": "Provides high-current propulsion power.", "notes": "3S, 11.1V nominal, 12.6V full, about 112A continuous from 1500mAh 75C."},
            {"id": "fused_pdb", "name": "60A fused power distribution board", "category": "Power Distribution", "quantity": 1, "required": True, "exact_part": "Matek 60A PDB with XT60 and 30A fuse", "why": "Distributes battery power with fuse protection.", "notes": "60A main path, XT60, fuse and switch protection."},
            {"id": "bec_regulator", "name": "5V 3A BEC regulator", "category": "Regulator", "quantity": 1, "required": True, "exact_part": "Matek 5V 3A BEC regulator", "why": "Creates regulated logic power for the flight controller.", "notes": "Input supports 3S LiPo, output 5V 3A."},
            {"id": "flight_controller", "name": "Matek F405 flight controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Matek F405-STD flight controller", "why": "Generates motor control signals.", "notes": "5V input, DShot/PWM outputs."},
            {"id": "esc_set", "name": "BLHeli_S 4-in-1 35A ESC set", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Holybro Tekko32 4-in-1 35A ESC", "why": "Power stage that drives the brushless motors.", "notes": "2S-4S input, 35A continuous per motor output."},
            {"id": "motor_set", "name": "EMAX ECO II 2204 2300KV motor set", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "Matched set of four EMAX ECO II 2204 2300KV brushless motors", "why": "Converts ESC output into rotation.", "notes": "Four 2204 motors, 2300KV, matched to 5 inch props on 3S."},
            {"id": "propeller_set", "name": "Matched 5 inch CW/CCW propeller set", "category": "Mechanical Load", "quantity": 1, "required": True, "exact_part": "Gemfan 5x4.3 propeller set with 2 CW and 2 CCW props", "why": "Creates thrust from motor rotation.", "notes": "Two clockwise and two counter-clockwise 5 inch props."},
            {"id": "frame", "name": "210 mm carbon fiber quadcopter frame", "category": "Mechanical Structure", "quantity": 1, "required": True, "exact_part": "QAV210 210 mm carbon fiber quadcopter frame", "why": "Holds the flight controller, ESC, motors, and propeller clearance.", "notes": "210 mm wheelbase with motor mounting screws and standoffs."},
            {"id": "power_wire", "name": "14 AWG silicone power wire and heat shrink", "category": "Wiring", "quantity": 1, "required": True, "exact_part": "14 AWG silicone wire with XT60 pigtail and heat shrink", "why": "Handles high-current battery wiring safely.", "notes": "14 AWG stranded wire, strain relief, heat shrink."},
        ],
        "components": [
            {"id": "lipo_battery", "label": "3S 1500mAh 75C LiPo battery", "type": "Power Source", "layer": "power", "role": "High-current source.", "part_id": "lipo_battery", "voltage": "3S 11.1V nominal, 12.6V full", "interfaces": ["Power"], "pins": ["XT60+", "XT60-"]},
            {"id": "fused_pdb", "label": "60A fused PDB", "type": "Power Distribution", "layer": "power", "role": "Distributes protected battery power.", "part_id": "fused_pdb", "voltage": "3S battery rail, 60A", "interfaces": ["Power"], "pins": ["BAT+", "BAT-", "ESC+", "ESC-"]},
            {"id": "bec_regulator", "label": "5V 3A BEC regulator", "type": "Regulator", "layer": "power", "role": "Creates logic power.", "part_id": "bec_regulator", "voltage": "3S input to 5V 3A output", "interfaces": ["Power"], "pins": ["VIN", "GND", "5V"]},
            {"id": "flight_controller", "label": "Matek F405 flight controller", "type": "Controller", "layer": "compute", "role": "Sends motor control commands.", "part_id": "flight_controller", "voltage": "5V input", "interfaces": ["DShot", "PWM", "Power"], "pins": ["M1", "M2", "M3", "M4", "5V", "GND"]},
            {"id": "esc_set", "label": "Tekko32 4-in-1 35A ESC power stage", "type": "Driver", "layer": "actuator", "role": "Driver/power stage for the four motors.", "part_id": "esc_set", "voltage": "2S-4S input, 35A continuous per output", "interfaces": ["Power", "DShot", "Motor phase"], "pins": ["VBAT", "GND", "S1-S4", "M1-M4 phase outputs"]},
            {"id": "motor_set", "label": "EMAX ECO II 2204 motor set", "type": "Actuator", "layer": "actuator", "role": "Four brushless motors rotate the propellers.", "part_id": "motor_set", "voltage": "3S matched motor load", "interfaces": ["Motor phase", "Mechanical shaft"], "pins": ["three phase leads each"]},
            {"id": "propeller_set", "label": "Matched CW/CCW propeller set", "type": "Mechanical Load", "layer": "mechanical", "role": "Mechanical thrust loads with matched directions.", "part_id": "propeller_set", "voltage": "none", "interfaces": ["Mechanical"], "pins": []},
            {"id": "frame", "label": "210 mm carbon fiber frame", "type": "Mechanical Structure", "layer": "mechanical", "role": "Mechanical structure with motor mounts and standoffs.", "part_id": "frame", "voltage": "none", "interfaces": ["Mechanical"], "pins": []},
        ],
        "connections": [
            {"from": "lipo_battery", "to": "fused_pdb", "label": "3S battery power", "interface": "Power", "wire_kind": "power", "from_pin": "XT60", "to_pin": "BAT+/BAT-", "wire": "14 AWG XT60 lead", "description": "Battery feeds the fused distribution board."},
            {"from": "fused_pdb", "to": "esc_set", "label": "High-current ESC power", "interface": "Power", "wire_kind": "power", "from_pin": "ESC+/ESC-", "to_pin": "VBAT/GND", "wire": "14 AWG power pair", "description": "PDB supplies the ESC power stage."},
            {"from": "fused_pdb", "to": "bec_regulator", "label": "BEC input power", "interface": "Power", "wire_kind": "power", "from_pin": "BAT+/BAT-", "to_pin": "VIN/GND", "wire": "power pair", "description": "PDB feeds the 5V regulator."},
            {"from": "bec_regulator", "to": "flight_controller", "label": "5V logic power", "interface": "Power", "wire_kind": "power", "from_pin": "5V/GND", "to_pin": "5V/GND", "wire": "5V and ground", "description": "BEC powers the flight controller."},
            {"from": "flight_controller", "to": "esc_set", "label": "DShot motor control", "interface": "Control", "wire_kind": "data", "from_pin": "M1-M4", "to_pin": "S1-S4", "wire": "low-current control signal wires", "description": "Flight controller sends motor commands to the ESC."},
            {"from": "esc_set", "to": "motor_set", "label": "Motor phase output", "interface": "Power", "wire_kind": "power", "from_pin": "M1-M4 phase outputs", "to_pin": "motor phase leads", "wire": "three phase wires per motor", "description": "ESC drives the brushless motors."},
            {"from": "motor_set", "to": "propeller_set", "label": "Shaft mechanical drive", "interface": "Mechanical", "wire_kind": "mechanical", "from_pin": "motor shafts", "to_pin": "prop hubs", "wire": "prop nuts", "description": "Motors spin the matched CW/CCW props."},
            {"from": "frame", "to": "flight_controller", "label": "Mechanical mounting", "interface": "Mechanical", "wire_kind": "mechanical", "from_pin": "standoffs", "to_pin": "mounting holes", "wire": "standoffs", "description": "Frame holds the controller."},
            {"from": "frame", "to": "motor_set", "label": "Motor mechanical mounts", "interface": "Mechanical", "wire_kind": "mechanical", "from_pin": "arms", "to_pin": "motor bases", "wire": "motor screws", "description": "Frame holds the motors with prop clearance."},
        ],
        "workflow_steps": workflow_step(component_ids, material_ids),
        "safety_notes": ["Remove propellers for first electrical tests and use a smoke stopper before arming."],
        "next_steps": ["Bench-test motor direction before installing propellers."],
        "validation_requirements": passed_requirements(),
    }


class ArchitectureValidationTests(unittest.TestCase):
    def test_for_named_device_extraction_is_cautious(self):
        self.assertIn("iphone 13", extract_requested_external_interfaces("build me a speaker for an iPhone 13"))
        self.assertIn("laptop", extract_requested_external_interfaces("charger for laptop"))
        self.assertIn("raspberry pi", extract_requested_external_interfaces("display for Raspberry Pi"))
        self.assertNotIn("fun", extract_requested_external_interfaces("build me a robot for fun"))
        self.assertNotIn("me", extract_requested_external_interfaces("build me a gadget for me"))

    def test_bad_iphone_speaker_graph_is_blocked(self):
        prompt = "build me a speaker for an iPhone 13"
        bad_architecture = {
            "title": "Bad speaker graph",
            "summary": "A battery holder powers a raw speaker driver inside a box.",
            "difficulty": "Beginner",
            "estimated_build_time": "1 hour",
            "assumptions": [],
            "materials": [
                {"id": "battery_holder", "name": "9V battery holder", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "9V battery holder", "why": "Incorrectly treated as source.", "notes": "Holder only."},
                {"id": "speaker_driver", "name": "Raw 8 ohm speaker driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Raw 8 ohm speaker driver", "why": "Raw speaker load.", "notes": "8 ohm impedance."},
                {"id": "speaker_box", "name": "speaker box", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "small speaker box", "why": "Mechanical enclosure.", "notes": "Mechanical only."},
            ],
            "components": [
                {"id": "battery_holder", "label": "9V Battery Holder", "type": "Power Source", "layer": "power", "role": "Holder for a battery.", "part_id": "battery_holder", "voltage": "none", "interfaces": ["Mechanical"], "pins": []},
                {"id": "speaker_driver", "label": "Raw 8 ohm speaker driver", "type": "Driver", "layer": "actuator", "role": "Raw speaker load.", "part_id": "speaker_driver", "voltage": "8 ohm", "interfaces": ["Speaker terminals"], "pins": ["+", "-"]},
                {"id": "speaker_box", "label": "Speaker Box", "type": "Actuator", "layer": "actuator", "role": "Enclosure only.", "part_id": "speaker_box", "voltage": "none", "interfaces": ["Mechanical"], "pins": []},
            ],
            "connections": [
                {"from": "battery_holder", "to": "speaker_driver", "label": "9V power", "interface": "Power", "wire_kind": "power", "from_pin": "+/-", "to_pin": "speaker +/-", "wire": "power wires", "description": "Incorrect power edge."},
                {"from": "speaker_driver", "to": "speaker_box", "label": "Power to box", "interface": "Power", "wire_kind": "power", "from_pin": "speaker", "to_pin": "box", "wire": "power wire", "description": "Incorrect active box edge."},
            ],
            "workflow_steps": workflow_step(["battery_holder", "speaker_driver", "speaker_box"], ["battery_holder", "speaker_driver", "speaker_box"]),
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": passed_requirements(),
        }
        normalized, issues = normalize_architecture(prompt, bad_architecture)
        issue_text = joined_issue_text(issues)
        self.assertIn("battery_holder", normalized["architecture"].get("removed_non_graph_nodes", []))
        components_by_id = {
            component["id"]: component
            for component in normalized["architecture"]["components"]
        }
        self.assertEqual("actuator", component_kind(components_by_id["speaker_driver"]))
        self.assertEqual("mechanical_structure", component_kind(components_by_id["speaker_box"]))
        self.assertIn("requested interface missing", issue_text)
        self.assertIn("functional input/source missing", issue_text)
        self.assertIn("functional signal path missing", issue_text)
        self.assertIn("mechanical structure connection error", issue_text)
        final = apply_design_gate(normalized, issues)
        self.assertEqual("needs_structural_fix", final["architecture"]["design_status"])
        enclosure_edges = [
            connection
            for connection in final["architecture"]["connections"]
            if "speaker_box" in {
                connection.get("source_component_id") or connection.get("from"),
                connection.get("target_component_id") or connection.get("to"),
            }
        ]
        self.assertTrue(all(
            connection.get("classification") == "mechanical"
            for connection in enclosure_edges
        ))

    def test_iphone_13_speaker_chain_passes(self):
        prompt = "build me a speaker for an iPhone 13"
        normalized, issues = normalize_architecture(prompt, iphone_speaker_architecture("iPhone 13"))
        self.assertEqual([], issues)
        text = str(normalized["architecture"]).lower()
        for expected in ["iphone 13", "adapter", "amplifier", "speaker", "power bank"]:
            self.assertIn(expected, text)
        for forbidden in ["arduino", "sensor", "sd card"]:
            self.assertNotIn(forbidden, text)
        self.assertIn("data", [c["wire_kind"] for c in normalized["architecture"]["connections"]])
        final = apply_design_gate(normalized, issues)
        self.assertEqual("needs_verification", final["architecture"]["design_status"])

    def test_plug_into_iphone_14_audio_amp_chain_passes(self):
        prompt = "build me an audio amp with a speaker that I can plug into my iPhone 14"
        normalized, issues = normalize_architecture(prompt, iphone_speaker_architecture("iPhone 14"))
        self.assertEqual([], issues)
        text = str(normalized["architecture"]).lower()
        self.assertIn("iphone 14", text)
        self.assertIn("adapter", text)
        self.assertIn("amplifier", text)

    def test_weather_station_stays_sensor_controller_display(self):
        prompt = "build me a weather station"
        normalized, issues = normalize_architecture(prompt, weather_station_architecture())
        self.assertEqual([], issues)
        text = str(normalized["architecture"]).lower()
        self.assertIn("bme280", text)
        self.assertIn("esp32", text)
        self.assertIn("oled", text)
        self.assertNotIn("audio amplifier", text)
        self.assertNotIn("pam8403", text)
        final = apply_design_gate(normalized, issues)
        self.assertEqual("needs_verification", final["architecture"]["design_status"])


    def test_bad_drone_output_cannot_become_buildable_draft(self):
        prompt = "build me a drone"
        bad_architecture = {
            "title": "Bad drone graph",
            "summary": "A 4S 5V LiPo powers a BEC driver while a transmitter is treated like the flight controller.",
            "difficulty": "Intermediate",
            "estimated_build_time": "2 hours",
            "assumptions": [],
            "materials": [
                {"id": "bad_lipo", "name": "4S 5V LiPo battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S 5V LiPo battery", "why": "Incorrect power source label.", "notes": "4S 5V impossible label."},
                {"id": "radio_transmitter", "name": "Radio transmitter flight controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Generic radio transmitter", "why": "Incorrectly used as onboard controller.", "notes": "Transmitter, not onboard flight controller."},
                {"id": "bec_driver", "name": "5V BEC driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "5V BEC regulator", "why": "Incorrectly used as motor driver.", "notes": "BEC regulator, not an ESC, no verified driver datasheet."},
                {"id": "motor", "name": "Brushless drone motor", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "EMAX ECO II 2207 motor", "why": "Motor load.", "notes": "High-current motor load."},
                {"id": "charger", "name": "LiPo balance charger", "category": "Tool", "quantity": 1, "required": True, "exact_part": "ISDT LiPo balance charger", "why": "External charging tool.", "notes": "Tool only, not live graph component."},
            ],
            "components": [
                {"id": "bad_lipo", "label": "4S 5V LiPo battery", "type": "Power Source", "layer": "power", "role": "Impossible 4S 5V source label.", "part_id": "bad_lipo", "voltage": "4S 5V", "interfaces": ["Power"], "pins": ["+", "-"]},
                {"id": "radio_transmitter", "label": "Radio transmitter flight controller", "type": "Controller", "layer": "compute", "role": "Transmitter incorrectly used as onboard flight controller.", "part_id": "radio_transmitter", "voltage": "external", "interfaces": ["PWM"], "pins": ["M1"]},
                {"id": "bec_driver", "label": "5V BEC driver", "type": "Driver", "layer": "actuator", "role": "BEC regulator incorrectly used as ESC driver.", "part_id": "bec_driver", "voltage": "5V", "interfaces": ["Power", "PWM"], "pins": ["VIN", "GND", "OUT"]},
                {"id": "motor", "label": "Brushless drone motor", "type": "Actuator", "layer": "actuator", "role": "Motor load.", "part_id": "motor", "voltage": "4S motor", "interfaces": ["Motor phase"], "pins": ["A", "B", "C"]},
                {"id": "charger", "label": "LiPo balance charger", "type": "Tool", "layer": "power", "role": "External charger incorrectly placed in live graph.", "part_id": "charger", "voltage": "bench tool", "interfaces": ["Power"], "pins": ["output"]},
            ],
            "connections": [
                {"from": "charger", "to": "bad_lipo", "label": "Charge power", "interface": "Power", "wire_kind": "power", "from_pin": "output", "to_pin": "+/-", "wire": "charger lead", "description": "Incorrect active charger edge."},
                {"from": "bad_lipo", "to": "bec_driver", "label": "4S 5V power", "interface": "Power", "wire_kind": "power", "from_pin": "+/-", "to_pin": "VIN/GND", "wire": "power", "description": "Impossible source powers BEC driver."},
                {"from": "radio_transmitter", "to": "bec_driver", "label": "PWM control", "interface": "Control", "wire_kind": "data", "from_pin": "M1", "to_pin": "PWM", "wire": "signal", "description": "Transmitter wrongly wired as onboard controller."},
                {"from": "bec_driver", "to": "motor", "label": "Motor output", "interface": "Power", "wire_kind": "power", "from_pin": "OUT", "to_pin": "phase leads", "wire": "power", "description": "BEC incorrectly drives motor."},
            ],
            "workflow_steps": workflow_step(["bad_lipo", "radio_transmitter", "bec_driver", "motor", "charger"], ["bad_lipo", "radio_transmitter", "bec_driver", "motor", "charger"]),
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": passed_requirements(),
        }
        normalized, issues = normalize_architecture(prompt, bad_architecture)
        issue_text = joined_issue_text(issues)
        self.assertIn("4s 5v", issue_text)
        self.assertIn("transmitter", issue_text)
        self.assertIn("bec", issue_text)
        final = apply_design_gate(normalized, issues)
        self.assertEqual("needs_structural_fix", final["architecture"]["design_status"])

    def test_unrepairable_identity_and_spec_contradictions_skip_llm_repair(self):
        issues = [
            "Model quality guard: incompatible battery label such as '4S 5V' appears in the architecture.",
            "Model quality guard: a transmitter component is being treated as a controller/flight controller.",
            "Model quality guard: a BEC/regulator component is being treated as an ESC/driver without verification.",
        ]
        groups = classify_architecture_issues(issues)
        self.assertEqual([], groups["repairable_by_llm"])
        self.assertEqual(issues, groups["blocked_needs_lookup_or_user_review"])

    def test_mixed_internal_and_lookup_issues_still_expose_repairables(self):
        issues = [
            "Interface endpoint missing: control link must connect specific component interfaces, not only component ids.",
            "Validation requirement not satisfied: driver current rating is needs_datasheet.",
            "Open design question unanswered: choose the mounting location.",
        ]
        groups = classify_architecture_issues(issues)
        self.assertEqual([issues[0]], groups["internally_repairable"])
        self.assertEqual([issues[1]], groups["needs_external_lookup"])
        self.assertEqual([issues[2]], groups["needs_user_clarification"])
        self.assertEqual([issues[0]], groups["repairable_by_llm"])
        self.assertEqual(issues[1:], groups["blocked_needs_lookup_or_user_review"])
        self.assertEqual("repairable_graph_cleanup", groups["issue_classification"])

    def test_truncated_json_issue_is_retryable_not_blocked(self):
        issues = ["LLM output incomplete/truncated before valid architecture JSON finished."]
        groups = classify_architecture_issues(issues)
        self.assertEqual([], groups["repairable_by_llm"])
        self.assertEqual([], groups["blocked_needs_lookup_or_user_review"])
        self.assertEqual("truncated_json", groups["issue_classification"])

    def test_schema_invalid_missing_envelope_is_not_hardware_blocked(self):
        issues = validate_raw_architecture_schema({"mode": "architecture", "message": "ok", "questions": []})
        issue_text = joined_issue_text(issues)
        self.assertIn("top-level architecture object is missing", issue_text)
        self.assertIn("expected shape", issue_text)

        groups = classify_architecture_issues(issues)
        self.assertEqual([], groups["repairable_by_llm"])
        self.assertEqual([], groups["blocked_needs_lookup_or_user_review"])
        self.assertEqual("schema_invalid", groups["issue_classification"])

        result = architecture_schema_invalid_result(issues, raw_response='{"mode":"architecture"}')
        review_text = "\n".join(
            warning.get("message", "")
            for warning in result["architecture"].get("schema_failures", [])
            if isinstance(warning, dict)
        ).lower()
        self.assertEqual("schema_error", result["architecture"]["design_status"])
        self.assertEqual("Schema invalid", result["architecture"]["status_label"])
        self.assertEqual("schema_invalid", result["failure_type"])
        self.assertEqual("schema_invalid", result["architecture"]["failure_type"])
        self.assertEqual([], result["architecture"]["structural_blockers"])
        self.assertGreaterEqual(len(result["architecture"]["schema_failures"]), 1)
        self.assertEqual([], result["architecture"]["blockers"])
        self.assertIn("top-level architecture object is missing", review_text)
        self.assertIn("expected shape", review_text)
        self.assertNotIn("visual components", review_text)
        self.assertNotIn("prompt intent mismatch", review_text)
        self.assertNotIn("exact materials list", review_text)

    def test_bare_architecture_object_is_wrapped_before_schema_validation(self):
        bare = {
            "title": "Bare architecture",
            "summary": "Valid architecture without the envelope.",
            "difficulty": "Beginner",
            "estimated_build_time": "1 hour",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": [],
            "next_steps": [],
            "validation_requirements": [],
        }
        wrapped = salvage_architecture_envelope(bare)
        self.assertIn("architecture", wrapped)
        self.assertIs(wrapped["architecture"], bare)
        self.assertEqual([], validate_raw_architecture_schema(wrapped))

    def test_schema_salvage_fixes_blank_material_key_and_quantity(self):
        parsed = {
            "architecture": {
                "materials": [
                    {
                        "id": "mat4",
                        " ": "Battery",
                        "category": "Power",
                        "quantity": "1",
                        "required": True,
                        "exact_part": "3S 11.1V 15000mAh 30C",
                        "why": "Provide power to the drone",
                        "notes": "Ensure it has a BMS and proper balance",
                    }
                ],
                "components": [],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        self.assertEqual([], validate_raw_architecture_schema(parsed))
        material = parsed["architecture"]["materials"][0]
        self.assertEqual("Battery", material["name"])
        self.assertEqual(1, material["quantity"])
        self.assertEqual("Power Source", material["category"])
        self.assertNotIn(" ", material)

    def test_schema_salvage_fixes_component_alternate_keys(self):
        parsed = {
            "architecture": {
                "materials": [
                    {"id": "battery", "name": "3S LiPo", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "3S LiPo", "why": "Power", "notes": "11.1V"}
                ],
                "components": [
                    {"id": "battery", "name": "Battery", "category": "Power", "voltage": "11.1V", "interfaces": "Power", "pins": ["+", "-"]}
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        self.assertEqual([], validate_raw_architecture_schema(parsed))
        component = parsed["architecture"]["components"][0]
        self.assertEqual("Battery", component["label"])
        self.assertEqual("Power Source", component["type"])
        self.assertEqual("power", component["layer"])
        self.assertEqual("battery", component["part_id"])
        self.assertEqual(["Power"], component["interfaces"])
        self.assertNotIn("name", component)
        self.assertNotIn("category", component)

    def test_schema_salvage_keeps_string_steps_and_requirements(self):
        parsed = {
            "architecture": {
                "materials": [],
                "components": [],
                "connections": [],
                "workflow_steps": ["Install the battery and secure the frame."],
                "validation_requirements": ["Verify battery current rating against motor draw."],
            }
        }
        salvaged = salvage_architecture_schema(parsed)
        self.assertEqual([], validate_raw_architecture_schema(salvaged))
        step = salvaged["architecture"]["workflow_steps"][0]
        requirement = salvaged["architecture"]["validation_requirements"][0]
        self.assertEqual(1, step["order"])
        self.assertEqual("Install the battery and secure the frame", step["title"])
        self.assertEqual([], step["component_ids"])
        self.assertEqual("Verify this step is complete before continuing.", step["test"])
        self.assertEqual("needs_datasheet", requirement["status"])
        self.assertEqual([], requirement["related_material_ids"])
        self.assertEqual([], requirement["related_component_ids"])


    def test_multiple_relationship_types_between_same_components_are_preserved(self):
        raw = {
            "mode": "architecture",
            "message": "Dock and hub draft.",
            "questions": [],
            "architecture": {
                "title": "Typed dock and hub",
                "summary": "A dock provides both 5V resource power and USB data to a hub module.",
                "difficulty": "Beginner",
                "estimated_build_time": "30 minutes",
                "assumptions": [],
                "materials": [
                    {"id": "dock", "name": "USB-C dock module", "category": "Connector", "quantity": 1, "required": True, "exact_part": "USB-C dock breakout", "why": "External connector", "notes": "5V and USB data"},
                    {"id": "hub", "name": "USB hub controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "USB hub controller module", "why": "Processes data", "notes": "5V logic"},
                ],
                "components": [
                    {
                        "id": "dock",
                        "label": "USB-C dock",
                        "type": "Connector",
                        "layer": "communication",
                        "role": "Provides a connector with power and data interfaces.",
                        "part_id": "dock",
                        "voltage": "5V output",
                        "interfaces": ["5V output", "USB data"],
                        "pins": ["VBUS", "GND", "D+", "D-"],
                        "typed_interfaces": [
                            {"id": "dock_5v_out", "name": "5V output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "5V"}, "confidence": 0.95},
                            {"id": "dock_usb_data", "name": "USB data", "kind": "data", "direction": "bidirectional", "protocol": "USB", "confidence": 0.95},
                        ],
                    },
                    {
                        "id": "hub",
                        "label": "USB hub controller",
                        "type": "Controller",
                        "layer": "compute",
                        "role": "Consumes power and exchanges USB data.",
                        "part_id": "hub",
                        "voltage": "5V input",
                        "interfaces": ["5V input", "USB data"],
                        "pins": ["5V", "GND", "D+", "D-"],
                        "typed_interfaces": [
                            {"id": "hub_5v_in", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.95},
                            {"id": "hub_usb_data", "name": "USB data", "kind": "data", "direction": "bidirectional", "protocol": "USB", "confidence": 0.95},
                        ],
                    },
                ],
                "connections": [
                    {"id": "dock_power", "from": "dock", "to": "hub", "label": "5V supply", "interface": "5V", "kind": "resource", "wire_kind": "power", "from_interface_id": "dock_5v_out", "to_interface_id": "hub_5v_in", "from_pin": "VBUS/GND", "to_pin": "5V/GND", "wire": "power pair", "description": "Dock supplies regulated 5V."},
                    {"id": "dock_data", "from": "dock", "to": "hub", "label": "USB data", "interface": "USB", "kind": "data", "wire_kind": "data", "from_interface_id": "dock_usb_data", "to_interface_id": "hub_usb_data", "from_pin": "D+/D-", "to_pin": "D+/D-", "wire": "USB differential pair", "description": "Dock exchanges USB data."},
                ],
                "workflow_steps": workflow_step(["dock", "hub"], ["dock", "hub"]),
                "safety_notes": [],
                "next_steps": [],
                "validation_requirements": passed_requirements(),
            },
        }
        normalized = normalize_architecture_response(raw)
        connections = normalized["architecture"]["connections"]
        self.assertEqual(3, len(connections))
        self.assertEqual(
            {"positive_power", "ground", "data"},
            {connection["classification"] for connection in connections},
        )
        self.assertEqual([], validate_interface_model(normalized["architecture"]))

    def test_component_multiple_capabilities_are_preserved(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "gateway", "name": "Smart gateway module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Smart gateway module", "why": "Coordinates the system", "notes": "5V USB plus wireless data"}
                ],
                "components": [
                    {
                        "id": "gateway",
                        "label": "Smart gateway",
                        "type": "Controller",
                        "layer": "compute",
                        "role": "Accepts power, exchanges data, and exposes a local user control.",
                        "part_id": "gateway",
                        "voltage": "5V",
                        "interfaces": ["5V input", "Wi-Fi data", "button input"],
                        "pins": ["5V", "GND", "GPIO0"],
                        "typed_interfaces": [
                            {"id": "gateway_power", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.92},
                            {"id": "gateway_data", "name": "Wi-Fi data", "kind": "data", "direction": "bidirectional", "protocol": "Wi-Fi", "confidence": 0.9},
                            {"id": "gateway_button", "name": "button input", "kind": "human_interaction", "direction": "input", "confidence": 0.88},
                        ],
                        "capabilities": [
                            {"name": "Power input", "kind": "resource", "confidence": 0.92},
                            {"name": "Data exchange", "kind": "data", "confidence": 0.9},
                            {"name": "User control", "kind": "human_interaction", "confidence": 0.88},
                        ],
                    }
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        component = normalized["architecture"]["components"][0]
        self.assertEqual(
            {"resource", "data", "human_interaction"},
            {capability["kind"] for capability in component["capability_details"]},
        )
        self.assertTrue(
            {"consumes_power", "protocol_device", "human_interaction"}
            <= set(component["capabilities"])
        )
        self.assertEqual(3, len(component["typed_interfaces"]))

    def test_incompatible_interface_constraints_block_review(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V DC supply", "why": "Power source", "notes": "12V output"},
                    {"id": "load", "name": "5V logic module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "5V logic module", "why": "Logic load", "notes": "Requires 5V"},
                ],
                "components": [
                    {"id": "source", "label": "12V supply", "type": "Power Source", "layer": "power", "role": "Provides 12V.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": ["+", "-"], "typed_interfaces": [{"id": "source_12v", "name": "12V output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "12V"}, "confidence": 0.96}]},
                    {"id": "load", "label": "5V logic module", "type": "Controller", "layer": "compute", "role": "Requires regulated 5V.", "part_id": "load", "voltage": "5V", "interfaces": ["5V input"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "load_5v", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.96}]},
                ],
                "connections": [
                    {"id": "bad_power", "from": "source", "to": "load", "label": "Direct power", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_12v", "to_interface_id": "load_5v", "from_pin": "+/-", "to_pin": "5V/GND", "wire": "power pair", "description": "Direct 12V into 5V load", "compatibility_status": "compatible"}
                ],
                "workflow_steps": workflow_step(["source", "load"], ["source", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = normalized["architecture"]["connections"][0]
        self.assertEqual("incompatible", connection["compatibility_status"])
        issues = validate_interface_model(normalized["architecture"])
        issue_text = joined_issue_text(issues)
        self.assertIn("interface compatibility incompatible", issue_text)
        self.assertIn("voltage differs", issue_text)

    def test_missing_interface_data_is_marked_unverified(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "module_a", "name": "Generic controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Generic controller", "why": "Processing", "notes": "Interface not specified"},
                    {"id": "module_b", "name": "Generic endpoint", "category": "Communication", "quantity": 1, "required": True, "exact_part": "Generic endpoint", "why": "Endpoint", "notes": "Interface not specified"},
                ],
                "components": [
                    {"id": "module_a", "label": "Controller", "type": "Controller", "layer": "compute", "role": "Processes input.", "part_id": "module_a", "voltage": "", "interfaces": [], "pins": []},
                    {"id": "module_b", "label": "Endpoint", "type": "Communication", "layer": "communication", "role": "Receives data.", "part_id": "module_b", "voltage": "", "interfaces": [], "pins": []},
                ],
                "connections": [
                    {"id": "unknown_link", "from": "module_a", "to": "module_b", "label": "Unspecified link", "interface": "", "kind": "data", "wire_kind": "data", "from_pin": "", "to_pin": "", "wire": "", "description": "No endpoint interface data."}
                ],
                "workflow_steps": workflow_step(["module_a", "module_b"], ["module_a", "module_b"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = normalized["architecture"]["connections"][0]
        self.assertEqual("unverified", connection["compatibility_status"])
        issue_text = "\n".join(validate_interface_model(normalized["architecture"])).lower()
        self.assertIn("interface uncertainty unresolved", issue_text)
        self.assertIn("interface compatibility unverified", issue_text)

    def test_mechanical_edge_cannot_bind_to_power_input(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "module", "name": "Generic powered module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Generic powered module", "why": "Does work", "notes": "5V input and M3 mounting holes"},
                    {"id": "plate", "name": "Aluminum mounting plate", "category": "Mechanical Structure", "quantity": 1, "required": True, "exact_part": "Aluminum mounting plate", "why": "Holds the module", "notes": "M3 standoffs"},
                ],
                "components": [
                    {
                        "id": "module",
                        "label": "Generic powered module",
                        "type": "Controller",
                        "layer": "compute",
                        "role": "Powered module with a separate mechanical mounting interface.",
                        "part_id": "module",
                        "voltage": "5V input",
                        "interfaces": ["5V input", "M3 mounting holes"],
                        "pins": ["5V", "GND"],
                        "typed_interfaces": [
                            {"id": "module_power_in", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.95},
                            {"id": "module_mount", "name": "M3 mounting holes", "kind": "mechanical", "direction": "structural", "confidence": 0.95},
                        ],
                    },
                    {
                        "id": "plate",
                        "label": "Aluminum mounting plate",
                        "type": "Mechanical Structure",
                        "layer": "mechanical",
                        "role": "Structural mounting surface.",
                        "part_id": "plate",
                        "voltage": "none",
                        "interfaces": ["M3 standoffs"],
                        "pins": [],
                        "typed_interfaces": [
                            {"id": "plate_mount", "name": "M3 standoffs", "kind": "mechanical", "direction": "structural", "confidence": 0.95},
                        ],
                    },
                ],
                "connections": [
                    {"id": "mount", "from": "plate", "to": "module", "label": "Mechanical mount", "interface": "M3 mounting", "kind": "mechanical", "wire_kind": "mechanical", "wire": "standoffs", "description": "Plate mechanically holds the module."}
                ],
                "workflow_steps": workflow_step(["module", "plate"], ["module", "plate"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = normalized["architecture"]["connections"][0]
        self.assertEqual("mechanical", connection["kind"])
        self.assertEqual("plate_mount", connection["from_interface_id"])
        self.assertEqual("module_mount", connection["to_interface_id"])
        self.assertNotEqual("module_power_in", connection["to_interface_id"])
        self.assertEqual("compatible", connection["compatibility_status"])

    def test_raw_source_voltage_does_not_conflict_with_regulated_output(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "4S 1500mAh 30C battery", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "4S 1500mAh 30C battery", "why": "Raw source", "notes": "4S 14.8V nominal, 16.8V full"},
                    {"id": "converter", "name": "DC converter with regulated output", "category": "Regulator", "quantity": 1, "required": True, "exact_part": "2S-6S input buck regulator", "why": "Creates logic rail", "notes": "2S-6S raw input, regulated 5V output"},
                ],
                "components": [
                    {"id": "source", "label": "4S source", "type": "Power Source", "layer": "power", "role": "Provides raw source power.", "part_id": "source", "voltage": "4S 14.8V nominal 16.8V full", "interfaces": ["raw output"], "pins": ["+", "-"]},
                    {"id": "converter", "label": "2S-6S buck regulator", "type": "Regulator", "layer": "power", "role": "Accepts raw battery input and provides regulated 5V output.", "part_id": "converter", "voltage": "2S-6S input, regulated 5V output", "interfaces": ["raw input", "5V output"], "pins": ["VIN", "GND", "5V"]},
                ],
                "connections": [
                    {"id": "raw_power", "from": "source", "to": "converter", "label": "Raw source input", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_pin": "+/-", "to_pin": "VIN/GND", "wire": "power pair", "description": "Raw source feeds regulator input."}
                ],
                "workflow_steps": workflow_step(["source", "converter"], ["source", "converter"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        warning_text = "\n".join(validate_generic_compatibility(normalized["architecture"])).lower()
        self.assertNotIn("voltage rating mismatch", warning_text)

    def test_regulated_power_connection_prefers_regulated_output_not_load_output(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V output"},
                    {"id": "regulator", "name": "5V regulator module", "category": "Regulator", "quantity": 1, "required": True, "exact_part": "5V regulator module", "why": "Logic power", "notes": "12V input, regulated 5V output"},
                    {"id": "driver", "name": "Generic load driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Generic load driver", "why": "Drives load", "notes": "5V logic input and separate load output"},
                ],
                "components": [
                    {"id": "source", "label": "12V source", "type": "Power Source", "layer": "power", "role": "Raw source.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": [], "typed_interfaces": [{"id": "source_out", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "regulator", "label": "5V regulator", "type": "Regulator", "layer": "power", "role": "Creates regulated 5V.", "part_id": "regulator", "voltage": "12V input, 5V output", "interfaces": ["source input", "5V regulated output"], "pins": [], "typed_interfaces": [{"id": "reg_source_in", "name": "source input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "reg_5v_out", "name": "5V regulated output", "kind": "resource", "direction": "output", "interface_role": "regulated_output", "confidence": 0.95}]},
                    {"id": "driver", "label": "Generic load driver", "type": "Driver", "layer": "actuator", "role": "Has separate logic power input and load output terminals.", "part_id": "driver", "voltage": "5V logic input, load output", "interfaces": ["5V input", "load output"], "pins": [], "typed_interfaces": [{"id": "driver_5v_in", "name": "5V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "driver_load_out", "name": "load output", "kind": "resource", "direction": "output", "interface_role": "load_output", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_reg", "from": "source", "to": "regulator", "label": "12V source power", "interface": "Power", "kind": "resource", "wire_kind": "power"},
                    {"id": "regulated_to_driver", "from": "regulator", "to": "driver", "label": "5V regulated power", "interface": "5V regulated", "kind": "resource", "wire_kind": "power", "from_pin": "5V/GND", "to_pin": "5V/GND"},
                ],
                "workflow_steps": workflow_step(["source", "regulator", "driver"], ["source", "regulator", "driver"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = next(
            c for c in normalized["architecture"]["connections"]
            if c["from"] == "regulator"
            and c["to"] == "driver"
            and c["classification"] == "positive_power"
        )
        self.assertEqual("reg_5v_out", connection["from_interface_id"])
        self.assertEqual("driver_5v_in", connection["to_interface_id"])
        self.assertNotEqual("driver_load_out", connection["to_interface_id"])

    def test_analog_sensor_signal_path_satisfies_sensor_validation(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "sensor", "name": "Analog sensor module", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "Analog sensor module", "why": "Senses input", "notes": "Analog voltage output"},
                    {"id": "display", "name": "Analog meter display", "category": "Display", "quantity": 1, "required": True, "exact_part": "Analog meter display", "why": "Shows result", "notes": "Analog signal input"},
                ],
                "components": [
                    {"id": "sensor", "label": "Analog sensor", "type": "Sensor", "layer": "sensor", "role": "Outputs an analog signal.", "part_id": "sensor", "voltage": "5V", "interfaces": ["analog output"], "pins": [], "typed_interfaces": [{"id": "sensor_analog_out", "name": "analog output", "kind": "signal", "direction": "output", "interface_role": "sense_output", "confidence": 0.95}]},
                    {"id": "display", "label": "Analog meter display", "type": "Display", "layer": "display", "role": "Displays an analog input.", "part_id": "display", "voltage": "5V", "interfaces": ["analog input"], "pins": [], "typed_interfaces": [{"id": "display_analog_in", "name": "analog input", "kind": "signal", "direction": "input", "interface_role": "control_input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "analog_signal", "from": "sensor", "to": "display", "label": "Analog signal", "interface": "Analog", "kind": "signal", "wire_kind": "data", "from_interface_id": "sensor_analog_out", "to_interface_id": "display_analog_in"},
                ],
                "workflow_steps": workflow_step(["sensor", "display"], ["sensor", "display"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        issue_text = "\n".join(validate_role_paths(normalized["architecture"])).lower()
        self.assertNotIn("sensor information path missing", issue_text)
        self.assertNotIn("sensor data path missing", issue_text)

    def test_optional_preference_question_does_not_block_buildability(self):
        raw = {
            "mode": "architecture",
            "message": "Draft with safe default selected.",
            "questions": ["Do you want setup instructions after the build?"],
            "architecture": {
                "materials": [
                    {"id": "source", "name": "Acme PS-5 regulated supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "Acme PS-5 regulated supply", "why": "Power", "notes": "5V"},
                    {"id": "module", "name": "Acme Logic Node L5 controller board", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Acme Logic Node L5 controller board", "why": "Consumes power", "notes": "5V input"},
                ],
                "components": [
                    {"id": "source", "label": "Acme PS-5 regulated supply", "type": "Power Source", "layer": "power", "role": "Provides power.", "part_id": "source", "voltage": "5V", "interfaces": ["5V output"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "source_5v", "name": "5V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "module", "label": "Acme Logic Node L5", "type": "Controller", "layer": "compute", "role": "Uses the safe default configuration.", "part_id": "module", "voltage": "5V", "interfaces": ["5V input"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "module_5v", "name": "5V input", "kind": "resource", "direction": "input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "power", "from": "source", "to": "module", "label": "5V/GND power", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_5v", "to_interface_id": "module_5v", "from_pin": "5V/GND", "to_pin": "5V/GND", "wire": "power pair"},
                ],
                "workflow_steps": workflow_step(["source", "module"], ["source", "module"]),
                "validation_requirements": passed_requirements(),
                "assumptions": ["Use the default setup unless the user asks for setup instructions."],
            },
        }
        normalized = normalize_architecture_response(raw)
        readiness_issues = validate_generic_build_readiness(normalized)
        self.assertFalse(any("open design question" in issue.lower() for issue in readiness_issues))
        gated = apply_design_gate(normalized, [])
        self.assertEqual("needs_verification", gated["architecture"]["design_status"])
        self.assertFalse(gated["architecture"]["blocked"])
        public_issues = (
            gated["architecture"].get("structural_blockers", [])
            + gated["architecture"].get("verification_items", [])
            + gated["architecture"].get("build_time_tests", [])
        )
        self.assertFalse(any(
            "open design question" in str(issue).lower()
            for issue in public_issues
        ))
        self.assertEqual("post_build_question", gated["question_details"][0]["question_type"])

    def test_bom_spare_quantity_semantics_do_not_block(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "module", "name": "Generic module", "category": "Controller", "quantity": 2, "spare_quantity": 1, "active_quantity": 1, "graph_quantity": 1, "quantity_role": "one active plus one spare", "required": True, "exact_part": "Generic module", "why": "One active and one spare", "notes": "One spare purchased"},
                ],
                "components": [
                    {"id": "module", "label": "Generic module", "type": "Controller", "layer": "compute", "role": "One active module; BOM includes one spare.", "part_id": "module", "quantity": 2, "graph_quantity": 1, "spare_quantity": 1, "quantity_role": "one active plus one spare", "voltage": "5V", "interfaces": ["5V input"], "pins": []},
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        warning_text = "\n".join(validate_graph_cardinality_generic(normalized["architecture"])).lower()
        self.assertNotIn("quantity representation ambiguous", warning_text)

    def test_external_interface_satisfies_prompt_intent_without_selected_bom(self):
        prompt = "build an indicator controlled by my laptop"
        raw = {
            "architecture": {
                "title": "External interface indicator",
                "summary": "A user-owned laptop sends a signal through an interface module to a controller and display.",
                "difficulty": "Beginner",
                "estimated_build_time": "1 hour",
                "assumptions": ["Laptop is user-owned and external to the purchased BOM."],
                "materials": [
                    {"id": "laptop", "name": "User-owned laptop", "category": "External Interface", "quantity": 1, "required": True, "selected_status": "external", "exact_part": "User-owned laptop", "why": "Provides user control", "notes": "External interface, not purchased"},
                    {"id": "interface", "name": "USB interface module", "category": "Connector", "quantity": 1, "required": True, "exact_part": "USB interface module", "why": "Connects laptop to controller", "notes": "USB data"},
                    {"id": "controller", "name": "Controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Controller module", "why": "Processes command", "notes": "USB data"},
                    {"id": "display", "name": "Indicator display", "category": "Display", "quantity": 1, "required": True, "exact_part": "Indicator display", "why": "Shows result", "notes": "Data input"},
                    {"id": "source", "name": "5V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V source", "why": "Powers modules", "notes": "5V"},
                ],
                "components": [
                    {"id": "laptop", "label": "User-owned laptop", "type": "External Interface", "layer": "communication", "role": "External user-owned control source.", "part_id": "laptop", "selected_status": "external", "voltage": "self-powered", "interfaces": ["USB data"], "pins": [], "typed_interfaces": [{"id": "laptop_usb", "name": "USB data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "interface", "label": "USB interface module", "type": "Connector", "layer": "communication", "role": "Bridges laptop USB to controller data.", "part_id": "interface", "voltage": "5V", "interfaces": ["USB data"], "pins": [], "typed_interfaces": [{"id": "interface_usb", "name": "USB data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "controller", "label": "Controller module", "type": "Controller", "layer": "compute", "role": "Processes laptop command and updates display.", "part_id": "controller", "voltage": "5V", "interfaces": ["USB data", "display data", "5V input"], "pins": [], "typed_interfaces": [{"id": "controller_usb", "name": "USB data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}, {"id": "controller_display", "name": "display data", "kind": "data", "direction": "output", "confidence": 0.95}, {"id": "controller_5v", "name": "5V input", "kind": "resource", "direction": "input", "confidence": 0.95}]},
                    {"id": "display", "label": "Indicator display", "type": "Display", "layer": "display", "role": "Shows the indicator state.", "part_id": "display", "voltage": "5V", "interfaces": ["display data"], "pins": [], "typed_interfaces": [{"id": "display_data", "name": "display data", "kind": "data", "direction": "input", "confidence": 0.95}]},
                    {"id": "source", "label": "5V source", "type": "Power Source", "layer": "power", "role": "Powers purchased modules.", "part_id": "source", "voltage": "5V", "interfaces": ["5V output"], "pins": [], "typed_interfaces": [{"id": "source_5v", "name": "5V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "laptop_to_interface", "from": "laptop", "to": "interface", "label": "USB data", "interface": "USB", "kind": "data", "wire_kind": "data", "from_interface_id": "laptop_usb", "to_interface_id": "interface_usb"},
                    {"id": "interface_to_controller", "from": "interface", "to": "controller", "label": "USB data", "interface": "USB", "kind": "data", "wire_kind": "data", "from_interface_id": "interface_usb", "to_interface_id": "controller_usb"},
                    {"id": "controller_to_display", "from": "controller", "to": "display", "label": "Display data", "interface": "Data", "kind": "data", "wire_kind": "data", "from_interface_id": "controller_display", "to_interface_id": "display_data"},
                    {"id": "source_to_controller", "from": "source", "to": "controller", "label": "5V power", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_5v", "to_interface_id": "controller_5v"},
                ],
                "workflow_steps": workflow_step(["laptop", "interface", "controller", "display", "source"], ["laptop", "interface", "controller", "display", "source"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized, issues = normalize_architecture(prompt, raw["architecture"])
        issue_text = joined_issue_text(issues)
        self.assertNotIn("requested interface missing", issue_text)
        self.assertNotIn("functional input/source missing", issue_text)
        architecture = normalized["architecture"]
        self.assertEqual("external", architecture["materials"][0]["selected_status"])
        self.assertNotIn("laptop", [item["id"] for item in architecture["selected_bom"]])
        self.assertEqual("external_interface", component_kind(architecture["components"][0]))

    def test_driver_with_structured_source_control_and_load_interfaces_passes(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V"},
                    {"id": "controller", "name": "Controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Controller module", "why": "Control", "notes": "GPIO"},
                    {"id": "driver", "name": "Driver module", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Driver module", "why": "Power stage", "notes": "12V source input, control input, load output"},
                    {"id": "load", "name": "Output load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "Output load", "why": "Result", "notes": "12V load"},
                ],
                "components": [
                    {"id": "source", "label": "12V source", "type": "Power Source", "layer": "power", "role": "Provides source power.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": [], "typed_interfaces": [{"id": "source_out", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "controller", "label": "Controller module", "type": "Controller", "layer": "compute", "role": "Provides control input.", "part_id": "controller", "voltage": "5V", "interfaces": ["control output"], "pins": [], "typed_interfaces": [{"id": "controller_control", "name": "control output", "kind": "control", "direction": "output", "confidence": 0.95}]},
                    {"id": "driver", "label": "Driver module", "type": "Driver", "layer": "actuator", "role": "Uses separate source input, control input, and load output.", "part_id": "driver", "voltage": "12V", "interfaces": ["source input", "control input", "load output"], "pins": [], "typed_interfaces": [{"id": "driver_source", "name": "source input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "driver_control", "name": "control input", "kind": "control", "direction": "input", "interface_role": "control_input", "confidence": 0.95}, {"id": "driver_load", "name": "load output", "kind": "resource", "direction": "output", "interface_role": "load_output", "confidence": 0.95}]},
                    {"id": "load", "label": "Output load", "type": "Actuator", "layer": "actuator", "role": "Consumes driver output.", "part_id": "load", "voltage": "12V", "interfaces": ["load input"], "pins": [], "typed_interfaces": [{"id": "load_input", "name": "load input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_driver", "from": "source", "to": "driver", "label": "Source input", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_out", "to_interface_id": "driver_source"},
                    {"id": "controller_to_driver", "from": "controller", "to": "driver", "label": "Control input", "interface": "Control", "kind": "control", "wire_kind": "data", "from_interface_id": "controller_control", "to_interface_id": "driver_control"},
                    {"id": "driver_to_load", "from": "driver", "to": "load", "label": "Load output", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "driver_load", "to_interface_id": "load_input"},
                ],
                "workflow_steps": workflow_step(["source", "controller", "driver", "load"], ["source", "controller", "driver", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        self.assertEqual([], validate_driver_interface_invariants(normalized, messages("make a controlled load")))

    def test_external_charger_and_adapter_are_not_collapsed_into_one_source(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "external_charger", "name": "User-provided USB-C PD wall charger", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "User-provided USB-C PD wall charger", "why": "External operating energy source", "notes": "External 12V VBUS source"},
                    {"id": "sink_adapter", "name": "USB-C PD sink trigger module", "category": "Connector", "quantity": 1, "required": True, "exact_part": "USB-C PD sink trigger module", "why": "Negotiates and exposes the external source rail", "notes": "Power negotiation adapter, not the true energy source"},
                    {"id": "load", "name": "12V load module", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V load module", "why": "Consumes the exposed rail", "notes": "12V input"},
                ],
                "components": [
                    {"id": "external_charger", "label": "User-provided USB-C PD wall charger", "type": "Power Source", "layer": "power", "role": "External power source owned by the user.", "part_id": "external_charger", "voltage": "12V VBUS", "interfaces": ["USB-C VBUS 12V output"], "pins": ["VBUS", "GND"], "typed_interfaces": [{"id": "charger_vbus", "name": "USB-C VBUS 12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "sink_adapter", "label": "USB-C PD sink trigger", "type": "Connector", "layer": "power", "role": "Power negotiation adapter between source and internal rail.", "part_id": "sink_adapter", "voltage": "12V VBUS pass-through", "interfaces": ["USB-C VBUS input", "12V output"], "pins": ["VBUS", "GND", "OUT+", "OUT-"], "typed_interfaces": [{"id": "sink_vbus_in", "name": "USB-C VBUS input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "sink_12v_out", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "load", "label": "12V load module", "type": "Actuator", "layer": "actuator", "role": "Uses the negotiated rail.", "part_id": "load", "voltage": "12V", "interfaces": ["12V input"], "pins": ["+", "-"], "typed_interfaces": [{"id": "load_12v", "name": "12V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "charger_to_sink", "from": "external_charger", "to": "sink_adapter", "label": "USB-C VBUS 12V", "interface": "USB-C VBUS", "kind": "resource", "wire_kind": "power", "from_interface_id": "charger_vbus", "to_interface_id": "sink_vbus_in", "from_pin": "VBUS/GND", "to_pin": "VBUS/GND", "wire": "power pair"},
                    {"id": "sink_to_load", "from": "sink_adapter", "to": "load", "label": "12V output", "interface": "12V power", "kind": "resource", "wire_kind": "power", "from_interface_id": "sink_12v_out", "to_interface_id": "load_12v", "from_pin": "OUT+/OUT-", "to_pin": "+/-", "wire": "power pair"},
                ],
                "workflow_steps": workflow_step(["external_charger", "sink_adapter", "load"], ["external_charger", "sink_adapter", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        architecture = normalized["architecture"]
        kinds = {component["id"]: component_kind(component) for component in architecture["components"]}
        self.assertEqual("external_power_source", kinds["external_charger"])
        self.assertEqual("connector", kinds["sink_adapter"])
        self.assertEqual("external", architecture["materials"][0]["selected_status"])
        self.assertNotIn("external_charger", [item["id"] for item in architecture["selected_bom"]])

    def test_fuse_protection_node_can_satisfy_power_path_protection(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V 10A DC supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V 10A DC supply", "why": "Power", "notes": "12V 10A output"},
                    {"id": "fuse", "name": "Inline 5A fuse holder", "category": "Passive", "quantity": 1, "required": True, "exact_part": "Inline 5A fuse holder", "why": "Carries operating current and protects the rail", "notes": "5A fused power path"},
                    {"id": "driver", "name": "12V 5A load driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "12V 5A load driver", "why": "Switches load current", "notes": "12V source input, 5A load output"},
                    {"id": "load", "name": "12V 3A load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V 3A load", "why": "Output", "notes": "12V 3A input"},
                ],
                "components": [
                    {"id": "source", "label": "12V 10A supply", "type": "Power Source", "layer": "power", "role": "Provides source rail.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": ["+", "-"], "typed_interfaces": [{"id": "source_out", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "fuse", "label": "Inline 5A fuse holder", "type": "Passive", "layer": "power", "role": "Live fused protection node in the operating current path.", "part_id": "fuse", "voltage": "12V 5A", "interfaces": ["fused input", "fused output"], "pins": ["IN", "OUT"], "typed_interfaces": [{"id": "fuse_in", "name": "fused input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "fuse_out", "name": "fused output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "driver", "label": "12V 5A load driver", "type": "Driver", "layer": "actuator", "role": "Switches fused power to the load.", "part_id": "driver", "voltage": "12V", "interfaces": ["source input", "load output"], "pins": ["VIN", "OUT"], "typed_interfaces": [{"id": "driver_in", "name": "source input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "driver_out", "name": "load output", "kind": "resource", "direction": "output", "interface_role": "load_output", "confidence": 0.95}]},
                    {"id": "load", "label": "12V 3A load", "type": "Actuator", "layer": "actuator", "role": "Consumes driver output.", "part_id": "load", "voltage": "12V 3A", "interfaces": ["12V input"], "pins": ["+", "-"], "typed_interfaces": [{"id": "load_in", "name": "12V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_fuse", "from": "source", "to": "fuse", "label": "12V fused input", "interface": "12V power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_out", "to_interface_id": "fuse_in"},
                    {"id": "fuse_to_driver", "from": "fuse", "to": "driver", "label": "12V fused rail", "interface": "12V fused", "kind": "resource", "wire_kind": "power", "from_interface_id": "fuse_out", "to_interface_id": "driver_in"},
                    {"id": "driver_to_load", "from": "driver", "to": "load", "label": "load output", "interface": "12V load", "kind": "resource", "wire_kind": "power", "from_interface_id": "driver_out", "to_interface_id": "load_in"},
                ],
                "workflow_steps": workflow_step(["source", "fuse", "driver", "load"], ["source", "fuse", "driver", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        self.assertEqual("power_distribution", component_kind(next(c for c in normalized["architecture"]["components"] if c["id"] == "fuse")))
        warning_text = "\n".join(validate_generic_compatibility(normalized["architecture"])).lower()
        self.assertNotIn("protection missing", warning_text)
        role_path_text = "\n".join(validate_role_paths(normalized["architecture"])).lower()
        self.assertNotIn("driver power path missing", role_path_text)

    def test_sensor_has_separate_power_ground_and_data_paths(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "5V regulated source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V regulated source", "why": "Power", "notes": "5V output"},
                    {"id": "sensor", "name": "I2C sensor module", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "I2C sensor module", "why": "Measures input", "notes": "5V input, I2C data output"},
                    {"id": "controller", "name": "I2C controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "I2C controller module", "why": "Reads sensor", "notes": "5V input, I2C bus"},
                ],
                "components": [
                    {"id": "source", "label": "5V source", "type": "Power Source", "layer": "power", "role": "Provides regulated 5V.", "part_id": "source", "voltage": "5V", "interfaces": ["5V output"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "source_5v", "name": "5V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "sensor", "label": "I2C sensor", "type": "Sensor", "layer": "sensor", "role": "Outputs sensor readings over I2C.", "part_id": "sensor", "voltage": "5V", "interfaces": ["5V input", "I2C data"], "pins": ["VCC", "GND", "SDA", "SCL"], "typed_interfaces": [{"id": "sensor_5v", "name": "5V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "sensor_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "controller", "label": "I2C controller", "type": "Controller", "layer": "compute", "role": "Reads sensor data.", "part_id": "controller", "voltage": "5V", "interfaces": ["5V input", "I2C data"], "pins": ["5V", "GND", "SDA", "SCL"], "typed_interfaces": [{"id": "controller_5v", "name": "5V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "controller_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_sensor", "from": "source", "to": "sensor", "label": "5V sensor power", "interface": "5V/GND", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_5v", "to_interface_id": "sensor_5v", "from_pin": "5V/GND", "to_pin": "VCC/GND", "wire": "power pair"},
                    {"id": "sensor_to_controller", "from": "sensor", "to": "controller", "label": "I2C data", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_interface_id": "sensor_i2c", "to_interface_id": "controller_i2c", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair"},
                ],
                "workflow_steps": workflow_step(["source", "sensor", "controller"], ["source", "sensor", "controller"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        all_connections = normalized["architecture"]["connections"]
        connections = {connection["id"]: connection for connection in all_connections}
        sensor_power = [
            connection for connection in all_connections
            if connection["from"] == "source" and connection["to"] == "sensor"
        ]
        self.assertEqual(
            {"positive_power", "ground"},
            {connection["classification"] for connection in sensor_power},
        )
        self.assertTrue(all(connection["wire_kind"] == "power" for connection in sensor_power))
        self.assertEqual("data", connections["sensor_to_controller"]["wire_kind"])
        i2c_members = {member["wire_label"] for member in connections["sensor_to_controller"]["member_wires"]}
        self.assertEqual({"I2C_SDA", "I2C_SCL"}, i2c_members)
        self.assertNotIn("sensor information path missing", "\n".join(validate_role_paths(normalized["architecture"])).lower())

    def test_display_has_separate_power_and_i2c_data_paths(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "3.3V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "3.3V source", "why": "Power", "notes": "3.3V output"},
                    {"id": "controller", "name": "Display controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Display controller module", "why": "Updates display", "notes": "I2C bus"},
                    {"id": "display", "name": "I2C display module", "category": "Display", "quantity": 1, "required": True, "exact_part": "I2C display module", "why": "Shows output", "notes": "3.3V input and I2C data"},
                ],
                "components": [
                    {"id": "source", "label": "3.3V source", "type": "Power Source", "layer": "power", "role": "Provides logic rail.", "part_id": "source", "voltage": "3.3V", "interfaces": ["3.3V output"], "pins": ["3V3", "GND"], "typed_interfaces": [{"id": "source_3v3", "name": "3.3V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "controller", "label": "Display controller", "type": "Controller", "layer": "compute", "role": "Sends display updates.", "part_id": "controller", "voltage": "3.3V", "interfaces": ["I2C data"], "pins": ["SDA", "SCL"], "typed_interfaces": [{"id": "controller_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "display", "label": "I2C display", "type": "Display", "layer": "display", "role": "Receives data and power separately.", "part_id": "display", "voltage": "3.3V", "interfaces": ["3.3V input", "I2C data"], "pins": ["VCC", "GND", "SDA", "SCL"], "typed_interfaces": [{"id": "display_3v3", "name": "3.3V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "display_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_display", "from": "source", "to": "display", "label": "3.3V display power", "interface": "3.3V/GND", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_3v3", "to_interface_id": "display_3v3", "from_pin": "3V3/GND", "to_pin": "VCC/GND", "wire": "power pair"},
                    {"id": "controller_to_display", "from": "controller", "to": "display", "label": "I2C display bus", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_interface_id": "controller_i2c", "to_interface_id": "display_i2c", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair"},
                ],
                "workflow_steps": workflow_step(["source", "controller", "display"], ["source", "controller", "display"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        all_connections = normalized["architecture"]["connections"]
        connections = {connection["id"]: connection for connection in all_connections}
        display_power = [
            connection for connection in all_connections
            if connection["from"] == "source" and connection["to"] == "display"
        ]
        self.assertEqual(
            {"positive_power", "ground"},
            {connection["classification"] for connection in display_power},
        )
        self.assertTrue(all(connection["wire_kind"] == "power" for connection in display_power))
        self.assertEqual("data", connections["controller_to_display"]["wire_kind"])
        self.assertEqual({"I2C_SDA", "I2C_SCL"}, {member["wire_label"] for member in connections["controller_to_display"]["member_wires"]})

    def test_pullup_resistor_support_does_not_make_sensor_interface_unresolved(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "I2C controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "I2C controller module", "why": "Reads bus", "notes": "I2C"},
                    {"id": "sensor", "name": "I2C sensor module", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "I2C sensor module", "why": "Measures input", "notes": "I2C with 4.7k pullup resistors"},
                    {"id": "pullups", "name": "4.7k pullup resistors", "category": "Passive", "quantity": 2, "required": True, "exact_part": "4.7k resistor pair", "why": "Supports the I2C interface", "notes": "Interface support passives"},
                ],
                "components": [
                    {"id": "controller", "label": "I2C controller", "type": "Controller", "layer": "compute", "role": "Reads sensor.", "part_id": "controller", "voltage": "3.3V", "interfaces": ["I2C data"], "pins": ["SDA", "SCL"], "typed_interfaces": [{"id": "controller_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "sensor", "label": "I2C sensor", "type": "Sensor", "layer": "sensor", "role": "I2C output with pullup resistor support.", "part_id": "sensor", "voltage": "3.3V", "interfaces": ["I2C data with pullup support"], "pins": ["SDA", "SCL"], "typed_interfaces": [{"id": "sensor_i2c", "name": "I2C data with 4.7k pullup support", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "i2c", "from": "sensor", "to": "controller", "label": "I2C data", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_interface_id": "sensor_i2c", "to_interface_id": "controller_i2c", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair"}
                ],
                "workflow_steps": workflow_step(["controller", "sensor"], ["controller", "sensor", "pullups"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        sensor = next(component for component in normalized["architecture"]["components"] if component["id"] == "sensor")
        self.assertIn("pullup", " ".join(sensor["typed_interfaces"][0].get("support_requirements") or []))
        issue_text = "\n".join(validate_interface_model(normalized["architecture"])).lower()
        self.assertNotIn("interface uncertainty unresolved", issue_text)

    def test_mosfet_gate_drain_source_roles_are_not_interchangeable(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V output"},
                    {"id": "controller", "name": "GPIO controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "GPIO controller module", "why": "Control", "notes": "GPIO18 output"},
                    {"id": "mosfet", "name": "Logic-level MOSFET power stage", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Logic-level MOSFET power stage", "why": "Low-side switching driver", "notes": "gate input, drain switched return, source ground reference"},
                    {"id": "load", "name": "12V load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V load", "why": "Output", "notes": "12V input"},
                    {"id": "ground", "name": "Common ground bus", "category": "Power Distribution", "quantity": 1, "required": True, "exact_part": "Common ground bus", "why": "Ground reference", "notes": "Common ground"},
                ],
                "components": [
                    {"id": "source", "label": "12V source", "type": "Power Source", "layer": "power", "role": "Provides load positive rail.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": ["+", "-"], "typed_interfaces": [{"id": "source_12v", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "controller", "label": "GPIO controller", "type": "Controller", "layer": "compute", "role": "Drives MOSFET gate.", "part_id": "controller", "voltage": "3.3V logic", "interfaces": ["GPIO18 output"], "pins": ["GPIO18"], "typed_interfaces": [{"id": "controller_gpio18", "name": "GPIO18 output", "kind": "control", "direction": "output", "confidence": 0.95}]},
                    {"id": "mosfet", "label": "Logic-level MOSFET stage", "type": "Driver", "layer": "actuator", "role": "Generic low-side driver with distinct gate, drain, and source roles.", "part_id": "mosfet", "voltage": "12V load path", "interfaces": ["gate input", "drain switched return", "source ground reference"], "pins": ["G", "D", "S"], "typed_interfaces": [{"id": "mosfet_gate", "name": "gate input", "kind": "control", "direction": "input", "interface_role": "control_input", "confidence": 0.95}, {"id": "mosfet_drain", "name": "drain switched return", "kind": "resource", "direction": "output", "interface_role": "switched_return", "confidence": 0.95}, {"id": "mosfet_source", "name": "source ground reference", "kind": "resource", "direction": "bidirectional", "interface_role": "ground_reference", "confidence": 0.95}]},
                    {"id": "load", "label": "12V load", "type": "Actuator", "layer": "actuator", "role": "Load positive ties to source, negative returns through MOSFET.", "part_id": "load", "voltage": "12V", "interfaces": ["12V positive input", "negative switched return"], "pins": ["+", "-"], "typed_interfaces": [{"id": "load_pos", "name": "12V positive input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "load_neg", "name": "negative switched return", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}]},
                    {"id": "ground", "label": "Common ground bus", "type": "Power Distribution", "layer": "power", "role": "Shared ground reference.", "part_id": "ground", "voltage": "0V", "interfaces": ["ground reference"], "pins": ["GND"], "typed_interfaces": [{"id": "ground_ref", "name": "ground reference", "kind": "resource", "direction": "bidirectional", "interface_role": "ground_reference", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "load_positive", "from": "source", "to": "load", "label": "12V load positive", "interface": "12V load +", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_12v", "to_interface_id": "load_pos", "from_pin": "+", "to_pin": "+"},
                    {"id": "gate_control", "from": "controller", "to": "mosfet", "label": "GPIO18 gate control", "interface": "GPIO18 gate", "kind": "control", "wire_kind": "data", "from_pin": "GPIO18", "to_pin": "G"},
                    {"id": "switched_return", "from": "mosfet", "to": "load", "label": "load negative switched return", "interface": "MOSFET drain to load -", "kind": "resource", "wire_kind": "power", "from_pin": "D", "to_pin": "-"},
                    {"id": "source_ground", "from": "mosfet", "to": "ground", "label": "MOSFET source to ground", "interface": "source ground reference", "kind": "resource", "wire_kind": "power", "from_pin": "S", "to_pin": "GND"},
                ],
                "workflow_steps": workflow_step(["source", "controller", "mosfet", "load", "ground"], ["source", "controller", "mosfet", "load", "ground"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connections = {connection["id"]: connection for connection in normalized["architecture"]["connections"]}
        self.assertEqual("mosfet_gate", connections["gate_control"]["to_interface_id"])
        self.assertEqual("mosfet_drain", connections["switched_return"]["from_interface_id"])
        self.assertEqual("mosfet_source", connections["source_ground"]["from_interface_id"])
        self.assertNotEqual(connections["switched_return"]["from_interface_id"], connections["source_ground"]["from_interface_id"])
        labels = {connection["wire_label"] for connection in connections.values()}
        self.assertIn("GPIO18_GATE", labels)
        self.assertIn("LOAD_NEG_SWITCHED", labels)
        self.assertIn("GND_COMMON", labels)
        self.assertTrue(any(label.startswith("LOAD_POS_12V") for label in labels))

    def test_pwm_capable_driver_does_not_imply_pwm_compatible_load(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V"},
                    {"id": "driver", "name": "PWM-capable load driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "PWM-capable load driver", "why": "Controls output", "notes": "12V input, PWM switching output"},
                    {"id": "load", "name": "12V generic load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "12V generic load", "why": "Output", "notes": "12V input"},
                ],
                "components": [
                    {"id": "source", "label": "12V source", "type": "Power Source", "layer": "power", "role": "Provides power.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": [], "typed_interfaces": [{"id": "source_out", "name": "12V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "driver", "label": "PWM-capable load driver", "type": "Driver", "layer": "actuator", "role": "PWM-capable driver output.", "part_id": "driver", "voltage": "12V", "interfaces": ["source input", "PWM switched load output"], "pins": [], "typed_interfaces": [{"id": "driver_in", "name": "source input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "driver_out", "name": "PWM switched load output", "kind": "resource", "direction": "output", "interface_role": "load_output", "confidence": 0.95}]},
                    {"id": "load", "label": "12V generic load", "type": "Actuator", "layer": "actuator", "role": "Consumes switched power; PWM tolerance not specified.", "part_id": "load", "voltage": "12V", "interfaces": ["12V input"], "pins": [], "typed_interfaces": [{"id": "load_in", "name": "12V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_driver", "from": "source", "to": "driver", "label": "12V source power", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_out", "to_interface_id": "driver_in"},
                    {"id": "driver_to_load", "from": "driver", "to": "load", "label": "PWM switched load output", "interface": "PWM power output", "kind": "resource", "wire_kind": "power", "from_interface_id": "driver_out", "to_interface_id": "load_in"},
                ],
                "workflow_steps": workflow_step(["source", "driver", "load"], ["source", "driver", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        warning_text = "\n".join(validate_generic_compatibility(normalized["architecture"])).lower()
        self.assertIn("load pwm tolerance unverified", warning_text)
        self.assertNotIn("interface compatibility incompatible", "\n".join(validate_interface_model(normalized["architecture"])).lower())

    def test_every_electrical_connection_has_traceable_net_fields_and_non_generic_label(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "5V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V source", "why": "Power", "notes": "5V output"},
                    {"id": "controller", "name": "Controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Controller module", "why": "Control", "notes": "I2C"},
                    {"id": "display", "name": "I2C display module", "category": "Display", "quantity": 1, "required": True, "exact_part": "I2C display module", "why": "Output", "notes": "5V and I2C"},
                ],
                "components": [
                    {"id": "source", "label": "5V source", "type": "Power Source", "layer": "power", "role": "Power.", "part_id": "source", "voltage": "5V", "interfaces": ["5V output"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "source_5v", "name": "5V output", "kind": "resource", "direction": "output", "confidence": 0.95}]},
                    {"id": "controller", "label": "Controller module", "type": "Controller", "layer": "compute", "role": "Sends I2C.", "part_id": "controller", "voltage": "5V", "interfaces": ["I2C data"], "pins": ["SDA", "SCL"], "typed_interfaces": [{"id": "controller_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                    {"id": "display", "label": "I2C display module", "type": "Display", "layer": "display", "role": "Powered display with data bus.", "part_id": "display", "voltage": "5V", "interfaces": ["5V input", "I2C data"], "pins": ["VCC", "GND", "SDA", "SCL"], "typed_interfaces": [{"id": "display_5v", "name": "5V input", "kind": "resource", "direction": "input", "interface_role": "source_input", "confidence": 0.95}, {"id": "display_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "display_power", "from": "source", "to": "display", "label": "Resource", "interface": "5V/GND", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_5v", "to_interface_id": "display_5v", "from_pin": "5V/GND", "to_pin": "VCC/GND", "wire": "power pair"},
                    {"id": "display_i2c", "from": "controller", "to": "display", "label": "Data", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_interface_id": "controller_i2c", "to_interface_id": "display_i2c", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair"},
                ],
                "workflow_steps": workflow_step(["source", "controller", "display"], ["source", "controller", "display"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = apply_design_gate(normalize_architecture_response(raw), [])
        generic = {"Resource", "Data", "Control", "Connection"}
        for connection in normalized["architecture"]["connections"]:
            if connection["wire_kind"] == "mechanical":
                continue
            for field in ["net_id", "net_name", "wire_label", "from_terminal", "to_terminal"]:
                self.assertTrue(str(connection.get(field) or "").strip(), field)
            self.assertNotIn(connection.get("short_label"), generic)
        review_ids = {item["net_id"] for item in normalized["architecture"]["connection_review"]}
        self.assertTrue(all(connection["net_id"] in review_ids for connection in normalized["architecture"]["connections"]))
        workflow_text = "\n".join(
            "\n".join(step.get("connections_to_make") or [])
            for step in normalized["architecture"]["workflow_steps"]
        )
        self.assertIn("I2C_BUS", workflow_text)

    def test_logic_voltage_is_separate_from_load_voltage(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "24V DC supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "24V DC supply", "why": "Load power", "notes": "24V output"},
                    {"id": "controller", "name": "3.3V controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "3.3V controller module", "why": "Control source", "notes": "3.3V GPIO"},
                    {"id": "driver", "name": "24V load driver", "category": "Driver", "quantity": 1, "required": True, "exact_part": "24V driver module", "why": "Drives load", "notes": "24V power input, 3.3V or 5V control input, 24V load output"},
                    {"id": "load", "name": "24V load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "24V load", "why": "Output load", "notes": "24V input"},
                ],
                "components": [
                    {"id": "source", "label": "24V supply", "type": "Power Source", "layer": "power", "role": "Provides load power.", "part_id": "source", "voltage": "24V", "interfaces": ["24V output"], "pins": ["+", "-"], "typed_interfaces": [{"id": "source_24v", "name": "24V output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "24V"}, "confidence": 0.95}]},
                    {"id": "controller", "label": "3.3V controller", "type": "Controller", "layer": "compute", "role": "Provides a logic control signal.", "part_id": "controller", "voltage": "3.3V logic", "interfaces": ["GPIO output"], "pins": ["GPIO"], "typed_interfaces": [{"id": "controller_gpio", "name": "GPIO output", "kind": "signal", "direction": "output", "provided_properties": {"logic_level": "3.3V"}, "confidence": 0.95}]},
                    {"id": "driver", "label": "24V load driver", "type": "Driver", "layer": "actuator", "role": "Separates high-voltage load power from low-voltage logic control.", "part_id": "driver", "voltage": "24V power input, 3.3V/5V control input, 24V load output", "interfaces": ["24V input", "logic control input", "24V load output"], "pins": ["VIN", "GND", "CTRL", "OUT"], "typed_interfaces": [{"id": "driver_power", "name": "24V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "24V"}, "confidence": 0.95}, {"id": "driver_control", "name": "logic control input", "kind": "signal", "direction": "input", "required_properties": {"logic_level": "3.3V/5V"}, "confidence": 0.95}, {"id": "driver_output", "name": "24V load output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "24V"}, "confidence": 0.95}]},
                    {"id": "load", "label": "24V actuator load", "type": "Actuator", "layer": "actuator", "role": "Consumes driver output.", "part_id": "load", "voltage": "24V input", "interfaces": ["24V input"], "pins": ["+", "-"], "typed_interfaces": [{"id": "load_power", "name": "24V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "24V"}, "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "source_to_driver", "from": "source", "to": "driver", "label": "24V driver power", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "source_24v", "to_interface_id": "driver_power", "from_pin": "+/-", "to_pin": "VIN/GND", "wire": "power pair", "description": "Source powers the driver load stage."},
                    {"id": "controller_to_driver", "from": "controller", "to": "driver", "label": "Logic control", "interface": "GPIO", "kind": "signal", "wire_kind": "data", "from_interface_id": "controller_gpio", "to_interface_id": "driver_control", "from_pin": "GPIO", "to_pin": "CTRL", "wire": "signal lead", "description": "Controller commands the driver."},
                    {"id": "driver_to_load", "from": "driver", "to": "load", "label": "24V load output", "interface": "Power", "kind": "resource", "wire_kind": "power", "from_interface_id": "driver_output", "to_interface_id": "load_power", "from_pin": "OUT/GND", "to_pin": "+/-", "wire": "load power pair", "description": "Driver output powers the load."},
                ],
                "workflow_steps": workflow_step(["source", "controller", "driver", "load"], ["source", "controller", "driver", "load"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        self.assertEqual([], validate_interface_model(normalized["architecture"]))

    def test_receiver_and_transmitter_names_do_not_create_role_mismatch(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "receiver", "name": "Onboard command receiver", "category": "Communication", "quantity": 1, "required": True, "exact_part": "Onboard command receiver", "why": "Receives command payload", "notes": "RF control receiver"},
                    {"id": "transmitter", "name": "Telemetry transmitter module", "category": "Communication", "quantity": 1, "required": True, "exact_part": "Telemetry transmitter module", "why": "Sends telemetry payload", "notes": "RF output transmitter"},
                ],
                "components": [
                    {"id": "receiver", "label": "Onboard command receiver", "type": "Communication", "layer": "communication", "role": "Onboard receiver for command payload.", "part_id": "receiver", "voltage": "5V", "interfaces": ["RF input", "data output"], "pins": []},
                    {"id": "transmitter", "label": "Telemetry transmitter module", "type": "Communication", "layer": "communication", "role": "Output transmitter for telemetry payload.", "part_id": "transmitter", "voltage": "5V", "interfaces": ["data input", "RF output"], "pins": []},
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        warning_text = "\n".join(validate_generic_compatibility(normalized["architecture"])).lower()
        self.assertNotIn("role mismatch", warning_text)

    def test_driver_invariant_requires_power_signal_and_output_paths(self):
        base = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "12V source", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "12V source", "why": "Power", "notes": "12V"},
                    {"id": "controller", "name": "Controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Controller module", "why": "Signal", "notes": "GPIO"},
                    {"id": "driver", "name": "Driver module", "category": "Driver", "quantity": 1, "required": True, "exact_part": "Driver module", "why": "Drives load", "notes": "12V input, signal input, load output"},
                    {"id": "load", "name": "Output load", "category": "Actuator", "quantity": 1, "required": True, "exact_part": "Output load", "why": "Result", "notes": "12V"},
                ],
                "components": [
                    {"id": "source", "label": "12V source", "type": "Power Source", "layer": "power", "role": "Provides power.", "part_id": "source", "voltage": "12V", "interfaces": ["12V output"], "pins": []},
                    {"id": "controller", "label": "Controller module", "type": "Controller", "layer": "compute", "role": "Provides control signal.", "part_id": "controller", "voltage": "5V", "interfaces": ["GPIO output"], "pins": []},
                    {"id": "driver", "label": "Driver module", "type": "Driver", "layer": "actuator", "role": "Needs power, signal, and output paths.", "part_id": "driver", "voltage": "12V", "interfaces": ["12V input", "signal input", "load output"], "pins": []},
                    {"id": "load", "label": "Output load", "type": "Actuator", "layer": "actuator", "role": "Consumes driver output.", "part_id": "load", "voltage": "12V", "interfaces": ["load input"], "pins": []},
                ],
                "connections": [
                    {"id": "power", "from": "source", "to": "driver", "label": "Driver power", "interface": "Power", "kind": "resource", "wire_kind": "power"},
                    {"id": "output", "from": "driver", "to": "load", "label": "Load output", "interface": "Power", "kind": "resource", "wire_kind": "power"},
                ],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        missing_signal = normalize_architecture_response(base)
        issue_text = "\n".join(validate_driver_interface_invariants(missing_signal, messages("make a controlled load"))).lower()
        self.assertIn("driver input/control missing", issue_text)

        fixed = normalize_architecture_response(json_with_connection(base, {"id": "signal", "from": "controller", "to": "driver", "label": "Control signal", "interface": "GPIO", "kind": "signal", "wire_kind": "data"}))
        fixed_text = "\n".join(validate_driver_interface_invariants(fixed, messages("make a controlled load"))).lower()
        self.assertNotIn("driver input/control missing", fixed_text)

    def test_latest_new_build_prompt_ignores_stale_canvas(self):
        canvas = {"nodes": [{"id": "old_audio_amp"}], "edges": [{"from": "old_audio_amp", "to": "old_speaker"}]}
        fresh = safe_canvas_for_generation(messages("build me a weather station"), canvas)
        self.assertTrue(fresh["ignored_previous_canvas"])
        self.assertEqual([], fresh["nodes"])

        modify_current = safe_canvas_for_generation(messages("modify this design to add a sensor"), canvas)
        self.assertEqual(1, modify_current["node_count"])
        self.assertNotIn("ignored_previous_canvas", modify_current)

    def test_workflow_alias_references_resolve_to_real_ids(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "supply_material", "name": "Named 5V supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "Named 5V supply", "why": "Power", "notes": "5V"},
                    {"id": "module_material", "name": "Named powered module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Named powered module", "why": "Consumes power", "notes": "5V"},
                ],
                "components": [
                    {"id": "supply_component", "label": "Named 5V supply", "type": "Power Source", "layer": "power", "role": "Provides power.", "part_id": "supply_material", "voltage": "5V", "interfaces": ["5V output"], "pins": []},
                    {"id": "module_component", "label": "Named powered module", "type": "Controller", "layer": "compute", "role": "Consumes power.", "part_id": "module_material", "voltage": "5V", "interfaces": ["5V input"], "pins": []},
                ],
                "connections": [
                    {"id": "power", "from": "supply_component", "to": "module_component", "label": "5V power", "interface": "Power", "kind": "resource", "wire_kind": "power"}
                ],
                "workflow_steps": [
                    {"order": 1, "title": "Wire power", "goal": "Power module", "description": "Connect supply to module.", "component_ids": ["Named 5V supply", "Named powered module"], "material_ids": ["Named 5V supply", "Named powered module"], "connections_to_make": ["Connect 5V and ground."], "test": "Verify 5V at module."}
                ],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        step = normalized["architecture"]["workflow_steps"][0]
        self.assertEqual(["supply_component", "module_component"], step["component_ids"])
        self.assertEqual(["supply_material", "module_material"], step["material_ids"])

    def test_legacy_interface_names_resolve_connection_endpoints(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller module", "why": "Coordinates data", "notes": "I2C capable"},
                    {"id": "sensor", "name": "sensor module", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "sensor module", "why": "Provides data", "notes": "I2C capable"},
                ],
                "components": [
                    {"id": "controller", "label": "controller module", "type": "Controller", "layer": "compute", "role": "Reads data", "part_id": "controller", "voltage": "3.3V", "interfaces": ["I2C data"], "pins": ["SDA", "SCL"]},
                    {"id": "sensor", "label": "sensor module", "type": "Sensor", "layer": "sensor", "role": "Measures input", "part_id": "sensor", "voltage": "3.3V", "interfaces": ["I2C data"], "pins": ["SDA", "SCL"]},
                ],
                "connections": [
                    {"id": "i2c", "from": "controller", "to": "sensor", "label": "I2C data", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair", "description": "Shared data bus"}
                ],
                "workflow_steps": workflow_step(["controller", "sensor"], ["controller", "sensor"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = normalized["architecture"]["connections"][0]
        self.assertTrue(connection["from_interface_id"])
        self.assertTrue(connection["to_interface_id"])
        self.assertNotIn("unspecified", connection["from_interface_id"])
        self.assertNotIn("unspecified", connection["to_interface_id"])
        self.assertEqual("compatible", connection["compatibility_status"])

    def test_directional_interface_hint_and_same_previous_resolve_endpoints(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller module", "why": "Sends signals", "notes": "3.3V signal output"},
                    {"id": "endpoint_a", "name": "endpoint A module", "category": "Display", "quantity": 1, "required": True, "exact_part": "endpoint A module", "why": "Receives signal", "notes": "3.3V signal input"},
                    {"id": "endpoint_b", "name": "endpoint B module", "category": "Display", "quantity": 1, "required": True, "exact_part": "endpoint B module", "why": "Receives signal", "notes": "3.3V signal input"},
                ],
                "components": [
                    {"id": "controller", "label": "controller module", "type": "Controller", "layer": "compute", "role": "Sends control signals.", "part_id": "controller", "voltage": "3.3V", "interfaces": ["CTRL_OUT"], "pins": ["CTRL"], "typed_interfaces": [{"id": "controller_ctrl_out", "name": "CTRL_OUT", "kind": "signal", "direction": "output", "confidence": 0.95}]},
                    {"id": "endpoint_a", "label": "endpoint A module", "type": "Display", "layer": "display", "role": "Receives a signal.", "part_id": "endpoint_a", "voltage": "3.3V", "interfaces": ["SIGNAL_IN"], "pins": ["IN"], "typed_interfaces": [{"id": "endpoint_a_signal_in", "name": "SIGNAL_IN", "kind": "signal", "direction": "input", "confidence": 0.95}]},
                    {"id": "endpoint_b", "label": "endpoint B module", "type": "Display", "layer": "display", "role": "Receives a signal.", "part_id": "endpoint_b", "voltage": "3.3V", "interfaces": ["SIGNAL_IN"], "pins": ["IN"], "typed_interfaces": [{"id": "endpoint_b_signal_in", "name": "SIGNAL_IN", "kind": "signal", "direction": "input", "confidence": 0.95}]},
                ],
                "connections": [
                    {"id": "endpoint_a_signal", "from": "controller", "to": "endpoint_a", "label": "Control signal", "interface": "CTRL_OUT -> SIGNAL_IN", "kind": "signal", "wire_kind": "data", "from_pin": "CTRL", "to_pin": "IN", "wire": "signal lead", "description": "Controller signal enters endpoint A."},
                    {"id": "endpoint_b_signal", "from": "controller", "to": "endpoint_b", "label": "Same as previous", "interface": "Same as previous", "kind": "signal", "wire_kind": "data", "from_pin": "Same as previous", "to_pin": "Same as previous", "wire": "signal lead", "description": "Endpoint B repeats the same signal interface."},
                ],
                "workflow_steps": workflow_step(["controller", "endpoint_a", "endpoint_b"], ["controller", "endpoint_a", "endpoint_b"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connections = {connection["id"]: connection for connection in normalized["architecture"]["connections"]}
        self.assertEqual("controller_ctrl_out", connections["endpoint_a_signal"]["from_interface_id"])
        self.assertEqual("endpoint_a_signal_in", connections["endpoint_a_signal"]["to_interface_id"])
        self.assertEqual("controller_ctrl_out", connections["endpoint_b_signal"]["from_interface_id"])
        self.assertEqual("endpoint_b_signal_in", connections["endpoint_b_signal"]["to_interface_id"])
        self.assertEqual("compatible", connections["endpoint_b_signal"]["compatibility_status"])

    def test_source_self_connection_is_repaired_to_upstream_component(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "usb_supply", "name": "5V USB supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V 2A USB supply", "why": "Provides power", "notes": "5V 2A output"},
                    {"id": "controller", "name": "controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller module", "why": "Consumes power", "notes": "5V input"},
                ],
                "components": [
                    {"id": "usb_supply", "label": "5V USB supply", "type": "Power Source", "layer": "power", "role": "Provides regulated 5V power.", "part_id": "usb_supply", "voltage": "5V 2A", "interfaces": ["5V output"], "pins": ["5V", "GND"]},
                    {"id": "controller", "label": "controller module", "type": "Controller", "layer": "compute", "role": "Consumes 5V input power.", "part_id": "controller", "voltage": "5V input", "interfaces": ["5V input"], "pins": ["5V", "GND"]},
                ],
                "connections": [
                    {"id": "bad_self_power", "from": "controller", "to": "controller", "label": "5V input from USB supply", "interface": "Power output -> 5V input", "kind": "resource", "wire_kind": "power", "from_pin": "USB 5V/GND", "to_pin": "5V/GND", "wire": "power pair", "description": "Input power from supply enters the controller."}
                ],
                "workflow_steps": workflow_step(["usb_supply", "controller"], ["usb_supply", "controller"]),
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        connection = normalized["architecture"]["connections"][0]
        self.assertEqual("usb_supply", connection["from"])
        self.assertEqual("controller", connection["to"])
        self.assertNotEqual(connection["from"], connection["to"])

    def test_repeated_identical_components_are_grouped_by_quantity(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "Status controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Status controller module", "why": "Drives indicators", "notes": "5V GPIO outputs"},
                    {"id": "indicator", "name": "Panel indicator", "category": "Display", "quantity": 2, "required": True, "exact_part": "5V panel indicator", "why": "Shows state", "notes": "Two identical indicators"},
                ],
                "components": [
                    {"id": "controller", "label": "Status controller module", "type": "Controller", "layer": "compute", "role": "Drives the repeated indicators.", "part_id": "controller", "voltage": "5V", "interfaces": ["GPIO output"], "pins": ["GPIO1", "GPIO2"], "typed_interfaces": [{"id": "controller_gpio", "name": "GPIO output", "kind": "signal", "direction": "output", "confidence": 0.9}]},
                    {"id": "indicator_1", "label": "Panel indicator", "type": "Display", "layer": "display", "role": "Shows status.", "part_id": "indicator", "voltage": "5V", "interfaces": ["GPIO input"], "pins": ["IN", "GND"], "typed_interfaces": [{"id": "indicator_1_gpio", "name": "GPIO input", "kind": "signal", "direction": "input", "confidence": 0.9}]},
                    {"id": "indicator_2", "label": "Panel indicator", "type": "Display", "layer": "display", "role": "Shows status.", "part_id": "indicator", "voltage": "5V", "interfaces": ["GPIO input"], "pins": ["IN", "GND"], "typed_interfaces": [{"id": "indicator_2_gpio", "name": "GPIO input", "kind": "signal", "direction": "input", "confidence": 0.9}]},
                ],
                "connections": [
                    {"id": "indicator_1_signal", "from": "controller", "to": "indicator_1", "label": "Indicator state signal", "interface": "GPIO", "kind": "signal", "wire_kind": "data", "from_interface_id": "controller_gpio", "to_interface_id": "indicator_1_gpio", "from_pin": "GPIO", "to_pin": "IN", "wire": "signal lead", "description": "Controller drives the indicator."},
                    {"id": "indicator_2_signal", "from": "controller", "to": "indicator_2", "label": "Indicator state signal", "interface": "GPIO", "kind": "signal", "wire_kind": "data", "from_interface_id": "controller_gpio", "to_interface_id": "indicator_2_gpio", "from_pin": "GPIO", "to_pin": "IN", "wire": "signal lead", "description": "Controller drives the indicator."},
                ],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        components = normalized["architecture"]["components"]
        indicator = next(component for component in components if component["id"] == "indicator_1")
        self.assertEqual(2, len(components))
        self.assertEqual(2, indicator["quantity"])
        self.assertEqual({"indicator_1", "indicator_2"}, set(indicator["grouped_component_ids"]))
        self.assertEqual(1, len(normalized["architecture"]["connections"]))

    def test_repeated_indexed_connection_pattern_is_propagated_before_grouping(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "Status controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "Status controller module", "why": "Drives outputs", "notes": "GPIO outputs"},
                    {"id": "output_1", "name": "Output module 1", "category": "Display", "quantity": 1, "required": True, "exact_part": "Panel output module", "why": "Shows state", "notes": "GPIO input"},
                    {"id": "output_2", "name": "Output module 2", "category": "Display", "quantity": 1, "required": True, "exact_part": "Panel output module", "why": "Shows state", "notes": "GPIO input"},
                ],
                "components": [
                    {"id": "controller", "label": "Status controller", "type": "Controller", "layer": "compute", "role": "Drives repeated outputs.", "part_id": "controller", "voltage": "5V", "interfaces": ["GPIO output"], "pins": ["GPIO1", "GPIO2"], "typed_interfaces": [{"id": "controller_gpio", "name": "GPIO output", "kind": "signal", "direction": "output", "confidence": 0.9}]},
                    {"id": "output_1", "label": "Output module 1", "type": "Display", "layer": "display", "role": "Shows state.", "part_id": "output_1", "voltage": "5V", "interfaces": ["GPIO input"], "pins": ["IN"], "quantity_expanded": True, "typed_interfaces": [{"id": "output_1_gpio", "name": "GPIO input", "kind": "signal", "direction": "input", "confidence": 0.9}]},
                    {"id": "output_2", "label": "Output module 2", "type": "Display", "layer": "display", "role": "Shows state.", "part_id": "output_2", "voltage": "5V", "interfaces": ["GPIO input"], "pins": ["IN"], "quantity_expanded": True, "typed_interfaces": [{"id": "output_2_gpio", "name": "GPIO input", "kind": "signal", "direction": "input", "confidence": 0.9}]},
                ],
                "connections": [
                    {"id": "output_1_signal", "from": "controller", "to": "output_1", "label": "Output signal", "interface": "GPIO", "kind": "signal", "wire_kind": "data", "from_interface_id": "controller_gpio", "to_interface_id": "output_1_gpio", "from_pin": "GPIO1", "to_pin": "IN", "wire": "signal lead", "description": "Controller drives output 1."},
                ],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        targets = {connection["to"] for connection in normalized["architecture"]["connections"]}
        self.assertEqual({"output_1", "output_2"}, targets)
        cloned = next(connection for connection in normalized["architecture"]["connections"] if connection["to"] == "output_2")
        self.assertEqual("output_2_gpio", cloned["to_interface_id"])

    def test_arbitrary_non_hardcoded_prompt_normalizes_and_validates(self):
        prompt = "Design a classroom door occupancy indicator"
        architecture = {
            "title": "Classroom door occupancy indicator",
            "summary": "A magnetic door sensor feeds an ESP32, which drives a small status display from a regulated 5V USB supply.",
            "difficulty": "Beginner",
            "estimated_build_time": "1 hour",
            "assumptions": ["The indicator only reports door open/closed state, not personal identity."],
            "materials": [
                {"id": "usb_supply", "name": "5V USB wall supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "5V 2A USB wall supply", "why": "Powers the indicator", "notes": "Regulated 5V output"},
                {"id": "reed_sensor", "name": "Magnetic reed door sensor", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "Normally-open magnetic reed switch", "why": "Detects door state", "notes": "Dry contact input"},
                {"id": "esp32", "name": "ESP32 DevKit module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "ESP32 DevKit V1", "why": "Reads sensor and drives display", "notes": "5V USB input, 3.3V GPIO"},
                {"id": "display", "name": "5V I2C status display", "category": "Display", "quantity": 1, "required": True, "exact_part": "0.96 inch I2C OLED display module", "why": "Shows classroom door occupancy status", "notes": "I2C data, 3.3V compatible"},
            ],
            "components": [
                {"id": "usb_supply", "label": "5V USB supply", "type": "Power Source", "layer": "power", "role": "Provides regulated operating power.", "part_id": "usb_supply", "voltage": "5V", "interfaces": ["5V output"], "pins": ["5V", "GND"], "typed_interfaces": [{"id": "usb_5v_out", "name": "5V output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "5V"}, "confidence": 0.95}]},
                {"id": "reed_sensor", "label": "Door reed sensor", "type": "Sensor", "layer": "sensor", "role": "Reports whether the classroom door is open or closed.", "part_id": "reed_sensor", "voltage": "3.3V GPIO contact", "interfaces": ["GPIO contact"], "pins": ["NO", "COM"], "typed_interfaces": [{"id": "reed_signal", "name": "Door contact signal", "kind": "signal", "direction": "output", "provided_properties": {"logic_level": "3.3V"}, "confidence": 0.92}]},
                {"id": "esp32", "label": "ESP32 DevKit controller", "type": "Controller", "layer": "compute", "role": "Reads the door sensor and updates the indicator display.", "part_id": "esp32", "voltage": "5V USB input, 3.3V GPIO", "interfaces": ["5V input", "GPIO input", "I2C data"], "pins": ["5V", "GND", "GPIO", "SDA", "SCL"], "typed_interfaces": [{"id": "esp32_5v", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.95}, {"id": "esp32_gpio", "name": "GPIO input", "kind": "signal", "direction": "input", "required_properties": {"logic_level": "3.3V"}, "confidence": 0.92}, {"id": "esp32_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "protocol": "I2C", "confidence": 0.92}]},
                {"id": "display", "label": "Occupancy status display", "type": "Display", "layer": "display", "role": "Shows classroom door occupancy status.", "part_id": "display", "voltage": "5V supply, I2C data", "interfaces": ["5V input", "I2C data"], "pins": ["VCC", "GND", "SDA", "SCL"], "typed_interfaces": [{"id": "display_5v", "name": "5V input", "kind": "resource", "direction": "input", "required_properties": {"voltage": "5V"}, "confidence": 0.93}, {"id": "display_i2c", "name": "I2C data", "kind": "data", "direction": "bidirectional", "protocol": "I2C", "confidence": 0.92}]},
            ],
            "connections": [
                {"id": "supply_to_esp32", "from": "usb_supply", "to": "esp32", "label": "5V controller power", "interface": "5V", "kind": "resource", "wire_kind": "power", "from_interface_id": "usb_5v_out", "to_interface_id": "esp32_5v", "from_pin": "5V/GND", "to_pin": "5V/GND", "wire": "USB power pair", "description": "Supply powers the controller."},
                {"id": "supply_to_display", "from": "usb_supply", "to": "display", "label": "5V display power", "interface": "5V", "kind": "resource", "wire_kind": "power", "from_interface_id": "usb_5v_out", "to_interface_id": "display_5v", "from_pin": "5V/GND", "to_pin": "VCC/GND", "wire": "power pair", "description": "Supply powers the display."},
                {"id": "sensor_to_esp32", "from": "reed_sensor", "to": "esp32", "label": "Door state signal", "interface": "GPIO", "kind": "signal", "wire_kind": "data", "from_interface_id": "reed_signal", "to_interface_id": "esp32_gpio", "from_pin": "NO/COM", "to_pin": "GPIO/GND", "wire": "signal pair", "description": "Door sensor state enters the controller."},
                {"id": "esp32_to_display", "from": "esp32", "to": "display", "label": "I2C display data", "interface": "I2C", "kind": "data", "wire_kind": "data", "from_interface_id": "esp32_i2c", "to_interface_id": "display_i2c", "from_pin": "SDA/SCL", "to_pin": "SDA/SCL", "wire": "I2C pair", "description": "Controller updates the status display."},
            ],
            "workflow_steps": workflow_step(["usb_supply", "reed_sensor", "esp32", "display"], ["usb_supply", "reed_sensor", "esp32", "display"]),
            "safety_notes": ["Mount wires so the door cannot pinch them."],
            "next_steps": ["Verify the door sensor contact state before installation."],
            "validation_requirements": passed_requirements(),
        }
        normalized, issues = normalize_architecture(prompt, architecture)
        self.assertEqual([], issues)
        text = str(normalized["architecture"]).lower()
        for expected in ["classroom", "door", "occupancy", "indicator"]:
            self.assertIn(expected, text)

    def test_drone_uses_propulsion_chain_without_audio_rules(self):
        prompt = "build me a drone"
        normalized, issues = normalize_architecture(prompt, drone_architecture())
        self.assertEqual([], issues)
        text = str(normalized["architecture"]).lower()
        for expected in ["lipo", "pdb", "flight controller", "esc", "motor", "propeller"]:
            self.assertIn(expected, text)
        self.assertNotIn("audio amplifier", text)
        self.assertNotIn("pam8403", text)

    def test_regulated_output_current_is_not_main_distribution_rating(self):
        architecture = drone_architecture()
        for material in architecture["materials"]:
            if material["id"] == "fused_pdb":
                material["name"] = "Fused power distribution board with regulator header"
                material["exact_part"] = "Fused power distribution board with regulated output"
                material["notes"] = "Separate regulated 5V 3A BEC output for logic modules."
        for component in architecture["components"]:
            if component["id"] == "fused_pdb":
                component["label"] = "Fused power distribution board"
                component["voltage"] = "Battery distribution plus separate regulated 5V 3A logic output"
        normalized = normalize_architecture_response({"architecture": architecture})
        warning_text = "\n".join(validate_generic_compatibility(normalized["architecture"])).lower()
        self.assertNotIn("power distribution rating may be undersized", warning_text)

    def test_bom_alternatives_are_unresolved_not_selected(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller_choice", "name": "controller module", "category": "Controller", "quantity": "1", "required": True, "exact_part": "ESP32 DevKit or Raspberry Pi Pico", "why": "Coordinates the system", "notes": "choose one compatible controller"},
                ],
                "components": [
                    {"id": "controller_choice", "label": "controller module", "type": "Controller", "layer": "compute", "role": "Coordinates the system", "part_id": "controller_choice", "voltage": "verify", "interfaces": ["control"], "pins": []},
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        architecture = normalized["architecture"]
        material = architecture["materials"][0]
        self.assertEqual("uncertain", material["selected_status"])
        self.assertEqual([], architecture["selected_bom"])
        self.assertEqual(["controller_choice"], [item["id"] for item in architecture["unresolved_bom"]])
        gated = apply_design_gate(normalized, [])
        self.assertTrue(any(
            isinstance(issue, dict)
            and issue.get("rule_id") == "BOM.UNRESOLVED_CHOICE"
            for issue in gated["architecture"]["verification_items"]
        ))
        self.assertFalse(any(
            isinstance(issue, dict)
            and issue.get("rule_id") == "BOM.UNRESOLVED_CHOICE"
            for issue in gated["architecture"]["structural_blockers"]
        ))

    def test_support_materials_are_separated_from_selected_live_parts(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "controller", "name": "controller module", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller module", "why": "Coordinates the system", "notes": "3.3V logic"},
                    {"id": "wire_kit", "name": "22 AWG hookup wire kit", "category": "Wiring", "quantity": 1, "required": True, "exact_part": "22 AWG stranded hookup wire kit", "why": "Connects modules", "notes": "Support wiring"},
                ],
                "components": [
                    {"id": "controller", "label": "controller module", "type": "Controller", "layer": "compute", "role": "Coordinates the system", "part_id": "controller", "voltage": "3.3V", "interfaces": ["control"], "pins": []},
                ],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        architecture = normalized["architecture"]
        self.assertEqual(["controller"], [item["id"] for item in architecture["selected_bom"]])
        self.assertEqual(["wire_kit"], [item["id"] for item in architecture["support_bom"]])

    def test_friendly_status_and_meaningful_inline_edge_labels(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "5V 3A regulated supply", "category": "Power Source", "quantity": 1, "required": True, "exact_part": "Mean Well GST18A05-P1J 5V 3A supply", "why": "Powers the controller and display", "notes": "Regulated 5V, 3A output"},
                    {"id": "controller", "name": "ESP32 DevKit controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "ESP32 DevKit V1 development board", "why": "Coordinates", "notes": "3.3V logic"},
                    {"id": "endpoint", "name": "0.96 inch I2C OLED display", "category": "Display", "quantity": 1, "required": True, "exact_part": "SSD1306 128x64 I2C OLED display module", "why": "Shows output", "notes": "3.3V data"},
                ],
                "components": [
                    {
                        "id": "source", "label": "5V regulated supply", "type": "Power Source", "layer": "power",
                        "role": "Provides regulated operating power.", "part_id": "source", "voltage": "5V 3A",
                        "continuous_rating_a": 3.0, "peak_rating_a": 3.0,
                        "voltage_domains": [{"id": "source_supply", "kind": "power", "nominal_v": 5.0}],
                        "interfaces": ["5V output", "power return"], "pins": ["5V", "GND"],
                        "typed_interfaces": [
                            {"id": "source_5v", "name": "5V output", "kind": "resource", "direction": "output", "current_role": "positive_output", "voltage_domain": 5.0, "confidence": 0.98},
                            {"id": "source_gnd", "name": "power return", "kind": "resource", "direction": "bidirectional", "current_role": "return", "voltage_domain": 0.0, "confidence": 0.98},
                        ],
                    },
                    {
                        "id": "controller", "label": "ESP32 DevKit controller", "type": "Controller", "layer": "compute",
                        "role": "Coordinates; accepts 5V at VIN and uses 3.3V logic.", "part_id": "controller",
                        "voltage": "5V VIN, 3.3V logic", "current_requirements": {"continuous_a": 0.5, "peak_a": 0.8},
                        "voltage_domains": [
                            {"id": "controller_supply", "kind": "power", "nominal_v": 5.0},
                            {"id": "controller_logic", "kind": "logic", "nominal_v": 3.3},
                        ],
                        "interfaces": ["5V VIN", "power return", "data output"], "pins": ["VIN", "GND", "OUT"],
                        "typed_interfaces": [
                            {"id": "controller_vin", "name": "5V VIN", "kind": "resource", "direction": "input", "current_role": "positive_input", "voltage_domain": 5.0, "confidence": 0.98},
                            {"id": "controller_gnd", "name": "power return", "kind": "resource", "direction": "input", "current_role": "return", "voltage_domain": 0.0, "confidence": 0.98},
                            {"id": "controller_data", "name": "data output", "kind": "data", "direction": "output", "logic_level": 3.3, "confidence": 0.95},
                        ],
                    },
                    {
                        "id": "endpoint", "label": "SSD1306 OLED display", "type": "Display", "layer": "display",
                        "role": "Shows output; accepts 5V module power and 3.3V data.", "part_id": "endpoint",
                        "voltage": "5V supply, 3.3V logic", "current_requirements": {"continuous_a": 0.1, "peak_a": 0.2},
                        "voltage_domains": [
                            {"id": "endpoint_supply", "kind": "power", "nominal_v": 5.0},
                            {"id": "endpoint_logic", "kind": "logic", "nominal_v": 3.3},
                        ],
                        "interfaces": ["5V supply input", "power return", "data input"], "pins": ["VCC", "GND", "IN"],
                        "typed_interfaces": [
                            {"id": "endpoint_vcc", "name": "5V supply input", "kind": "resource", "direction": "input", "current_role": "positive_input", "voltage_domain": 5.0, "confidence": 0.98},
                            {"id": "endpoint_gnd", "name": "power return", "kind": "resource", "direction": "input", "current_role": "return", "voltage_domain": 0.0, "confidence": 0.98},
                            {"id": "endpoint_data", "name": "data input", "kind": "data", "direction": "input", "logic_level": 3.3, "confidence": 0.95},
                        ],
                    },
                ],
                "connections": [
                    {"id": "controller_power", "from": "source", "to": "controller", "label": "5V controller VIN", "interface": "Power", "kind": "resource", "wire_kind": "power", "classification": "positive_power", "from_interface_id": "source_5v", "to_interface_id": "controller_vin", "from_pin": "5V", "to_pin": "VIN", "wire": "red power lead"},
                    {"id": "controller_return", "from": "source", "to": "controller", "label": "Controller ground return", "interface": "Ground", "kind": "resource", "wire_kind": "power", "classification": "ground", "from_interface_id": "source_gnd", "to_interface_id": "controller_gnd", "from_pin": "GND", "to_pin": "GND", "wire": "black return lead"},
                    {"id": "display_power", "from": "source", "to": "endpoint", "label": "5V OLED supply", "interface": "Power", "kind": "resource", "wire_kind": "power", "classification": "positive_power", "from_interface_id": "source_5v", "to_interface_id": "endpoint_vcc", "from_pin": "5V", "to_pin": "VCC", "wire": "red power lead"},
                    {"id": "display_return", "from": "source", "to": "endpoint", "label": "OLED ground return", "interface": "Ground", "kind": "resource", "wire_kind": "power", "classification": "ground", "from_interface_id": "source_gnd", "to_interface_id": "endpoint_gnd", "from_pin": "GND", "to_pin": "GND", "wire": "black return lead"},
                    {"id": "data", "from": "controller", "to": "endpoint", "label": "Verbose endpoint protocol name", "interface": "internal endpoint data", "kind": "data", "wire_kind": "data", "from_interface_id": "controller_data", "to_interface_id": "endpoint_data", "from_pin": "OUT", "to_pin": "IN", "wire": "data lead", "description": "Controller updates endpoint"}
                ],
                "workflow_steps": [{
                    **workflow_step(["source", "controller", "endpoint"], ["source", "controller", "endpoint"])[0],
                    "status": "passed",
                    "recorded_result": "Measured 5.02V at both VIN/VCC endpoints; data path and display output passed.",
                }],
                "validation_requirements": passed_requirements(),
            }
        }
        normalized = normalize_architecture_response(raw)
        gated = apply_design_gate(normalized, [])
        architecture = gated["architecture"]
        self.assertEqual("Buildable draft", architecture["status_label"])
        self.assertEqual("Buildable draft", architecture["readiness_level"])
        self.assertIs(True, architecture["connections"][0]["show_inline_label"])
        self.assertTrue(architecture["connections"][0]["short_label"])
        self.assertNotIn(architecture["connections"][0]["short_label"], {"Resource", "Data", "Control", "Connection"})
        self.assertEqual([], architecture["validation_warnings"])

    def test_quantity_text_artifacts_normalize_material_quantity(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "sensor_pack", "name": "4x identical input sensors", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "Generic input sensor", "why": "Measure four points", "notes": "set of 4 sensors"},
                ],
                "components": [],
                "connections": [],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        material = normalized["architecture"]["materials"][0]
        self.assertEqual(4, material["quantity"])
        self.assertEqual("identical input sensors", material["name"])

    def test_workflow_is_derived_when_missing(self):
        raw = {
            "architecture": {
                "materials": [
                    {"id": "source", "name": "input source", "category": "Sensor", "quantity": 1, "required": True, "exact_part": "input source module", "why": "Provides input", "notes": "3.3V signal"},
                    {"id": "controller", "name": "controller", "category": "Controller", "quantity": 1, "required": True, "exact_part": "controller module", "why": "Coordinates behavior", "notes": "3.3V logic"},
                    {"id": "output", "name": "output device", "category": "Display", "quantity": 1, "required": True, "exact_part": "output display", "why": "Shows result", "notes": "3.3V data"},
                ],
                "components": [
                    {"id": "source", "label": "input source", "type": "Sensor", "layer": "sensor", "role": "Provides input", "part_id": "source", "voltage": "3.3V", "interfaces": ["signal output"], "pins": ["OUT"]},
                    {"id": "controller", "label": "controller", "type": "Controller", "layer": "compute", "role": "Coordinates behavior", "part_id": "controller", "voltage": "3.3V", "interfaces": ["signal input", "data output"], "pins": ["IN", "OUT"]},
                    {"id": "output", "label": "output device", "type": "Display", "layer": "display", "role": "Shows result", "part_id": "output", "voltage": "3.3V", "interfaces": ["data input"], "pins": ["IN"]},
                ],
                "connections": [
                    {"id": "source_to_controller", "from": "source", "to": "controller", "label": "input signal", "kind": "signal", "interface": "signal", "wire_kind": "data"},
                    {"id": "controller_to_output", "from": "controller", "to": "output", "label": "output data", "kind": "data", "interface": "data", "wire_kind": "data"},
                ],
                "workflow_steps": [],
                "validation_requirements": [],
            }
        }
        normalized = normalize_architecture_response(raw)
        steps = normalized["architecture"]["workflow_steps"]
        self.assertGreaterEqual(len(steps), 3)
        self.assertEqual("Establish central subsystem", steps[0]["title"])
        self.assertIn("controller", steps[0]["component_ids"])
        self.assertEqual("Validate before build/use", steps[-1]["title"])

    def test_small_speaker_context_is_not_high_current_by_default(self):
        text = "5V 2A class D amplifier with 4 ohm 3W speakers and a small enclosure"
        self.assertFalse(is_high_current_or_moving_context(text))
        self.assertTrue(is_high_current_or_moving_context("drone motor propeller high-current ESC"))

    def test_blade_fuse_is_not_treated_as_a_moving_blade(self):
        self.assertFalse(is_high_current_or_moving_context(
            "Low-current CAN logger with an inline 3A automotive blade fuse holder"
        ))
        self.assertTrue(is_high_current_or_moving_context("fan blade driven by a motor"))
        self.assertTrue(is_high_current_or_moving_context("rotor blade pitch mechanism"))


if __name__ == "__main__":
    unittest.main()

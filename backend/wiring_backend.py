import json
import os
import re
import secrets
from functools import lru_cache
from pathlib import Path

import fitz
from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename

from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, parse_json_from_llm
from schematic_validation import log_schematic_wiring, validate_schematic_state
from security import current_demo_subject

wiring_bp = Blueprint("wiring", __name__)

_BASE_DIR = Path(__file__).resolve().parent
UPLOAD_FOLDER = _BASE_DIR / "uploads" / "datasheets"
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)

TARGET_BOARD = {
    "name": "Arduino Nano",
    "logic_voltage": "5V",
    "interfaces": {
        "I2C": {"SDA": "A4", "SCL": "A5"},
        "SPI": {"MOSI": "D11", "MISO": "D12", "SCK": "D13", "CS": "D10"},
        "UART": {"TX": "D1", "RX": "D0"},
        "Analog": {"A0": "A0", "A1": "A1", "A2": "A2", "A3": "A3", "A6": "A6", "A7": "A7"},
        "GPIO": ["D2", "D3", "D4", "D5", "D6", "D7", "D8", "D9"],
    },
    "power_pins": ["5V", "3V3", "GND"],
}

SENSOR_DATASHEETS = {
    "mpu6050": _BASE_DIR / "datasheets" / "RM-MPU-6000A.pdf",
}

# TMP35/TMP36/TMP37 datasheet contains multiple packages.
# SOIC_N = 8-pin IC drawing with all NC pins.
# Change to "SOT-23" if you want the 5-pin SOT-23 drawing instead.
# Change to "TO-92" if you want the 3-lead package.
TMP35_PACKAGE_TO_DRAW = "SOIC_N"

PINOUT_KEYWORDS = [
    "pinout", "pin configuration", "pin description", "pin descriptions",
    "pin assignment", "pin assignments", "terminal functions",
    "terminal configuration", "package", "qfn", "lga", "header",
    "pin number", "pin name", "external pins", "physical pins",
]

SIGNAL_KEYWORDS = [
    "sda", "scl", "mosi", "miso", "sck", "sclk", "cs", "ncs", "csb",
    "tx", "rx", "ad0", "int", "irq", "fsync", "clk", "clkin",
    "vcc", "vdd", "vin", "vlogic", "3v3", "5v", "gnd", "ground",
    "supply voltage", "+vs", "vs", "vout", "shutdown", "shdn",
    "nc", "no connect", "soic", "soic_n", "sot-23", "to-92", "r-8", "rj-5", "t-3",
]

APPLICATION_KEYWORDS = [
    "connection diagram", "typical application", "application circuit", "schematic",
]

KEYWORDS = PINOUT_KEYWORDS + SIGNAL_KEYWORDS + APPLICATION_KEYWORDS


def _log_sensitive_wiring_content(label, content):
    if str(os.getenv("MAVERICK_LOG_SENSITIVE_CONTENT", "")).strip().lower() not in {"1", "true", "yes", "on"}:
        return
    print(f"{label}:")
    print(json.dumps(content, indent=2))


def _upload_namespace():
    subject = current_demo_subject() or "local"
    return re.sub(r"[^a-zA-Z0-9_-]", "_", subject)[:32] or "local"


def clean_text(text):
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def save_uploaded_pdf():
    if "pdf" not in request.files:
        raise ValueError("No PDF uploaded")

    file = request.files["pdf"]

    if file.filename == "":
        raise ValueError("Empty filename")

    original_filename = secure_filename(file.filename) or "datasheet.pdf"
    if not original_filename.lower().endswith(".pdf"):
        raise ValueError("Only PDF uploads are supported")
    stored_filename = f"{_upload_namespace()}_{secrets.token_hex(8)}_{original_filename}"
    pdf_path = UPLOAD_FOLDER / stored_filename
    file.save(pdf_path)
    with pdf_path.open("rb") as handle:
        if handle.read(4) != b"%PDF":
            pdf_path.unlink(missing_ok=True)
            raise ValueError("Uploaded file is not a valid PDF")

    return str(pdf_path), original_filename


@lru_cache(maxsize=32)
def extract_relevant_pdf_text(pdf_path, max_pages_to_scan=40, max_chars=14000):
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"Datasheet not found: {pdf_path}")

    doc = fitz.open(pdf_path)
    scored_pages = []

    for page_index in range(min(len(doc), max_pages_to_scan)):
        text = doc[page_index].get_text()
        lower = text.lower()

        score = 0
        score += sum(lower.count(keyword) * 6 for keyword in PINOUT_KEYWORDS)
        score += sum(lower.count(keyword) * 3 for keyword in SIGNAL_KEYWORDS)
        score += sum(lower.count(keyword) * 2 for keyword in APPLICATION_KEYWORDS)

        bad_keywords = [
            "register", "bit", "reserved", "memory map",
            "self-test", "fifo", "configuration register",
        ]
        score -= sum(lower.count(keyword) * 3 for keyword in bad_keywords)

        if page_index < 2:
            score += 4

        if score > 0:
            scored_pages.append((score, page_index, text))

    if not scored_pages:
        raise RuntimeError("No useful datasheet text found")

    scored_pages.sort(reverse=True, key=lambda item: item[0])
    selected_pages = sorted(scored_pages[:7], key=lambda item: item[1])

    output = ""

    for score, page_index, text in selected_pages:
        output += f"\n--- PAGE {page_index + 1} SCORE {score} ---\n"
        output += clean_text(text)[:2400]

    return output[:max_chars]


def normalize_component_result(result, fallback_name="Uploaded Sensor"):
    component = result.get("component", result)

    pins = component.get("pins", [])
    normalized_pins = []

    for index, pin in enumerate(pins):
        if isinstance(pin, dict):
            number = str(pin.get("number") or pin.get("pin") or index + 1).strip()
            label = str(pin.get("label") or pin.get("name") or pin.get("pin_name") or "").strip()
            function = str(pin.get("function") or pin.get("description") or "").strip()
            electrical_type = str(pin.get("electrical_type") or "unknown").strip()
        elif isinstance(pin, list) and len(pin) >= 2:
            number = str(pin[0]).strip()
            label = str(pin[1]).strip()
            function = ""
            electrical_type = "unknown"
        else:
            continue

        if not label:
            continue

        normalized_pins.append({
            "number": number,
            "label": label,
            "function": function,
            "electrical_type": electrical_type,
        })

    return {
        "component": {
            "ref": component.get("ref", "U2"),
            "name": component.get("name") or result.get("detected_ic") or fallback_name,
            "type": component.get("type", "Sensor"),
            "protocols": component.get("protocols", []),
            "pins": normalized_pins,
        }
    }

def repair_pin_numbering_from_text(component, datasheet_text):
    pins = component.get("pins", [])
    text = datasheet_text.upper()
    name_blob = f"{component.get('name', '')} {text[:2500]}".upper()

    # TMP35/TMP36/TMP37 deterministic package repair.
    # The LLM often collapses this datasheet into a fake generic 4-pin block.
    # This forces the actual datasheet package pinout, including NC pins.
    if any(part in name_blob for part in ["TMP35", "TMP36", "TMP37"]):
        requested_package = str(
            component.get("package")
            or component.get("package_type")
            or TMP35_PACKAGE_TO_DRAW
        ).upper().replace(" ", "").replace("-", "_")

        if "TO" in requested_package or "T_3" in requested_package or "T3" in requested_package:
            package = "TO-92"
            package_view = "bottom"
            known = [
                ("1", "+VS", "Supply voltage", "power", "bottom", 1),
                ("2", "VOUT", "Analog voltage output", "output", "bottom", 2),
                ("3", "GND", "Ground", "ground", "bottom", 3),
            ]
            pin_layout = {
                "bottom": ["1", "2", "3"],
            }

        elif "SOT" in requested_package or "RJ" in requested_package:
            package = "SOT-23"
            package_view = "top"
            known = [
                ("1", "VOUT", "Analog voltage output", "output", "left", 1),
                ("2", "+VS", "Supply voltage", "power", "left", 2),
                ("3", "NC", "No connect", "nc", "left", 3),
                ("5", "GND", "Ground", "ground", "right", 1),
                ("4", "SHUTDOWN", "Shutdown input; tie to +VS if unused", "input", "right", 2),
            ]
            pin_layout = {
                "left": ["1", "2", "3"],
                "right": ["5", "4"],
            }

        else:
            # Default to the 8-pin SOIC_N IC package.
            # This includes every NC pin from the datasheet.
            package = "SOIC_N"
            package_view = "top"
            known = [
                ("1", "VOUT", "Analog voltage output", "output", "left", 1),
                ("2", "NC", "No connect", "nc", "left", 2),
                ("3", "NC", "No connect", "nc", "left", 3),
                ("4", "GND", "Ground", "ground", "left", 4),
                ("8", "+VS", "Supply voltage", "power", "right", 1),
                ("7", "NC", "No connect", "nc", "right", 2),
                ("6", "NC", "No connect", "nc", "right", 3),
                ("5", "SHUTDOWN", "Shutdown input; tie to +VS if unused", "input", "right", 4),
            ]
            pin_layout = {
                "left": ["1", "2", "3", "4"],
                "right": ["8", "7", "6", "5"],
            }

        component["ref"] = component.get("ref", "U2")
        component["name"] = "TMP35/TMP36/TMP37"
        component["type"] = "datasheet_ic"
        component["protocols"] = ["Analog", "GPIO"]
        component["package"] = package
        component["package_view"] = package_view
        component["pin_layout"] = pin_layout
        component["pins"] = [
            {
                "number": number,
                "label": label,
                "function": function,
                "electrical_type": electrical_type,
                "display_side": side,
                "display_order": display_order,
            }
            for number, label, function, electrical_type, side, display_order in known
        ]

        return component

    # Common MPU-6000/6050 QFN sanity repair based on explicit datasheet diagram labels.
    # This is not hardcoding wiring. It only fixes numbering when the uploaded datasheet text contains the package.
    if "MPU-6000" in text or "MPU-6050" in text or "MPU-60X0" in text:
        known = [
            ("1", "CLKIN"),
            ("2", "NC"),
            ("3", "NC"),
            ("4", "NC"),
            ("5", "NC"),
            ("6", "AUX_DA"),
            ("7", "AUX_CL"),
            ("8", "VLOGIC"),
            ("9", "AD0"),
            ("10", "REGOUT"),
            ("11", "FSYNC"),
            ("12", "INT"),
            ("13", "VDD"),
            ("14", "NC"),
            ("15", "NC"),
            ("16", "NC"),
            ("17", "NC"),
            ("18", "GND"),
            ("19", "RESV"),
            ("20", "CPOUT"),
            ("21", "RESV"),
            ("22", "RESV"),
            ("23", "SCL"),
            ("24", "SDA"),
        ]

        component["pins"] = [
            {
                "number": number,
                "label": label,
                "function": "",
                "electrical_type": (
                    "ground" if label == "GND" else
                    "power" if label in ["VDD", "VLOGIC", "3V", "3V3", "VCC"] else
                    "nc" if label in ["NC", "RESV"] else
                    "unknown"
                ),
            }
            for number, label in known
        ]

    # MCP3008 / MCP3004 sanity repair.
    # The LLM often mixes MCP3004 14-pin and MCP3008 16-pin packages.
    # If CH4-CH7 appear, this is the MCP3008 16-pin package.
    if "MCP3004" in text or "MCP3008" in text:
        extracted_labels = {
            str(p.get("label", "")).upper().replace("/", "").replace(" ", "")
            for p in pins
        }

        is_mcp3008 = (
            "MCP3008" in text
            or any(label in extracted_labels for label in ["CH4", "CH5", "CH6", "CH7"])
        )

        if is_mcp3008:
            known = [
                ("1", "CH0", "Analog input channel 0", "input"),
                ("2", "CH1", "Analog input channel 1", "input"),
                ("3", "CH2", "Analog input channel 2", "input"),
                ("4", "CH3", "Analog input channel 3", "input"),
                ("5", "CH4", "Analog input channel 4", "input"),
                ("6", "CH5", "Analog input channel 5", "input"),
                ("7", "CH6", "Analog input channel 6", "input"),
                ("8", "CH7", "Analog input channel 7", "input"),
                ("9", "DGND", "Digital ground", "ground"),
                ("10", "CS/SHDN", "Chip select / shutdown", "input"),
                ("11", "DIN", "SPI data input", "input"),
                ("12", "DOUT", "SPI data output", "output"),
                ("13", "SCLK", "SPI serial clock", "input"),
                ("14", "AGND", "Analog ground", "ground"),
                ("15", "VREF", "ADC reference voltage", "power"),
                ("16", "VDD", "Power supply", "power"),
            ]
        else:
            known = [
                ("1", "CH0", "Analog input channel 0", "input"),
                ("2", "CH1", "Analog input channel 1", "input"),
                ("3", "CH2", "Analog input channel 2", "input"),
                ("4", "CH3", "Analog input channel 3", "input"),
                ("5", "NC", "No connect", "nc"),
                ("6", "NC", "No connect", "nc"),
                ("7", "DGND", "Digital ground", "ground"),
                ("8", "CS/SHDN", "Chip select / shutdown", "input"),
                ("9", "DIN", "SPI data input", "input"),
                ("10", "DOUT", "SPI data output", "output"),
                ("11", "SCLK", "SPI serial clock", "input"),
                ("12", "AGND", "Analog ground", "ground"),
                ("13", "VREF", "ADC reference voltage", "power"),
                ("14", "VDD", "Power supply", "power"),
            ]

        component["pins"] = [
            {
                "number": number,
                "label": label,
                "function": function,
                "electrical_type": electrical_type,
            }
            for number, label, function, electrical_type in known
        ]

    return component

def clean_pin_text(value):
    return (
        str(value or "")
        .upper()
        .replace("²", "2")
        .replace("I²C", "I2C")
        .replace("-", "")
        .replace("_", "")
        .replace("/", " ")
        .replace(".", "")
    )


def pin_text(pin):
    return clean_pin_text(
        f"{pin.get('label', '')} {pin.get('function', '')} {pin.get('electrical_type', '')}"
    )


def find_pin(pins, keywords):
    for pin in pins:
        text = pin_text(pin)
        if any(keyword in text for keyword in keywords):
            return pin
    return None


def add_connection(connections, pin, target_pin, purpose, required=True):
    if not pin:
        return

    connections.append({
        "sensor_pin_id": f"sensor-1-pin-{pin['number']}",
        "sensor_pin": pin["label"],
        "sensor_pin_number": pin["number"],
        "target_pin": target_pin,
        "required": required,
        "purpose": purpose,
        "reason_from_datasheet": f"Matched from extracted pinout: pin {pin['number']} {pin['label']}",
    })


NANO_PIN_IDS = {
    "D0": "nano-left-2",
    "D1": "nano-left-1",
    "D2": "nano-left-5",
    "D3": "nano-left-6",
    "D4": "nano-left-7",
    "D5": "nano-left-8",
    "D6": "nano-left-9",
    "D7": "nano-left-10",
    "D8": "nano-left-11",
    "D9": "nano-left-12",
    "D10": "nano-left-13",
    "D11": "nano-left-14",
    "D12": "nano-left-15",
    "D13": "nano-right-16",
    "A0": "nano-right-19",
    "A1": "nano-right-20",
    "A2": "nano-right-21",
    "A3": "nano-right-22",
    "A4": "nano-right-23",
    "A5": "nano-right-24",
    "A6": "nano-right-25",
    "A7": "nano-right-26",
    "3V3": "nano-right-17",
    "5V": "nano-right-27",
    "GND": "nano-right-29",
}


def norm_pin(value):
    return (
        str(value or "")
        .upper()
        .replace("²", "2")
        .replace("I²C", "I2C")
        .replace("/", "")
        .replace("-", "")
        .replace("_", "")
        .replace(" ", "")
        .replace(".", "")
        .replace("+", "")
    )


def pin_blob(pin):
    return norm_pin(
        f"{pin.get('label', '')} {pin.get('function', '')} {pin.get('electrical_type', '')}"
    )


def is_real_pin(pin):
    label = norm_pin(pin.get("label", ""))
    kind = norm_pin(pin.get("electrical_type", ""))

    if label in {"NC", "DNC", "RESV", "RESERVED", "NOCONNECT", "NULL", "NUL"}:
        return False

    if kind in {"NC", "DNC"}:
        return False

    return True


def find_all_exact_pins(pins, labels):
    wanted = {norm_pin(label) for label in labels}
    matches = []

    for pin in pins:
        if not is_real_pin(pin):
            continue

        if norm_pin(pin.get("label", "")) in wanted:
            matches.append(pin)

    return matches

def find_pin_exact(pins, labels):
    wanted = {norm_pin(label) for label in labels}

    for pin in pins:
        if not is_real_pin(pin):
            continue

        if norm_pin(pin.get("label", "")) in wanted:
            return pin

    return None


def find_pin_contains(pins, keywords, exclude=()):
    wanted = [norm_pin(keyword) for keyword in keywords]
    blocked = [norm_pin(keyword) for keyword in exclude]

    for pin in pins:
        if not is_real_pin(pin):
            continue

        text = pin_blob(pin)

        if any(block in text for block in blocked):
            continue

        if any(keyword in text for keyword in wanted):
            return pin

    return None


def add_route(connections, pin, target_pin, purpose, required=True):
    if not pin:
        return False

    target_pin_id = NANO_PIN_IDS.get(target_pin)

    if not target_pin_id:
        return False

    sensor_pin_id = f"sensor-1-pin-{pin['number']}"

    # Prevent duplicate VDD/GND/etc. traces
    if any(
        c.get("sensor_pin_id") == sensor_pin_id and c.get("target_pin") == target_pin
        for c in connections
    ):
        return False

    connections.append({
        "sensor_pin_id": sensor_pin_id,
        "sensor_pin": pin["label"],
        "sensor_pin_number": pin["number"],
        "target_pin": target_pin,
        "target_pin_id": target_pin_id,
        "required": required,
        "purpose": purpose,
        "reason_from_datasheet": (
            f"Matched {purpose} from extracted pinout: "
            f"pin {pin['number']} {pin['label']}"
        ),
    })

    return True


def choose_power_pin(pins):
    # Prefer actual device power over logic-reference pins.
    # Use 5V only when the pin clearly says VIN/5V/VBUS.
    for pin in pins:
        text = pin_blob(pin)
        if ("VCC" in text or "VDD" in text or "VIN" in text) and ("5V" in text or "5VSUPPLY" in text):
            return pin, "5V"
        
    power_priority = [
        (["VIN", "VBUS", "5V"], "5V"),
        (["VDD", "VCC", "3V3", "3V", "VS", "+VS"], "3V3"),
        (["VLOGIC", "IOVDD", "DVDD", "AVDD"], "3V3"),
    ]

    for labels, target in power_priority:
        pin = find_pin_exact(pins, labels)
        if pin:
            return pin, target

    power_pin = find_pin_contains(
        pins,
        ["SUPPLY", "POWER"],
        exclude=["GROUND", "GND"]
    )

    if power_pin:
        return power_pin, "3V3"

    return None, None


def deterministic_route_component(component):
    pins = component.get("pins", [])
    connections = []
    optional_connections = []
    warnings = []
    assumptions = []

    # Always try power and ground first.
    ground_pins = find_all_exact_pins(pins, ["GND", "GROUND", "VSS", "DGND", "AGND"])
    for gnd_pin in ground_pins:
        add_route(connections, gnd_pin, "GND", "Ground")

    main_power_pins = find_all_exact_pins(pins, ["VDD", "VCC", "3V3", "3V", "5V"])

    power = None
    power_target = None

    for power_pin in main_power_pins:
        power_text = pin_blob(power_pin)

        # HC-SR04 and similar modules often label the pin VCC but the function says 5V Supply.
        target = "5V" if ("5V" in power_text or "5VSUPPLY" in power_text) else "3V3"

        if add_route(connections, power_pin, target, "Power"):
            if power is None:
                power = power_pin
                power_target = target

    vref_pins = find_all_exact_pins(pins, ["VREF", "REF"])
    for vref_pin in vref_pins:
        add_route(connections, vref_pin, "3V3", "ADC reference")

    io_power_pins = find_all_exact_pins(pins, ["VDDIO", "IOVDD", "VIO", "DVDD", "AVDD"])
    for io_power in io_power_pins:
        if add_route(connections, io_power, "3V3", "I/O power"):
            if power is None:
                power = io_power
                power_target = "3V3"

    # Fallback for weird datasheets that do not use normal VDD/VCC labels.
    if not power:
        power, power_target = choose_power_pin(pins)
        add_route(connections, power, power_target, "Power")

    gnd = ground_pins[0] if ground_pins else None

    detected_protocol = "Unknown"

    protocols = {norm_pin(p) for p in component.get("protocols", [])}
    i2c_declared = "I2C" in protocols

    sda = find_pin_exact(pins, ["SDA", "SDASDI", "SDAIN", "SDIO"])
    scl = find_pin_exact(pins, ["SCL", "SCLSCLK", "SCKSCL"])

    # Some sensors, like BME280, label shared I2C/SPI pins as SDI/SCK.
    using_shared_i2c_pins = False

    if i2c_declared and not (sda and scl):
        shared_sda = find_pin_exact(pins, ["SDI"])
        shared_scl = find_pin_exact(pins, ["SCK", "SCLK"])

        if shared_sda and shared_scl:
            sda = shared_sda
            scl = shared_scl
            using_shared_i2c_pins = True

    if sda and scl:
        detected_protocol = "I2C"

        add_route(
            connections,
            sda,
            "A4",
            "I2C SDA shared pin" if using_shared_i2c_pins else "I2C SDA"
        )

        add_route(
            connections,
            scl,
            "A5",
            "I2C SCL shared pin" if using_shared_i2c_pins else "I2C SCL"
        )

        # Do NOT draw CSB/SDO as main traces.
        # For parts like BME280, these are I2C mode/address straps, not the I2C data bus.
        if using_shared_i2c_pins:
            csb = find_pin_exact(pins, ["CSB", "CS", "NCS"])
            sdo = find_pin_exact(pins, ["SDO"])

            if csb:
                optional_connections.append({
                    "sensor_pin_id": f"sensor-1-pin-{csb['number']}",
                    "sensor_pin": csb["label"],
                    "sensor_pin_number": csb["number"],
                    "target_pin": "3V3",
                    "target_pin_id": NANO_PIN_IDS["3V3"],
                    "purpose": "I2C mode select / tie high",
                })

            if sdo:
                optional_connections.append({
                    "sensor_pin_id": f"sensor-1-pin-{sdo['number']}",
                    "sensor_pin": sdo["label"],
                    "sensor_pin_number": sdo["number"],
                    "target_pin": "GND",
                    "target_pin_id": NANO_PIN_IDS["GND"],
                    "purpose": "I2C address select / tie low or high",
                })

            assumptions.append(
                "Shared I2C/SPI pins detected: SDI is used as SDA and SCK is used as SCL. CSB/SDO are mode/address straps and are not drawn as main bus wires."
            )

    else:
        # 2. SPI
        mosi = (
            find_pin_exact(pins, ["MOSI", "SDI", "DIN", "COPI"])
            or find_pin_contains(pins, ["MASTEROUT", "SERIALDATAIN", "SPIDATAIN"])
        )

        miso = (
            find_pin_exact(pins, ["MISO", "SDO", "DOUT", "CIPO"])
            or find_pin_contains(pins, ["MASTERIN", "SERIALDATAOUT", "SPIDATAOUT"])
        )

        sck = (
            find_pin_exact(pins, ["SCK", "SCLK", "CLK"])
            or find_pin_contains(pins, ["SPICLOCK", "SERIALCLOCK"])
        )

        cs = (
            find_pin_exact(pins, ["CS", "NCS", "CSB", "SS", "SSEL", "CSSHDN"])
            or find_pin_contains(pins, ["CHIPSELECT", "SLAVESELECT", "SHUTDOWN"])
        )

        if mosi and miso and sck:
            detected_protocol = "SPI"
            add_route(connections, mosi, "D11", "SPI MOSI")
            add_route(connections, miso, "D12", "SPI MISO")
            add_route(connections, sck, "D13", "SPI SCK")
            add_route(connections, cs, "D10", "SPI chip select")

        else:
            # 3. UART
            tx = find_pin_exact(pins, ["TX", "TXD", "UARTTX"])
            rx = find_pin_exact(pins, ["RX", "RXD", "UARTRX"])

            if tx and rx:
                detected_protocol = "UART"

                # Sensor TX goes to Arduino RX.
                add_route(connections, tx, "D0", "UART sensor TX to Nano RX")

                # Sensor RX goes to Arduino TX.
                add_route(connections, rx, "D1", "UART sensor RX to Nano TX")

            else:
                # 4. Analog output
                analog = (
                    find_pin_exact(pins, ["AOUT", "AO", "VOUT", "ANALOGOUT"])
                    or find_pin_contains(pins, ["ANALOGOUTPUT", "VOLTAGEOUTPUT"])
                )

                if analog:
                    detected_protocol = "Analog"
                    add_route(connections, analog, "A0", "Analog output")

                else:
                    # 5. Pulse/timing sensors like HC-SR04.
                    # TRIG is an Arduino output. ECHO is read by Arduino as input.
                    trig = find_pin_exact(pins, ["TRIG", "TRIGGER"])
                    echo = find_pin_exact(pins, ["ECHO"])

                    if trig and echo:
                        detected_protocol = "GPIO"
                        add_route(connections, trig, "D2", "Trigger pulse output from Nano")
                        add_route(connections, echo, "D3", "Echo pulse input to Nano")

                    else:
                        # 6. Generic digital output / interrupt output
                        digital = (
                            find_pin_exact(pins, ["OUT", "DOUT", "DO", "SIG", "SIGNAL", "INT", "IRQ", "DRDY"])
                            or find_pin_contains(pins, ["DIGITALOUTPUT", "INTERRUPT", "DATAREADY"])
                        )

                        if digital:
                            detected_protocol = "GPIO"
                            add_route(connections, digital, "D2", "Digital signal")

    # TMP35/TMP36/TMP37 and similar parts:
    # If SHUTDOWN is unused, tie it to +VS so the sensor stays enabled.
    # TMP35/TMP36/TMP37 and similar parts:
    # If SHUTDOWN is unused, tie it locally to the sensor +VS pin.
    # Do NOT route it all the way back to the Arduino 3V3 pin.
    shutdown_pin = find_pin_exact(pins, ["SHUTDOWN"])

    if shutdown_pin and power:
        optional_connections.append({
            "sensor_pin_id": f"sensor-1-pin-{shutdown_pin['number']}",
            "sensor_pin": shutdown_pin["label"],
            "sensor_pin_number": shutdown_pin["number"],

            # This is the important part: target the SENSOR power pin, not nano-right-17.
            "target_pin": power["label"],
            "target_pin_id": f"sensor-1-pin-{power['number']}",
            "target_sensor_pin_id": f"sensor-1-pin-{power['number']}",

            "required": True,
            "purpose": "Keep sensor enabled / tie SHUTDOWN to +VS",
            "reason_from_datasheet": (
                f"Datasheet recommends connecting SHUTDOWN to +VS if shutdown is unused; "
                f"strap pin {shutdown_pin['number']} SHUTDOWN to pin {power['number']} {power['label']}."
            ),
        })

    if not gnd:
        warnings.append("No ground pin was confidently detected.")

    if not power:
        warnings.append("No power pin was confidently detected.")

    if detected_protocol == "Unknown":
        warnings.append("No supported communication interface was confidently detected.")

    if power and power_target == "3V3":
        assumptions.append(
            "Defaulted sensor power to 3V3 unless the pin clearly indicated VIN/5V/VBUS."
        )

    assumptions.append(
        "Router priority is I2C, then SPI, then UART, then Analog, then GPIO."
    )

    return {
        "detected_ic": component.get("name", "Uploaded Sensor"),
        "detected_protocol": detected_protocol,
        "confidence": "high" if len(connections) >= 3 and detected_protocol != "Unknown" else "medium" if connections else "low",

        # Main drawn wires
        "pin_to_pin_connections": connections,

        # Strap/tie wires like BME280 CSB->3V3 and SDO->GND
        "strap_connections": optional_connections,

        # Keep this for compatibility
        "optional_connections": optional_connections,

        "power_notes": [],
        "warnings": warnings,
        "assumptions": assumptions,
    }

def normalize_pin_text(value):
    return (
        str(value or "")
        .upper()
        .replace("²", "2")
        .replace("I²C", "I2C")
        .replace("-", "")
        .replace("_", "")
        .replace("/", " ")
        .replace(".", "")
    )


def classify_sensor_pin(pin):
    text = normalize_pin_text(
        f"{pin.get('label', '')} {pin.get('function', '')} {pin.get('electrical_type', '')}"
    )

    aliases = []

    if "GROUND" in text or "GND" in text:
        aliases.append("GND")

    if "SDA" in text:
        aliases.append("I2C_SDA")

    if "SCL" in text:
        aliases.append("I2C_SCL")

    if "MOSI" in text or "SDI" in text or "DIN" in text:
        aliases.append("SPI_MOSI")

    if "MISO" in text or "SDO" in text or "DOUT" in text:
        aliases.append("SPI_MISO")

    if "SCLK" in text or "SCK" in text:
        aliases.append("SPI_SCK")

    if "CS" in text or "CSB" in text or "SS" in text:
        aliases.append("SPI_CS")

    if "TX" in text:
        aliases.append("UART_TX")

    if "RX" in text:
        aliases.append("UART_RX")

    if "INT" in text or "IRQ" in text:
        aliases.append("INT")

    if "3V" in text or "3.3V" in text or "VDD" in text or "VCC" in text or "VIN" in text or "VLOGIC" in text:
        aliases.append("POWER")

    return aliases


def route_component_to_nano(component):
    pins = component.get("pins", [])

    classified = []
    for pin in pins:
        aliases = classify_sensor_pin(pin)
        classified.append({**pin, "aliases": aliases})

    def find(alias):
        return next((pin for pin in classified if alias in pin["aliases"]), None)

    connections = []

    def add(pin, target_pin, purpose, required=True):
        if not pin:
            return
        connections.append({
            "sensor_pin_id": f"sensor-1-pin-{pin['number']}",
            "sensor_pin": pin["label"],
            "sensor_pin_number": pin["number"],
            "target_pin": target_pin,
            "required": required,
            "purpose": purpose,
            "reason_from_datasheet": f"Matched sensor pin alias from extracted pinout: {pin['label']}",
        })

    # Always route power/ground first
    add(find("GND"), "GND", "Ground")
    add(find("POWER"), "3V3", "Power")

    # Prefer I2C when available
    if find("I2C_SDA") and find("I2C_SCL"):
        add(find("I2C_SDA"), "A4", "I2C SDA")
        add(find("I2C_SCL"), "A5", "I2C SCL")
    elif find("SPI_MOSI") and find("SPI_MISO") and find("SPI_SCK"):
        add(find("SPI_MOSI"), "D11", "SPI MOSI")
        add(find("SPI_MISO"), "D12", "SPI MISO")
        add(find("SPI_SCK"), "D13", "SPI SCK")
        add(find("SPI_CS"), "D10", "SPI CS")
    elif find("UART_TX") and find("UART_RX"):
        add(find("UART_TX"), "D0", "UART TX to Nano RX")
        add(find("UART_RX"), "D1", "UART RX to Nano TX")

    # Optional interrupt
    add(find("INT"), "D2", "Interrupt", required=False)

    return {
        "detected_ic": component.get("name", "Uploaded Sensor"),
        "detected_protocol": "Auto-routed from extracted pin aliases",
        "confidence": "high" if connections else "low",
        "pin_to_pin_connections": connections,
        "optional_connections": [],
        "warnings": [],
        "assumptions": [
            "Backend prefers I2C, then SPI, then UART when multiple interfaces are present."
        ],
    }

@lru_cache(maxsize=32)
def ask_llm_for_component_cached(datasheet_text):
    prompt = f"""
You are a hardware datasheet pinout parser.

Your job is to extract the COMPLETE external physical pinout for the detected sensor/module/IC.

Datasheet text:
{datasheet_text}

Return ONLY valid JSON.
Do not include markdown.

Return exactly this shape:

{{
  "component": {{
    "ref": "U2",
    "name": "detected part name",
    "type": "Sensor",
    "protocols": ["I2C", "SPI", "UART", "Analog", "GPIO"],
    "pins": [
      {{
        "number": "1",
        "label": "PIN_NAME",
        "function": "short physical pin function",
        "electrical_type": "power | ground | input | output | bidirectional | nc | unknown"
      }}
    ]
  }}
}}

Critical rules:
- Extract the FULL physical package/header pin list, not only required wiring pins.
- Include every real external pin from the pin description, pin configuration, terminal function, or pin assignment table.
- Include pins like AD0, INT, SCL, SDA, FSYNC, CLKIN, CS, SDO, SDI, SCLK if they are physical pins.
- Include VCC, VDD, VLOGIC, VIN, 3V3, 5V, and GND pins if present.
- Do not invent pins.
- Do not include registers, bit fields, memory map fields, internal settings, or configuration bits.
- Do not use wiring rules to reduce the pin list.
- If the datasheet has multiple packages, choose the package/header with the clearest pin table.
- If pin numbers are unclear, number pins in the order they appear in the pinout table.
- The pins array should usually have more than 2 pins unless the device is truly a 2-pin part.
- For package diagrams, preserve the exact datasheet pin number next to each pin label.
- Pin labels may appear outside the package while pin numbers appear inside boxes. Match each label to the adjacent numbered box.
- Do NOT assign numbers by the order labels appear in extracted text.
- Do NOT shift labels upward or downward.
- If the diagram says pin 1 is CLKIN, return number "1" label "CLKIN".
- If a pin is NC, only label that exact numbered pin as NC.
- For QFN/LGA packages, follow the numbering around the package perimeter starting at pin 1.
- Never renumber pins after extraction.
"""
    response_text = call_llm_json(prompt, temperature=0.0, max_tokens=1800, purpose="wiring_pinout")
    return parse_json_from_llm(response_text)


@lru_cache(maxsize=32)
def ask_llm_for_wiring_cached(datasheet_text, board_json):
    prompt = f"""
You are a hardware datasheet wiring parser.

Goal:
Read the datasheet text and determine how to wire the detected sensor/module/IC to an Arduino Nano.

Target board:
{board_json}

Arduino Nano wiring rules:
- I2C: sensor SDA -> A4, sensor SCL -> A5
- SPI: sensor MOSI/SDI/DIN -> D11, sensor MISO/SDO/DOUT -> D12, sensor SCK/SCLK/CLK -> D13, sensor CS/SS/CSB -> D10
- UART: sensor TX -> D0/RX, sensor RX -> D1/TX
- Analog output: sensor analog output/AO/OUT -> A0 unless the datasheet clearly says otherwise
- Digital output/interrupt: use D2 unless another GPIO is clearly better
- Power: connect GND to GND
- Power: use 3V3 if the datasheet says 3.3V or max voltage below 5V
- Power: use 5V only if the datasheet says 5V is supported
- Never connect 5V logic directly to a 3.3V-only signal without warning

Datasheet text:
{datasheet_text}

Return ONLY valid JSON.
Do not include markdown.

Return exactly this shape:

{{
  "detected_ic": "string",
  "detected_protocol": "I2C | SPI | UART | Analog | GPIO | Unknown",
  "confidence": "high | medium | low",
  "pin_to_pin_connections": [
    {{
      "sensor_pin": "string",
      "target_pin": "string",
      "required": true,
      "purpose": "string",
      "reason_from_datasheet": "string"
    }}
  ],
  "optional_connections": [
    {{
      "sensor_pin": "string",
      "target_pin": "string",
      "purpose": "string"
    }}
  ],
  "power_notes": ["string"],
  "warnings": ["string"],
  "assumptions": ["string"]
}}

Rules:
- Only include pins that are actually needed to connect the sensor to the Arduino Nano.
- Always include GND.
- Always include a power pin if the datasheet gives a supply voltage.
- Prefer the simplest common interface supported by the device.
- If multiple protocols are supported, prefer I2C, then SPI, then UART, then Analog/GPIO.
- Communication pins for the chosen protocol are required, not optional.
- For I2C, SDA and SCL must be in pin_to_pin_connections.
- For SPI, MOSI/SDI, MISO/SDO, SCK/SCLK, and CS must be in pin_to_pin_connections.
- Optional pins are only extra pins like INT, AD0, FSYNC, reset, enable, address select, or unused chip-select alternatives.
- If the datasheet is unclear, set confidence to low.
- Use only physical package/module/header pins.
- Do not use register names, bit fields, or memory map names.
- For I2C, the sensor pins must be named SDA and SCL unless the actual extracted component pinout uses different labels.
- Never rename SDA/SCL to AD0/AD1.
- AD0 is usually an address-select pin, not SDA.
- If the extracted component has pins labeled SDA and SCL, use those exact names.
- Interrupt pins like INT, IRQ, FSYNC are optional unless the user explicitly asks for interrupt wiring.
- ALWAYS include power and ground as actual pin_to_pin_connections, not only in power_notes.
- Do not put required power wiring only in power_notes.
"""
    response_text = call_llm_json(prompt, temperature=0.0, max_tokens=1400, purpose="wiring")
    return parse_json_from_llm(response_text)


def ask_llm_for_wiring(datasheet_text):
    board_json = json.dumps(TARGET_BOARD, separators=(",", ":"))
    return ask_llm_for_wiring_cached(datasheet_text, board_json)


def add_required_power_connections(result):
    connections = result.get("pin_to_pin_connections", [])

    text_blob = json.dumps(result).upper()

    sensor_pins = {
        str(wire.get("sensor_pin", "")).upper().replace(".", "").replace(" ", "")
        for wire in connections
    }

    has_gnd = any("GND" in pin or "GROUND" in pin for pin in sensor_pins)
    has_power = any(
        p in sensor_pins or p in text_blob
        for p in ["VDD", "VCC", "VIN", "VLOGIC", "3V3", "5V"]
    )

    if not has_gnd:
        connections.append({
            "sensor_pin": "GND",
            "target_pin": "GND",
            "required": True,
            "purpose": "Ground reference",
            "reason_from_datasheet": "Sensor requires common ground with Arduino Nano",
        })

    if not any(
        p in sensor_pins
        for p in ["VDD", "VCC", "VIN", "VLOGIC", "3V3", "5V"]
    ):
        power_pin = "VDD" if "VDD" in text_blob else "VCC"
        connections.append({
            "sensor_pin": power_pin,
            "target_pin": "3V3",
            "required": True,
            "purpose": "Power supply",
            "reason_from_datasheet": "Using detected sensor supply pin from datasheet power notes",
        })

    result["pin_to_pin_connections"] = connections
    return result

def normalize_wiring_targets(result):
    fixed = []
    seen = set()

    all_connections = []
    all_connections.extend(result.get("pin_to_pin_connections", []))
    all_connections.extend(result.get("optional_connections", []))

    def norm(value):
        return str(value or "").upper().replace(" ", "").replace("-", "").replace("_", "").replace("²", "2")

    def add(sensor_pin, target_pin, purpose, required=True):
        key = (norm(sensor_pin), norm(target_pin))
        if key in seen:
            return
        seen.add(key)
        fixed.append({
            "sensor_pin": sensor_pin,
            "target_pin": target_pin,
            "required": required,
            "purpose": purpose,
            "reason_from_datasheet": "Corrected by Arduino Nano wiring rules after LLM extraction",
        })

    text = json.dumps(result).upper().replace("²", "2")

    if "SDA" in text or "SDI" in text:
        add("SDA", "A4", "I2C SDA")

    if "SCL" in text or "SCLK" in text:
        add("SCL", "A5", "I2C SCL")

    if "GND" in text or "GROUND" in text:
        add("GND", "GND", "Ground")

    if "3V" in text or "VCC" in text or "VDD" in text or "VIN" in text:
        add("3V", "3V3", "Power")

    if "INT" in text or "IRQ" in text:
        add("INT", "D2", "Interrupt", required=False)

    result["pin_to_pin_connections"] = fixed
    result["optional_connections"] = []
    return result

@wiring_bp.route("/extract-component", methods=["POST"])
def extract_component():

    try:
        pdf_path, filename = save_uploaded_pdf()
        datasheet_text = extract_relevant_pdf_text(pdf_path)

        try:
            raw_result = ask_llm_for_component_cached(datasheet_text)
            result = normalize_component_result(
                raw_result,
                fallback_name=filename.replace(".pdf", "")
            )

            result["component"] = repair_pin_numbering_from_text(
                result["component"],
                datasheet_text
            )

            _log_sensitive_wiring_content("REPAIRED COMPONENT OUTPUT", result)

            if not result["component"]["pins"]:
                raise ValueError("LLM returned zero pins")

            return jsonify(result)

        except Exception as llm_error:
            log_backend_exception("Component extraction", llm_error)
            return jsonify({
                **frontend_safe_error(
                    "Could not extract pins from the uploaded datasheet.",
                    "component_extraction_failed",
                ),
                "component": {
                    "ref": "U2",
                    "name": filename.replace(".pdf", ""),
                    "type": "Sensor",
                    "protocols": [],
                    "pins": []
                }
            }), 500

    except Exception as error:
        log_backend_exception("Datasheet upload", error)
        return jsonify(frontend_safe_error(
            "Could not process the uploaded datasheet.",
            "datasheet_upload_failed",
        )), 500


@wiring_bp.route("/generate-wiring", methods=["POST"])
def generate_wiring():

    try:
        body = request.get_json(silent=True) or {}
        if set(body) - {"sensor"}:
            return jsonify({"error": "Only the sensor field is accepted.", "error_code": "invalid_wiring_contract"}), 400
        sensor = re.sub(r"[^a-z0-9_-]", "", str(body.get("sensor") or "mpu6050").lower())[:64]
        pdf_path = SENSOR_DATASHEETS.get(sensor)

        if not pdf_path:
            return jsonify({"error": "Unknown sensor.", "error_code": "unknown_sensor"}), 404

        datasheet_text = extract_relevant_pdf_text(pdf_path)
        result = ask_llm_for_wiring(datasheet_text)
        result = normalize_wiring_targets(result)
        result = add_required_power_connections(result)

        return jsonify(result)

    except Exception as error:
        log_backend_exception("Wiring generation", error)
        return jsonify(frontend_safe_error(
            "Could not generate wiring for this component.",
            "wiring_generation_failed",
            pin_to_pin_connections=[],
        )), 500


@wiring_bp.route("/upload-datasheet-wiring", methods=["POST"])
def upload_datasheet_wiring():

    try:
        component_json = request.form.get("component")

        if component_json:
            component = json.loads(component_json)

            if component.get("pins"):
                datasheet_text = ""

                if "pdf" in request.files:
                    pdf_path, filename = save_uploaded_pdf()
                    datasheet_text = extract_relevant_pdf_text(pdf_path)

                if datasheet_text:
                    component = repair_pin_numbering_from_text(component, datasheet_text)

                _log_sensitive_wiring_content("COMPONENT USED FOR WIRING", {"component": component})

                result = deterministic_route_component(component)

                _log_sensitive_wiring_content("WIRING OUTPUT", result)

                return jsonify(result)

        pdf_path, filename = save_uploaded_pdf()
        datasheet_text = extract_relevant_pdf_text(pdf_path)

        try:
            raw_component = ask_llm_for_component_cached(datasheet_text)
            normalized = normalize_component_result(
                raw_component,
                fallback_name=filename.replace(".pdf", "")
            )
            component = normalized["component"]
            component = repair_pin_numbering_from_text(component, datasheet_text)
            result = deterministic_route_component(component)
            return jsonify(result)

        except Exception as parse_error:
            log_backend_exception("Uploaded component parsing", parse_error)
            return jsonify({
                "detected_ic": "Uploaded Sensor",
                "detected_protocol": "Unknown",
                "confidence": "low",
                "pin_to_pin_connections": [],
                "optional_connections": [],
                "warnings": ["Could not parse the generated component data."],
                "assumptions": []
            })

    except Exception as error:
        log_backend_exception("Uploaded datasheet wiring", error)
        return jsonify(frontend_safe_error(
            "Could not generate wiring from the uploaded datasheet.",
            "uploaded_wiring_generation_failed",
            pin_to_pin_connections=[],
        )), 500


@wiring_bp.route("/schematic/validate", methods=["POST"])
def validate_schematic():
    """Validate a converted or edited schematic without invoking an LLM."""

    try:
        body = request.get_json(silent=True) or {}
        schematic_state = body.get("schematic_state") or body.get("schematicState") or {}
        source_graph = body.get("source_graph") or body.get("sourceGraph") or None
        request_id = str(body.get("request_id") or body.get("requestId") or "").strip()
        result = validate_schematic_state(schematic_state, source_graph)
        log_schematic_wiring(schematic_state, result, request_id=request_id)
        return jsonify(result)
    except Exception as error:
        log_backend_exception("Schematic validation", error)
        return jsonify({
            **frontend_safe_error(
                "The schematic could not be validated.",
                "schematic_validation_failed",
            ),
            "status": "validation_unavailable",
            "counts": {
                "structural_blockers": 0,
                "verification": 1,
                "advisory": 0,
                "information": 0,
            },
            "issues": [],
        }), 500

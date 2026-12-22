from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types

import pytest


def _load_schematic_evidence_module():
    replacements = {}

    flask = types.ModuleType("flask")
    class Blueprint:
        def __init__(self, *args, **kwargs):
            pass
        def post(self, route):
            return lambda fn: fn
        def get(self, route):
            return lambda fn: fn
        def route(self, route, methods=None):
            return lambda fn: fn
    class Response:
        def __init__(self, *args, **kwargs):
            self.status_code = 200
    class Request:
        def get_json(self, silent=True):
            return {}
    flask.Blueprint = Blueprint
    flask.Response = Response
    flask.jsonify = lambda value=None, *args, **kwargs: value if value is not None else kwargs
    flask.request = Request()
    flask.stream_with_context = lambda fn: fn
    replacements["flask"] = flask

    error_handling = types.ModuleType("error_handling")
    error_handling.frontend_safe_error = lambda error, *args, **kwargs: str(error)
    error_handling.log_backend_exception = lambda *args, **kwargs: None
    replacements["error_handling"] = error_handling

    document_upload = types.ModuleType("document_upload")
    document_upload.attachment_context = lambda *args, **kwargs: []
    document_upload.attachment_evidence_records = lambda *args, **kwargs: []
    replacements["document_upload"] = document_upload

    llm = types.ModuleType("llm")
    llm.call_llm_json = lambda **kwargs: {}
    llm.parse_json_from_llm = lambda value: json.loads(value)
    replacements["llm"] = llm

    security = types.ModuleType("security")
    security.current_demo_subject = lambda: "test"
    replacements["security"] = security

    previous = {name: sys.modules.get(name) for name in replacements}
    sys.modules.update(replacements)
    try:
        path = Path(__file__).with_name("schematic_evidence.py")
        spec = importlib.util.spec_from_file_location("_schematic_evidence_impl_contract_test", path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        # The production authoritative-evidence cache is intentionally persistent.
        # Give every isolated schematic-evidence module its own cache so one test's
        # verified fake MPN cannot become another test's pre-existing evidence.
        from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
        from electrical_design.native_evidence import NativeEvidenceStore
        from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache
        cache_root = Path(tempfile.mkdtemp(prefix="maverick-evidence-test-"))
        authoritative_cache = AuthoritativeEvidenceCache(cache_root / "authoritative" / "index.json")
        native_store = NativeEvidenceStore(cache_root / "native" / "index.json", bootstrap_legacy=False)
        source_candidate_cache = OfficialSourceCandidateCache(cache_root / "official_sources" / "index.json")
        module.get_authoritative_evidence_cache = lambda: authoritative_cache
        module.get_native_evidence_store = lambda: native_store
        module.get_official_source_candidate_cache = lambda: source_candidate_cache
        return module
    finally:
        for name, value in previous.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


def test_deterministic_pdf_pin_table_is_package_authority_for_bare_ic_only():
    module = _load_schematic_evidence_module()
    pages = [{"page": 11, "text": "42 PA9 USART1_TX alternate function\n43 PA10 USART1_RX alternate function\n1.8 V to 3.6 V"}]
    bare = {"id": "mcu", "implementation_level": "bare_ic"}
    evidence = module._deterministic_evidence(bare, pages, "sha256:bare", "https://manufacturer.example/mcu.pdf")
    assert {item["pin_name"] for item in evidence["package_pins"]} == {"PA9", "PA10"}
    assert all(item["accessibility"] == "package_pin" for item in evidence["package_pins"])

    board = {"id": "devboard", "implementation_level": "board_module"}
    board_evidence = module._deterministic_evidence(board, pages, "sha256:board", "https://manufacturer.example/board.pdf")
    assert board_evidence["package_pins"] == []
    assert board_evidence["pinout"] == []
    assert board_evidence["external_connectors"] == []
    assert board_evidence["external_pads"] == []


def test_llm_board_extraction_discards_internal_pinout_and_keeps_external_connector(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    captured = []

    def fake_llm(**kwargs):
        captured.append(kwargs)
        prompt = json.loads(kwargs["user_prompt"])
        if prompt["evidence_type"] == "connector_facts":
            return {
                "pinout": [
                    {"pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"], "page": 20},
                ],
                "external_connectors": [
                    {
                        "connector_id": "J1",
                        "page": 5,
                        "pins": [
                            {"pin_number": "3", "pin_name": "TX", "alternate_functions": ["UART_TX"], "direction": "output"},
                        ],
                    }
                ],
                "source_references": [{"document": "User manual", "page": 5, "section": "J1 header"}],
            }
        if prompt["evidence_type"] == "rating_facts":
            return {"supply_ranges": [{"minimum_v": 5.0, "maximum_v": 5.0, "page": 4}]}
        return {}

    module.call_llm_json = fake_llm
    material = {"id": "board", "implementation_level": "board_module", "exact_part": "Example Control Board"}
    pages = [
        {"page": 5, "text": "External connector J1 header pin 3 TX user accessible output."},
        {"page": 20, "text": "Internal schematic MCU package pin 42 PA9 USART1_TX."},
        {"page": 4, "text": "Recommended operating conditions: input supply 5.0 V."},
    ]
    result = module._llm_extract_evidence(material, pages, {"document_hash": "sha256:board-focused"})
    assert result["pinout"] == []
    assert result["package_pins"] == []
    assert len(result["external_connectors"]) == 1
    assert result["external_connectors"][0]["connector_id"] == "J1"
    assert result["external_connectors"][0]["accessibility"] == "external"
    connector_prompt = next(json.loads(item["user_prompt"]) for item in captured if item["purpose"] == "schematic_evidence_extract_connector_facts")
    assert connector_prompt["implementation_class"] == "board_module"
    assert "externally user-accessible" in connector_prompt["implementation_contract"]
    assert "package_pins" not in connector_prompt["requested_fields"]


def test_llm_bare_ic_retains_verified_package_fields_and_ratings(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)

    def fake_llm(**kwargs):
        prompt = json.loads(kwargs["user_prompt"])
        if prompt["evidence_type"] == "pin_facts":
            return {
                "package_pins": [
                    {
                        "package_pin_number": "19",
                        "pin_name": "VDD",
                        "electrical_type": "power_in",
                        "direction": "none",
                        "power_domain": "VDD",
                        "required": True,
                        "recommended_operating_range": {"voltage_min": 1.8, "voltage_max": 3.6, "unit": "V"},
                        "absolute_max": {"voltage_max": 4.0, "unit": "V"},
                        "page": 12,
                        "source_section": "Pin definitions",
                    },
                    {"package_pin_number": "20", "pin_name": "NC", "electrical_type": "nc", "nc": True, "page": 12},
                ]
            }
        if prompt["evidence_type"] == "rating_facts":
            return {
                "recommended_operating_limits": [{"parameter": "VDD", "minimum_v": 1.8, "maximum_v": 3.6, "page": 50}],
                "absolute_maximums": [{"parameter": "VDD", "maximum_v": 4.0, "page": 48}],
            }
        return {}

    module.call_llm_json = fake_llm
    material = {"id": "mcu", "implementation_level": "bare_ic", "exact_part": "STM32F405RGT6"}
    pages = [
        {"page": 12, "text": "Pin definitions package pins: 19 VDD power input, 20 NC."},
        {"page": 48, "text": "Absolute maximum ratings: VDD maximum 4.0 V."},
        {"page": 50, "text": "Recommended operating conditions: VDD 1.8 V to 3.6 V."},
    ]
    result = module._llm_extract_evidence(material, pages, {"document_hash": "sha256:bare-focused"})
    assert len(result["package_pins"]) == 2
    assert result["package_pins"][0]["recommended_operating_range"]["voltage_max"] == 3.6
    assert result["package_pins"][1]["nc"] is True
    assert result["recommended_operating_limits"][0]["parameter"] == "VDD"
    assert result["absolute_maximums"][0]["maximum_v"] == 4.0



def test_targeted_terminal_evidence_refreshes_partial_module_without_distributor_search(tmp_path):
    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    module._download_datasheet = lambda url: (tmp_path / "manual.pdf", "sha256:terminal-targeted")
    module._extract_pdf_pages = lambda path: [
        {"page": 7, "text": "External header J4: pin 1 TX, pin 2 RX. User accessible UART connector."},
        {"page": 22, "text": "Internal MCU schematic: package pin 42 PA9 USART1_TX."},
    ]
    module._focused_pages = lambda pages, evidence_type: pages
    module._digikey_lookup = lambda query: (_ for _ in ()).throw(AssertionError("DigiKey must not run during terminal hydration"))
    module._mouser_lookup = lambda query: (_ for _ in ()).throw(AssertionError("Mouser must not run during terminal hydration"))
    captured = []

    def fake_llm(**kwargs):
        captured.append(json.loads(kwargs["user_prompt"]))
        return {
            "external_connectors": [{
                "connector_id": "J4",
                "pins": [
                    {"pin_number": "1", "pin_name": "TX", "alternate_functions": ["UART_TX"], "direction": "output"},
                    {"pin_number": "2", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input"},
                ],
            }],
            "pinout": [{"pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"]}],
            "source_references": [{"document": "Official board manual", "page": 7, "section": "J4 header"}],
        }

    module.call_llm_json = fake_llm
    material = {
        "id": "board",
        "name": "Example Development Board",
        "exact_part": "Example Development Board",
        "manufacturer": "Example Manufacturer",
        "mpn": "DEV-BOARD-X",
        "implementation_level": "board_module",
        "documentation": {
            "manufacturer": "Example Manufacturer",
            "mpn": "DEV-BOARD-X",
            "datasheet_url": "https://manufacturer.example/dev-board-manual.pdf",
            "manufacturer_product_url": "https://manufacturer.example/dev-board",
        },
        "evidence": {
            "document_hash": "sha256:identity",
            "ratings": {"input_voltage_v": 5.0},
        },
    }
    result = module.resolve_terminal_evidence(
        material,
        required_fields=["external_connectors", "external_pads", "external_terminal_labels"],
        unresolved_surfaces=["UART_TX", "UART_RX"],
    )
    assert result["terminal_evidence_resolution"]["status"] == "resolved"
    assert result["terminal_evidence_resolution"]["missing_fields"] == []
    assert len(result["evidence"]["external_connectors"]) == 1
    assert result["evidence"]["external_connectors"][0]["connector_id"] == "J4"
    assert result["evidence"]["pinout"] == []
    assert captured[0]["target_hints"] == ["UART_TX", "UART_RX"]
    assert captured[0]["evidence_type"] == "connector_facts"


def test_parallel_fact_extraction_runs_independent_evidence_tasks_concurrently(tmp_path):
    import threading
    import time

    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts_parallel"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    active = 0
    max_active = 0
    progress = []

    def fake_llm(**kwargs):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.04)
            prompt = json.loads(kwargs["user_prompt"])
            evidence_type = prompt["evidence_type"]
            if evidence_type == "connector_facts":
                return {"external_terminal_labels": [{"pin_number": "1", "pin_name": "TX", "external": True}]}
            if evidence_type == "rating_facts":
                return {"supply_ranges": [{"minimum_v": 3.3, "maximum_v": 5.0}]}
            if evidence_type == "support_requirements":
                return {"required_support": []}
            if evidence_type == "reference_circuit_facts":
                return {"reference_circuit_facts": []}
            return {}
        finally:
            with lock:
                active -= 1

    module.call_llm_json = fake_llm
    material = {"id": "module", "implementation_level": "board_module", "exact_part": "Example Module"}
    pages = [
        {"page": 1, "text": "External connector header pinout. Recommended operating voltage 3.3 V to 5.0 V. Decoupling support. Reference circuit."},
        {"page": 2, "text": "Connector terminal TX and GND. Typical application schematic and protection."},
    ]
    result = module._llm_extract_evidence(
        material,
        pages,
        {"document_hash": "sha256:parallel"},
        progress_callback=lambda event: progress.append(dict(event)),
    )

    assert max_active >= 2
    assert result["external_terminal_labels"]
    assert any("Extracting" in str(event.get("message")) for event in progress)
    assert any(event.get("status") == "done" for event in progress)


def test_focused_evidence_deadline_prevents_starting_new_llm_work(tmp_path):
    import time

    module = _load_schematic_evidence_module()
    module.FACT_CACHE = tmp_path / "facts_deadline"
    module.FACT_CACHE.mkdir(parents=True, exist_ok=True)
    calls = []
    module.call_llm_json = lambda **kwargs: calls.append(kwargs) or {}

    material = {"id": "module", "implementation_level": "board_module", "exact_part": "Example Module"}
    pages = [{"page": 1, "text": "External connector pinout voltage support reference circuit."}]

    with pytest.raises(TimeoutError):
        module._llm_extract_evidence(
            material,
            pages,
            {"document_hash": "sha256:deadline"},
            deadline_monotonic=time.monotonic() - 0.01,
        )

    assert calls == []

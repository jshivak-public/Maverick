"""Opt-in public-web integration tests for Maverick hardware evidence research.

Disabled in ordinary CI. Run manually/nightly with:

    MAVERICK_RUN_LIVE_HARDWARE_EVIDENCE_TESTS=1 \
      python -m pytest -q test_evidence_to_schematic_live_integration.py -s

No paid search/component API is required; the fixture forces the public no-key
search lane and disables paid distributor adapters for the test process.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import time
from typing import Any, Mapping

import pytest

from test_hardware_evidence_research_promotion import _load_schematic_evidence_module

LIVE_ENABLED = os.getenv("MAVERICK_RUN_LIVE_HARDWARE_EVIDENCE_TESTS", "").strip().lower() in {"1", "true", "yes", "on"}
pytestmark = pytest.mark.skipif(
    not LIVE_ENABLED,
    reason="opt-in public-web suite; set MAVERICK_RUN_LIVE_HARDWARE_EVIDENCE_TESTS=1",
)


@dataclass(frozen=True)
class LiveFixture:
    fixture_id: str
    product_class: str
    identity: str
    manufacturer: str
    domain: str
    implementation_level: str
    require_ratings: bool = True
    require_interfaces: bool = True
    require_terminals: bool = True


LIVE_FIXTURES = [
    LiveFixture("mainstream_mcu", "mainstream MCU", "STM32G0B1CBT6", "STMicroelectronics", "st.com", "bare_ic"),
    LiveFixture("ti_standard_ic", "standard power IC", "TPS62160DGKR", "Texas Instruments", "ti.com", "bare_ic"),
    LiveFixture("microchip_standard_ic", "standard regulator IC", "MCP1700T-3302E/TT", "Microchip Technology", "microchip.com", "bare_ic"),
    LiveFixture("fpv_camera_html", "commercial FPV camera", "Caddx Ratel 2", "Caddx", "caddxfpv.com", "external_device"),
    LiveFixture("vtx_product_page", "video transmitter module", "Rush Tank Solo", "RUSHFPV", "rushfpv.net", "external_device"),
    LiveFixture("buzzer_module", "buzzer/finder module", "VIFLY Finder 2", "VIFLY", "viflydrone.com", "external_device"),
    LiveFixture("motor_product_page", "brushless motor", "V2207 V2 1750KV", "T-Motor", "tmotor.com", "external_device", require_interfaces=False, require_terminals=False),
]


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _records(resolved: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    for raw in [*_list(resolved.get("evidence_records")), *_list(_dict(resolved.get("evidence")).get("evidence_records"))]:
        if isinstance(raw, Mapping):
            item = dict(raw)
            if item not in result:
                result.append(item)
    return result


def _stage_record(fixture: LiveFixture, resolved: Mapping[str, Any], elapsed_ms: int) -> dict[str, Any]:
    research = _dict(resolved.get("hardware_evidence_research"))
    attempts = [dict(item) for item in _list(research.get("attempts")) if isinstance(item, Mapping)]
    documents = [dict(item) for item in _list(research.get("documents")) if isinstance(item, Mapping)]
    records = _records(resolved)
    manufacturer_records = [item for item in records if str(item.get("authority") or "").lower() == "manufacturer"]
    accepted = manufacturer_records[0] if manufacturer_records else {}
    evidence = _dict(resolved.get("evidence"))
    documentation = _dict(resolved.get("documentation"))

    source_url = str(
        accepted.get("source_url")
        or documentation.get("manufacturer_product_url")
        or documentation.get("datasheet_url")
        or research.get("manufacturer_product_url")
        or research.get("datasheet_url")
        or ""
    )
    fetch_ok = any(item.get("stage") in {"fetch_parse", "linked_document_fetch"} and item.get("status") == "ok" for item in attempts)
    render_used = any(bool(item.get("rendered")) for item in attempts)
    cache_reused = bool(accepted.get("content_hash")) and not fetch_ok
    ratings = _dict(resolved.get("ratings")) or _dict(resolved.get("specifications"))
    rating_facts = bool(ratings) or bool(_list(evidence.get("supply_ranges")))
    interfaces = _list(resolved.get("interfaces")) or _list(evidence.get("interfaces"))
    terminals = (
        _list(resolved.get("verified_physical_terminals"))
        or _list(evidence.get("external_terminal_labels"))
        or _list(evidence.get("external_pads"))
    )

    return {
        "fixture_id": fixture.fixture_id,
        "product_class": fixture.product_class,
        "requested_identity": fixture.identity,
        "identity_discovery": {
            "status": "ok" if str(resolved.get("mpn") or resolved.get("product_code") or resolved.get("exact_part") or "") else "failed",
            "selected_identity": str(resolved.get("mpn") or resolved.get("product_code") or resolved.get("exact_part") or ""),
        },
        "manufacturer_discovery": {
            "status": "ok" if str(resolved.get("manufacturer") or "") else "failed",
            "manufacturer": str(resolved.get("manufacturer") or ""),
            "expected_domain": fixture.domain,
        },
        "source_discovery": {"status": "ok" if source_url else "failed", "source_url": source_url},
        "fetch": {"status": "ok" if fetch_ok else "cache_reused" if cache_reused else "failed"},
        "render_fallback": {"status": "used" if render_used else "not_required"},
        "parsing": {"status": "ok" if documents else "cache_reused" if cache_reused else "failed", "document_count": len(documents)},
        "identity_binding": {"status": "ok" if accepted.get("identity_binding") else "failed", "binding": str(accepted.get("identity_binding") or "")},
        "evidence_record_promotion": {"status": "ok" if accepted else "failed", "evidence_id": str(accepted.get("evidence_id") or "")},
        "ratings_extraction": {"status": "ok" if rating_facts else "missing", "fact_count": len(ratings) + len(_list(evidence.get("supply_ranges")))},
        "interface_extraction": {"status": "ok" if interfaces else "missing", "fact_count": len(interfaces)},
        "terminal_extraction": {"status": "ok" if terminals else "missing", "fact_count": len(terminals)},
        "timings_ms": {**_dict(research.get("timings_ms")), "total_latency_ms": elapsed_ms},
        "research_attempts": attempts,
    }


def _require_stage(record: Mapping[str, Any], stage: str, allowed: set[str]) -> None:
    status = str(_dict(record.get(stage)).get("status") or "")
    if status not in allowed:
        raise AssertionError(f"LIVE_STAGE_FAILED:{stage}:{status}\n{json.dumps(record, indent=2, sort_keys=True)}")


@pytest.mark.parametrize("fixture", LIVE_FIXTURES, ids=lambda item: item.fixture_id)
def test_live_public_web_evidence_pipeline_reports_exact_stage(monkeypatch, record_property, fixture: LiveFixture):
    trusted = {item.manufacturer: item.domain for item in LIVE_FIXTURES}
    monkeypatch.setenv("SCHEMATIC_TRUSTED_MANUFACTURER_DOMAINS", json.dumps(trusted))
    import electrical_design.manufacturer_registry as registry_module
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", None)
    schematic_evidence = _load_schematic_evidence_module()

    monkeypatch.setenv("HARDWARE_EVIDENCE_SEARCH_MODE", "auto")
    monkeypatch.setenv("ELECTRICAL_PART_WEB_SEARCH_PROVIDER", "duckduckgo")
    monkeypatch.setenv("HARDWARE_EVIDENCE_HEADLESS_BROWSER", "auto")
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_HTTP_TIMEOUT", "8")
    monkeypatch.setenv("SCHEMATIC_EVIDENCE_DATASHEET_HTTP_TIMEOUT", "15")
    # The live suite must work without paid APIs even if the developer machine has keys.
    monkeypatch.setattr(schematic_evidence, "_digikey_lookup", lambda identity: None)
    monkeypatch.setattr(schematic_evidence, "_mouser_lookup", lambda identity: None)
    monkeypatch.setattr(schematic_evidence, "_nexar_lookup", lambda identity: None)
    schematic_evidence._reset_hardware_evidence_research_service_for_tests()

    material = {
        "id": f"live:{fixture.fixture_id}",
        "name": fixture.identity,
        "exact_part": fixture.identity,
        "mpn": fixture.identity,
        "manufacturer": fixture.manufacturer,
        "implementation_level": fixture.implementation_level,
        "component_form": fixture.implementation_level,
        "category": fixture.product_class,
    }

    started = time.monotonic()
    try:
        resolved = schematic_evidence._resolve_single_material(
            material,
            allow_official_web_override=True,
            evidence_scope="full",
        )
    except Exception as error:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        record = {
            "fixture_id": fixture.fixture_id,
            "requested_identity": fixture.identity,
            "failed_stage": "production_resolution_exception",
            "error_type": type(error).__name__,
            "error": str(error)[:500],
            "timings_ms": {"total_latency_ms": elapsed_ms},
        }
        record_property("hardware_evidence_stage_record", json.dumps(record, sort_keys=True))
        raise AssertionError(f"LIVE_STAGE_FAILED:production_resolution_exception\n{json.dumps(record, indent=2, sort_keys=True)}") from error

    elapsed_ms = int((time.monotonic() - started) * 1000)
    record = _stage_record(fixture, resolved, elapsed_ms)
    record_property("hardware_evidence_stage_record", json.dumps(record, sort_keys=True))
    print("LIVE_HARDWARE_EVIDENCE_RESULT=" + json.dumps(record, sort_keys=True))

    _require_stage(record, "identity_discovery", {"ok"})
    _require_stage(record, "manufacturer_discovery", {"ok"})
    _require_stage(record, "source_discovery", {"ok"})
    _require_stage(record, "fetch", {"ok", "cache_reused"})
    _require_stage(record, "parsing", {"ok", "cache_reused"})
    _require_stage(record, "identity_binding", {"ok"})
    _require_stage(record, "evidence_record_promotion", {"ok"})
    if fixture.require_ratings:
        _require_stage(record, "ratings_extraction", {"ok"})
    if fixture.require_interfaces:
        _require_stage(record, "interface_extraction", {"ok"})
    if fixture.require_terminals:
        _require_stage(record, "terminal_extraction", {"ok"})

from __future__ import annotations

from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def test_candidate_discovery_is_identity_only_and_strips_untrusted_claims():
    module = _load_schematic_evidence_module()
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs)
        return {
            "candidates": [
                {
                    "manufacturer": "Arduino",
                    "exact_part": "Arduino Nano ESP32",
                    "mpn_or_product_code": "ABX00083",
                    "reason": "Candidate identity only",
                    # These must never survive discovery authority.
                    "datasheet_url": "https://evil.example/fake.pdf",
                    "pinout": [{"pin": "1", "function": "POWER"}],
                    "verified": True,
                }
            ]
        }

    module.call_llm_json = fake_call

    candidates = module.propose_product_candidates(
        "Generic microcontroller board",
        component={"id": "controller", "component_form": "board_module"},
        constraints={"logic_voltage_v": 3.3},
    )

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["manufacturer"] == "Arduino"
    assert candidate["exact_part"] == "Arduino Nano ESP32"
    assert candidate["product_code"] == "ABX00083"
    assert candidate["source_kind"] == "model"
    assert candidate["candidate_discovery_unverified"] is True
    assert "datasheet_url" not in candidate
    assert "pinout" not in candidate
    assert "verified" not in candidate
    assert calls[0]["purpose"] == "electrical_part_candidate_discovery"


def test_candidate_discovery_failure_returns_no_authoritative_candidate():
    module = _load_schematic_evidence_module()
    module.call_llm_json = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable"))

    assert module.propose_product_candidates("Specialty module") == []


def test_candidate_discovery_preserves_official_url_hypotheses_only_as_untrusted_metadata():
    module = _load_schematic_evidence_module()
    module.call_llm_json = lambda **_kwargs: {
        "candidates": [{
            "manufacturer": "Acme Instruments",
            "exact_part": "X200",
            "mpn_or_product_code": "X200",
            "official_domain_hypothesis": "acme.example",
            "official_product_url_hypothesis": "https://acme.example/products/x200",
            "official_datasheet_url_hypothesis": "https://acme.example/docs/x200.pdf",
            "reason": "identity discovery only",
        }]
    }

    candidate = module.propose_product_candidates("Acme X200")[0]

    assert candidate["official_domain_hypothesis"] == "acme.example"
    assert candidate["official_product_url_hypothesis"] == "https://acme.example/products/x200"
    assert candidate["official_datasheet_url_hypothesis"] == "https://acme.example/docs/x200.pdf"
    assert candidate["candidate_discovery_unverified"] is True
    assert candidate.get("manufacturer_domain_trusted") is not True
    assert "evidence" not in candidate

from pathlib import Path

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT.parent / "src" / "VirtualPrototypeAssistant.jsx"


def test_blanket_prompt_prevents_unjustified_monolithic_geometry_without_product_specific_rules():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    assert "Never inflate a body, enclosure, tray, payload, or generic structure" in source
    assert "Derive product morphology from the canonical roles and relationships" in source
    assert "Preserve functional exposure" in source
    assert "part -> mount/interface -> primary structure -> support/contact datum" in source
    assert "For wheeled ground robots" not in source
    assert "giant monolithic box on stilts" not in source


def test_three_independent_sol_specialties_identify_concrete_mistakes_and_feed_bounded_repair():
    source = (ROOT / "virtual_prototype_generation.py").read_text(encoding="utf-8")
    for specialty in ("canonical_coverage", "mechanical_integrity", "functional_orientation"):
        assert f'"{specialty}"' in source
    assert 'purpose = f"virtual_prototype_specialist_auditor_{specialty}"' in source
    assert "detected_issues" in source
    assert "canonical_evidence" in source
    assert "repair_instruction" in source
    assert "verification_check" in source
    assert "_merge_specialist_reviews" in source
    assert "canonical_audit_ledger" in source
    assert "virtual_prototype_bounded_repair_" in source


def test_frontend_renders_intermediate_prototype_while_bug_resolution_continues():
    source = FRONTEND.read_text(encoding="utf-8")
    assert 'packet?.type === "preview"' in source
    assert 'generation_status: preview.generation_status || "resolving_bugs"' in source
    assert "preview_only: true" in source
    assert "run independent Sol auditors and bounded repair cycles" in source


def test_deployment_timeout_allows_multi_pass_sol_pipeline():
    gunicorn = (ROOT / "gunicorn.conf.py").read_text(encoding="utf-8")
    render = (ROOT.parent / "render.yaml").read_text(encoding="utf-8")
    assert 'MAVERICK_GUNICORN_TIMEOUT_SECONDS", "1200"' in gunicorn
    assert "VIRTUAL_PROTOTYPE_SPECIALIST_AUDITOR_COUNT" in render
    assert 'value: "3"' in render
    assert "VIRTUAL_PROTOTYPE_MAX_REPAIR_CYCLES" in render

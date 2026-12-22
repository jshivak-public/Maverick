from pathlib import Path

from electrical_design.realization_checkpoint_store import (
    architecture_fingerprint,
    electrical_design_matches_architecture,
    load_realization_checkpoint,
    save_realization_checkpoint,
)
from schematic_generation_jobs import cancel_generation_job, register_generation_job, unregister_generation_job


def _architecture(system_revision_id: str, component_id: str = "controller"):
    return {
        "project_id": "p",
        "architecture_revision": 1,
        "system_revision_id": system_revision_id,
        "components": [{"id": component_id, "type": "Controller", "exact_part": "CTRL-1"}],
        "connections": [],
        "materials": [],
    }


def test_playwright_is_declared_backend_dependency():
    requirements = Path(__file__).with_name("requirements.txt").read_text(encoding="utf-8")
    assert any(line.strip().lower().startswith("playwright") for line in requirements.splitlines())


def test_server_checkpoint_requires_exact_architecture_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("MAVERICK_REALIZATION_CHECKPOINT_DIR", str(tmp_path))
    first = _architecture("p:system_revision:1:first")
    second = _architecture("p:system_revision:1:second")
    design = {
        "architecture_revision_id": "p:system_revision:1:first",
        "electrical_design_revision_id": "ed:1",
        "selected_parts": [{"component_id": "controller", "exact_part": "CTRL-1"}],
        "interface_intents": [{"id": "if:1"}],
        "circuit_blocks": [{"id": "block:1"}],
        "support_obligations": [{"id": "support:1", "status": "pending_dependency"}],
    }
    meta = save_realization_checkpoint(
        workspace_id="ws",
        request_id="req",
        architecture=first,
        electrical_design=design,
    )
    assert architecture_fingerprint(first) != architecture_fingerprint(second)
    restored = load_realization_checkpoint(
        workspace_id="ws",
        architecture=first,
        checkpoint_id=meta["checkpoint_id"],
    )
    assert restored is not None
    restored_design = restored["electrical_design"]
    assert restored_design["circuit_blocks"][0]["id"] == "block:1"
    assert restored_design["architecture_fingerprint"] == architecture_fingerprint(first)
    assert electrical_design_matches_architecture(restored_design, first) is True

    # An integer/revision-id match is not sufficient physical resume authority.
    weak_revision_only_design = {
        **design,
        "architecture_revision_id": "p:system_revision:1:first",
    }
    assert electrical_design_matches_architecture(weak_revision_only_design, first) is False
    assert electrical_design_matches_architecture({
        **restored_design,
        "architecture_fingerprint": architecture_fingerprint(second),
    }, first) is False

    assert load_realization_checkpoint(
        workspace_id="ws",
        architecture=second,
        checkpoint_id=meta["checkpoint_id"],
    ) is None


def test_generation_job_cancel_token_is_server_side():
    job = register_generation_job("req-cancel")
    try:
        assert job.cancel_event.is_set() is False
        assert cancel_generation_job("req-cancel") is True
        assert job.cancel_event.is_set() is True
    finally:
        unregister_generation_job("req-cancel", job)

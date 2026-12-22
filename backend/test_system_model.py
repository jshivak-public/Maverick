from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from architecture.electronic_engine import run_electronic_engine
from domain.system_model import (
    SYSTEM_MODEL_COLLECTIONS,
    commit_system_model,
    migrate_architecture_to_system_model,
    project_electrical_architecture,
    validate_system_model,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "system_map_delivery_rover.json"


def rover_architecture() -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    architecture = deepcopy(fixture["architecture"])
    architecture["planning_contract"] = deepcopy(fixture["planning_contract"])
    architecture["architecture_revision"] = 7
    return architecture


def test_legacy_architecture_migrates_into_complete_canonical_system_model():
    architecture = rover_architecture()
    original_components = deepcopy(architecture["components"])
    original_connections = deepcopy(architecture["connections"])

    model, diagnostics = migrate_architecture_to_system_model(architecture, revision=7)

    assert model["project_id"].startswith("proj_")
    assert model["revision"] == 7
    assert all(collection in model for collection in SYSTEM_MODEL_COLLECTIONS)
    assert model["artifact_manifests"]
    assert model["revision_history"][-1]["revision"] == 7
    assert diagnostics["canonical"] is True
    assert diagnostics["validation"]["valid"] is True
    assert {item["domain"] for item in model["subsystems"]} >= {"mechanical", "electrical", "software"}
    assert model["requirements"]
    assert model["functions"]
    assert model["parameters"]
    assert model["relationships"]

    projected = project_electrical_architecture(model, architecture)
    assert projected["components"] == original_components
    assert projected["connections"] == original_connections
    assert projected["system_model"] == model
    assert projected["architecture_revision"] == 7


def test_electrical_architecture_is_a_projection_of_canonical_component_state():
    architecture = rover_architecture()
    model, _ = migrate_architecture_to_system_model(architecture, revision=7)
    target = model["components"][0]
    component_id = target["id"]
    target["label"] = "Canonical replacement label"

    stale_base = deepcopy(architecture)
    next(item for item in stale_base["components"] if item["id"] == component_id)["label"] = "Stale projection label"
    projected = project_electrical_architecture(model, stale_base)

    assert next(item for item in projected["components"] if item["id"] == component_id)["label"] == "Canonical replacement label"


def test_commit_system_model_advances_one_revision_and_regenerates_projections():
    architecture = rover_architecture()
    commit_system_model(architecture, revision=7)
    first_model = deepcopy(architecture["system_model"])
    component = architecture["components"][0]
    component["role"] = "Updated through compatibility patch boundary"

    model, diagnostics = commit_system_model(architecture, revision=8)

    assert model["revision"] == 8
    assert architecture["architecture_revision"] == 8
    assert architecture["system_revision"] == 8
    assert architecture["system_model"]["revision"] == 8
    assert diagnostics["validation"]["valid"] is True
    assert next(item for item in model["components"] if item["id"] == component["id"])["role"] == "Updated through compatibility patch boundary"
    assert model["project_id"] == first_model["project_id"]
    assert model["artifact_manifests"]["system_map"]["source_revision"] == 8
    assert model["artifact_manifests"]["electrical_architecture"]["source_revision"] == 8
    assert all(
        manifest["source_revision"] != 8
        for artifact_type, manifest in model["artifact_manifests"].items()
        if artifact_type not in {"system_map", "electrical_architecture"}
    )
    assert [item["revision"] for item in model["revision_history"]][-2:] == [7, 8]


def test_system_map_electrical_nodes_reference_canonical_component_ids():
    architecture = rover_architecture()
    commit_system_model(architecture, revision=7)
    model = architecture["system_model"]
    component_ids = {item["id"] for item in model["components"]}

    electrical_nodes = [item for item in architecture["system_map"]["nodes"] if item.get("domain") == "electrical"]
    assert electrical_nodes
    assert all(
        component_id in component_ids
        for node in electrical_nodes
        for component_id in node.get("related_component_ids", [])
    )
    assert validate_system_model(model)["valid"] is True


def test_electronic_engine_consumes_and_recommits_the_system_model_projection():
    architecture = rover_architecture()
    commit_system_model(architecture, revision=7)
    component_id = architecture["components"][0]["id"]
    canonical_component = next(item for item in architecture["system_model"]["components"] if item["id"] == component_id)
    canonical_component["label"] = "Canonical engine input"
    next(item for item in architecture["components"] if item["id"] == component_id)["label"] = "Stale electrical projection"

    result = run_electronic_engine(architecture)
    projected_component = next(item for item in result["architecture"]["components"] if item["id"] == component_id)
    recommitted_component = next(item for item in result["architecture"]["system_model"]["components"] if item["id"] == component_id)

    assert projected_component["label"] == "Canonical engine input"
    assert recommitted_component["label"] == "Canonical engine input"
    assert result["architecture"]["system_model"]["revision"] == 7


def test_generated_artifact_keeps_exact_source_revision_and_becomes_stale():
    architecture = rover_architecture()
    architecture["artifact_statuses"] = {
        "schematic": {
            "status": "complete",
            "source_revision": 7,
            "generator_version": "schematic-generator/test",
            "model_provider": "azure_openai",
            "model_deployment": "test-deployment",
            "prompt_version": "schematic-v1",
            "input_hash": "input-7",
            "validation_status": "valid",
            "human_approval_status": "approved",
        }
    }
    first, _ = commit_system_model(architecture, revision=7)
    first_manifest = deepcopy(first["artifact_manifests"]["schematic"])

    architecture["components"][0]["role"] = "Canonical revision changed"
    second, _ = commit_system_model(architecture, revision=8)
    stale = second["artifact_manifests"]["schematic"]

    assert stale["artifact_revision_id"] == first_manifest["artifact_revision_id"]
    assert stale["system_revision_id"] == first_manifest["system_revision_id"]
    assert stale["source_revision"] == 7
    assert stale["status"] == "stale"
    assert stale["target_revision"] == 8
    assert stale["stale_against_system_revision_id"] == second["system_revision_id"]
    assert any(job["artifact_type"] == "schematic" for job in second["artifact_jobs"])


def test_new_artifact_revision_supersedes_prior_manifest_without_rewriting_it():
    architecture = rover_architecture()
    architecture["artifact_statuses"] = {
        "schematic": {
            "status": "complete",
            "source_revision": 7,
            "generator_version": "schematic-generator/v1",
        }
    }
    first, _ = commit_system_model(architecture, revision=7)
    prior_id = first["artifact_manifests"]["schematic"]["artifact_revision_id"]

    architecture["components"][0]["role"] = "New canonical state"
    architecture["artifact_statuses"]["schematic"] = {
        "status": "complete",
        "source_revision": 8,
        "generator_version": "schematic-generator/v2",
    }
    second, _ = commit_system_model(architecture, revision=8)
    next_id = second["artifact_manifests"]["schematic"]["artifact_revision_id"]
    schematic_history = [
        item for item in second["artifact_revision_history"]
        if item["artifact_type"] == "schematic"
    ]

    assert next_id != prior_id
    assert second["artifact_manifests"]["schematic"]["source_revision"] == 8
    assert next(item for item in schematic_history if item["artifact_revision_id"] == prior_id)["superseded_by"] == next_id
    assert next(item for item in schematic_history if item["artifact_revision_id"] == next_id)["superseded_by"] == ""
    assert second["system_revision_id"] != first["system_revision_id"]


def test_stale_status_does_not_mint_a_new_artifact_revision():
    architecture = rover_architecture()
    architecture["artifact_statuses"] = {
        "bom": {
            "status": "complete",
            "source_revision": 7,
            "generator_version": "bom-generator/v1",
            "artifact_revision_id": "bom-a7",
        }
    }
    first, _ = commit_system_model(architecture, revision=7)
    first_id = first["artifact_manifests"]["bom"]["artifact_revision_id"]

    architecture["components"][0]["role"] = "Revision 8 change"
    architecture["artifact_statuses"]["bom"] = {
        "status": "stale",
        "source_revision": 7,
        "target_revision": 8,
        "reason": "Canonical model changed; regenerate the BOM.",
    }
    second, _ = commit_system_model(architecture, revision=8)
    bom_history = [item for item in second["artifact_revision_history"] if item["artifact_type"] == "bom"]

    assert second["artifact_manifests"]["bom"]["artifact_revision_id"] == first_id
    assert second["artifact_manifests"]["bom"]["source_revision"] == 7
    assert second["artifact_manifests"]["bom"]["status"] == "stale"
    assert [item["artifact_revision_id"] for item in bom_history].count(first_id) == 1


def test_artifact_job_hashes_exact_dependency_revisions():
    architecture = rover_architecture()
    architecture["artifact_statuses"] = {
        "bom": {
            "status": "complete",
            "source_revision": 7,
            "artifact_revision_id": "bom-a7",
        },
        "schematic": {
            "status": "complete",
            "source_revision": 7,
            "artifact_revision_id": "schematic-a7",
        },
    }
    commit_system_model(architecture, revision=7)
    architecture["components"][0]["role"] = "Revision 8 change"
    architecture["artifact_statuses"]["bom"] = {"status": "stale", "source_revision": 7}
    architecture["artifact_statuses"]["schematic"] = {"status": "stale", "source_revision": 7}
    model, _ = commit_system_model(architecture, revision=8)

    schematic_job = next(item for item in model["artifact_jobs"] if item["artifact_type"] == "schematic")
    dependencies = schematic_job["depends_on_artifact_revision_ids"]
    assert dependencies["electrical_architecture"] == model["artifact_manifests"]["electrical_architecture"]["artifact_revision_id"]
    assert dependencies["bom"] == "bom-a7"
    assert schematic_job["generation_status"] == "blocked"

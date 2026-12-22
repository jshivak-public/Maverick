from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from domain.system_model import migrate_architecture_to_system_model, project_system_map


FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "system_map_delivery_rover.json"

CANONICAL_RELATIONSHIP_TYPES = (
    "electrical_signal",
    "communication",
    "power",
    "return_path",
    "mechanical_mount",
    "thermal_interface",
    "airflow",
    "containment",
    "spatial_constraint",
    "safety_dependency",
    "software_dependency",
)


def _legacy_project_with_relationships() -> tuple[dict, dict]:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    architecture = deepcopy(fixture["architecture"])
    architecture["planning_contract"] = deepcopy(fixture["planning_contract"])
    architecture["architecture_revision"] = 7
    existing, _ = migrate_architecture_to_system_model(architecture, revision=7)
    source_id, target_id = [item["id"] for item in existing["components"][:2]]

    canonical = [
        {
            "id": f"canonical_{relationship_type}",
            "from": source_id,
            "to": target_id,
            # Deliberately conflict with the legacy field to prove that the
            # canonical first-class field is authoritative.
            "type": "depends_on",
            "relationship_type": relationship_type,
            "label": f"Canonical {relationship_type}",
            "status": "verified",
            "verification_status": "verified",
            "verified": True,
            "confidence": 0.97,
            "provenance": "test_verified",
            "evidence": [{"status": "verified", "source": "test"}],
            "source_artifact": "legacy_import",
        }
        for relationship_type in CANONICAL_RELATIONSHIP_TYPES
    ]
    aliases = [
        {
            "id": f"legacy_{legacy_type}",
            "from": source_id,
            "to": target_id,
            field: legacy_type,
            "label": f"Legacy {legacy_type}",
            "status": "verified",
            "verification_status": "verified",
            "verified": True,
            "confidence": 0.99,
            "provenance": "old_verified_project",
            "evidence": [{"status": "verified", "source": "legacy-test"}],
            "source_artifact": "legacy_import",
        }
        for legacy_type, field in (
            ("thermal_path", "type"),
            ("mechanical", "relationship_type"),
            ("ground", "kind"),
        )
    ]
    existing["relationships"] = [*canonical, *aliases]
    return architecture, existing


def test_relationship_migration_preserves_canonical_types_and_marks_aliases_unverified():
    architecture, existing = _legacy_project_with_relationships()

    model, _ = migrate_architecture_to_system_model(
        architecture,
        existing_model=existing,
        revision=8,
    )
    relationships = {item["id"]: item for item in model["relationships"]}

    for relationship_type in CANONICAL_RELATIONSHIP_TYPES:
        relationship = relationships[f"canonical_{relationship_type}"]
        assert relationship["type"] == relationship_type
        assert relationship["relationship_type"] == relationship_type
        assert relationship["status"] == "verified"
        assert relationship["verification_status"] == "verified"
        assert relationship["verified"] is True
        assert relationship["confidence"] == 0.97
        assert relationship["provenance"] == "test_verified"

    expected_aliases = {
        "thermal_path": "thermal_interface",
        "mechanical": "mechanical_mount",
        "ground": "return_path",
    }
    for legacy_type, relationship_type in expected_aliases.items():
        relationship = relationships[f"legacy_{legacy_type}"]
        assert relationship["type"] == relationship_type
        assert relationship["relationship_type"] == relationship_type
        assert relationship["migrated_from_relationship_type"] == legacy_type
        assert relationship["status"] == "migrated_unverified"
        assert relationship["verification_status"] == "unverified"
        assert relationship["evidence_status"] == "migrated_unverified"
        assert relationship["verified"] is False
        assert relationship["confidence"] <= 0.5
        assert relationship["provenance"] == "legacy_relationship_alias_migration"
        migration_evidence = [
            item for item in relationship["evidence"]
            if item.get("status") == "migrated_unverified"
        ]
        assert len(migration_evidence) == 1
        assert migration_evidence[0]["legacy_status"] == "verified"
        assert migration_evidence[0]["legacy_provenance"] == "old_verified_project"
        assert migration_evidence[0]["verified"] is False

    projected = {
        item["id"]: item
        for item in project_system_map(model)["relationships"]
    }
    for legacy_type, relationship_type in expected_aliases.items():
        relationship = projected[f"legacy_{legacy_type}"]
        assert relationship["type"] == relationship_type
        assert relationship["relationship_type"] == relationship_type
        assert relationship["evidence_status"] == "migrated_unverified"
        assert relationship["verification_status"] == "unverified"
        assert relationship["verified"] is False


def test_relationship_alias_migration_is_idempotent():
    architecture, existing = _legacy_project_with_relationships()
    first, _ = migrate_architecture_to_system_model(
        architecture,
        existing_model=existing,
        revision=8,
    )
    second, _ = migrate_architecture_to_system_model(
        architecture,
        existing_model=first,
        revision=9,
    )

    relationships = {item["id"]: item for item in second["relationships"]}
    for legacy_type in ("thermal_path", "mechanical", "ground"):
        relationship = relationships[f"legacy_{legacy_type}"]
        migration_evidence = [
            item for item in relationship["evidence"]
            if item.get("status") == "migrated_unverified"
        ]
        assert len(migration_evidence) == 1
        assert relationship["status"] == "migrated_unverified"
        assert relationship["verification_status"] == "unverified"
        assert relationship["verified"] is False


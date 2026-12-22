"""Claim-level evidence and confidence semantics for Maverick.

The evidence ledger deliberately distinguishes proposals, document-derived
claims, deterministic checks, simulations, and physical test results. A record
may only receive the authority implied by its strongest explicit verification
step; merely attaching a document or running a model does not make a claim
verified.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Iterable, Mapping

from ._utils import as_dict, as_list, clean_id, text, unique_strings

EVIDENCE_AUTHORITY_STATES = (
    "proposed",
    "document_supported",
    "deterministically_checked",
    "simulation_verified",
    "test_verified",
    "requires_confirmation",
    "conflicting_evidence",
)

EVIDENCE_STATE_RANK = {
    "conflicting_evidence": -1,
    "requires_confirmation": 0,
    "proposed": 1,
    "document_supported": 2,
    "deterministically_checked": 3,
    "simulation_verified": 4,
    "test_verified": 5,
}

_STATE_CONFIDENCE_CAP = {
    "conflicting_evidence": 0.25,
    "requires_confirmation": 0.50,
    "proposed": 0.45,
    "document_supported": 0.75,
    "deterministically_checked": 0.90,
    "simulation_verified": 0.95,
    "test_verified": 1.00,
}


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _stable_claim_id(payload: Mapping[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return f"claim_{hashlib.sha256(serialized.encode('utf-8')).hexdigest()[:20]}"


def _normalize_source(value: Any) -> dict[str, Any]:
    source = as_dict(value)
    page = source.get("page")
    try:
        page = int(page) if page not in (None, "") else None
    except (TypeError, ValueError):
        page = None
    return {
        "source_type": clean_id(source.get("source_type") or source.get("type"), "model_proposal"),
        "title": text(source.get("title") or source.get("document") or source.get("name")),
        "manufacturer": text(source.get("manufacturer")),
        "document_hash": text(source.get("document_hash") or source.get("sha256")),
        "attachment_id": text(source.get("attachment_id")),
        "url": text(source.get("url")),
        "page": page,
        "section": text(source.get("section")),
        "excerpt": text(source.get("excerpt") or source.get("quote"))[:600],
        "hardware_revision": text(source.get("hardware_revision") or source.get("revision")),
        "retrieved_at": text(source.get("retrieved_at") or source.get("uploaded_at")),
    }


def _normalize_extraction(value: Any) -> dict[str, Any]:
    extraction = as_dict(value)
    method = clean_id(extraction.get("method") or extraction.get("extraction_method"), "model_generated")
    return {
        "method": method,
        "status": clean_id(extraction.get("status"), "complete" if method else "not_recorded"),
        "model_provider": text(extraction.get("model_provider")),
        "model_deployment": text(extraction.get("model_deployment")),
        "prompt_version": text(extraction.get("prompt_version")),
        "parser_version": text(extraction.get("parser_version")),
        "extracted_at": text(extraction.get("extracted_at")),
    }


def _normalize_verification(value: Any) -> dict[str, Any]:
    verification = as_dict(value)
    normalized_value = verification.get("normalized_value")
    if normalized_value in (None, "") and verification.get("value") not in (None, ""):
        normalized_value = verification.get("value")
    return {
        "method": clean_id(verification.get("method") or verification.get("verification_method"), "not_checked"),
        "status": clean_id(verification.get("status") or verification.get("result"), "not_checked"),
        "normalized_value": deepcopy(normalized_value),
        "unit": text(verification.get("unit")),
        "tolerance": deepcopy(verification.get("tolerance")),
        "parser_version": text(verification.get("parser_version")),
        "analysis_id": text(verification.get("analysis_id")),
        "simulation_id": text(verification.get("simulation_id")),
        "test_id": text(verification.get("test_id")),
        "checked_at": text(verification.get("checked_at") or verification.get("verified_at")),
        "notes": text(verification.get("notes"))[:1000],
    }


def _normalize_restrictions(value: Any) -> list[dict[str, Any]]:
    restrictions: list[dict[str, Any]] = []
    for item in as_list(value):
        if isinstance(item, str):
            item = {"type": "scope", "value": item}
        if not isinstance(item, Mapping):
            continue
        restriction = {
            "type": clean_id(item.get("type") or item.get("kind"), "scope"),
            "value": text(item.get("value") or item.get("revision") or item.get("id")),
            "label": text(item.get("label") or item.get("description")),
        }
        if restriction["value"] or restriction["label"]:
            restrictions.append(restriction)
    return restrictions


def infer_authority_state(record: Mapping[str, Any]) -> str:
    explicit = clean_id(record.get("authority_state") or record.get("evidence_state") or record.get("state"), "")
    if explicit in EVIDENCE_AUTHORITY_STATES:
        return explicit

    conflicts = [item for item in as_list(record.get("conflicts")) if item not in (None, "", {}, [])]
    if conflicts:
        return "conflicting_evidence"

    verification = _normalize_verification(record.get("verification"))
    method = verification["method"]
    status = verification["status"]
    passed = status in {"passed", "verified", "complete", "confirmed", "valid"}
    failed = status in {"failed", "conflict", "contradicted", "invalid"}
    if failed:
        return "conflicting_evidence"
    if passed and (verification.get("test_id") or method in {"physical_test", "bench_test", "flight_test", "inspection", "measurement"}):
        return "test_verified"
    if passed and (verification.get("simulation_id") or method in {"simulation", "spice", "fea", "cfd", "digital_twin"}):
        return "simulation_verified"
    if passed and method in {"deterministic", "table_parse", "unit_normalization", "rule_engine", "calculation", "exact_match"}:
        return "deterministically_checked"

    source = _normalize_source(record.get("source"))
    source_type = source["source_type"]
    has_document_locator = bool(source.get("document_hash") or source.get("attachment_id") or source.get("url"))
    if has_document_locator and source_type in {
        "manufacturer_datasheet", "manufacturer_document", "user_supplied_document",
        "standard", "test_report", "simulation_report", "document",
    }:
        return "document_supported"

    if bool(record.get("requires_confirmation")) or as_list(record.get("unresolved_fields")):
        return "requires_confirmation"
    return "proposed"


def _confidence_label(score: float) -> str:
    if score >= 0.85:
        return "high"
    if score >= 0.60:
        return "medium"
    return "low"


def normalize_claim_evidence(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    source_record = deepcopy(dict(item))
    claim_text = text(
        source_record.get("claim")
        or source_record.get("statement")
        or source_record.get("description")
        or source_record.get("summary")
        or source_record.get("title")
    )
    source = _normalize_source(source_record.get("source") or source_record)
    extraction = _normalize_extraction(source_record.get("extraction") or source_record)
    verification = _normalize_verification(source_record.get("verification") or source_record)
    restrictions = _normalize_restrictions(source_record.get("restrictions"))
    if source.get("hardware_revision") and not any(item.get("type") == "hardware_revision" for item in restrictions):
        restrictions.append({
            "type": "hardware_revision",
            "value": source["hardware_revision"],
            "label": f"Applies to hardware revision {source['hardware_revision']}",
        })

    authority_state = infer_authority_state({
        **source_record,
        "source": source,
        "verification": verification,
    })
    raw_confidence = source_record.get("confidence")
    if isinstance(raw_confidence, Mapping):
        raw_score = raw_confidence.get("score")
        confidence_basis = text(raw_confidence.get("basis"))
    else:
        raw_score = raw_confidence
        confidence_basis = text(source_record.get("confidence_basis"))
    default_score = {
        "proposed": 0.35,
        "document_supported": 0.68,
        "deterministically_checked": 0.86,
        "simulation_verified": 0.92,
        "test_verified": 0.98,
        "requires_confirmation": 0.40,
        "conflicting_evidence": 0.15,
    }[authority_state]
    score = min(_float(raw_score, default_score), _STATE_CONFIDENCE_CAP[authority_state])

    identity_payload = {
        "claim": claim_text,
        "subject_ids": unique_strings(source_record.get("subject_ids") or source_record.get("component_ids") or source_record.get("requirement_ids")),
        "document_hash": source.get("document_hash"),
        "page": source.get("page"),
        "section": source.get("section"),
        "normalized_value": verification.get("normalized_value"),
        "unit": verification.get("unit"),
    }
    evidence_id = clean_id(
        source_record.get("id") or source_record.get("evidence_id") or source_record.get("claim_id"),
        _stable_claim_id(identity_payload) if any(identity_payload.values()) else f"claim_{index + 1}",
    )
    conflicts = []
    for conflict in as_list(source_record.get("conflicts")):
        if isinstance(conflict, Mapping):
            conflicts.append({
                "evidence_id": text(conflict.get("evidence_id") or conflict.get("id")),
                "description": text(conflict.get("description") or conflict.get("reason")),
            })
        elif text(conflict):
            conflicts.append({"evidence_id": "", "description": text(conflict)})

    return {
        **source_record,
        "id": evidence_id,
        "evidence_id": evidence_id,
        "record_type": "claim_evidence",
        "claim": claim_text or evidence_id.replace("_", " ").title(),
        "subject_ids": unique_strings(source_record.get("subject_ids") or source_record.get("component_ids")),
        "requirement_ids": unique_strings(source_record.get("requirement_ids")),
        "verification_item_ids": unique_strings(source_record.get("verification_item_ids") or source_record.get("verification_ids")),
        "artifact_revision_ids": unique_strings(source_record.get("artifact_revision_ids")),
        "applicable_system_revision_ids": unique_strings(source_record.get("applicable_system_revision_ids") or source_record.get("system_revision_ids")),
        "source": source,
        "extraction": extraction,
        "verification": verification,
        "authority_state": authority_state,
        "confidence": {
            "score": round(score, 4),
            "level": _confidence_label(score),
            "basis": confidence_basis or f"Capped by {authority_state.replace('_', ' ')} authority.",
        },
        "restrictions": restrictions,
        "conflicts": conflicts,
        "requires_confirmation": authority_state == "requires_confirmation",
        "created_at": text(source_record.get("created_at") or extraction.get("extracted_at") or verification.get("checked_at")),
        "superseded_by": text(source_record.get("superseded_by")),
    }


def normalize_evidence_collection(records: Iterable[Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    by_id: dict[str, int] = {}
    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        normalized = normalize_claim_evidence(raw, len(output))
        record_id = normalized["id"]
        if record_id in by_id:
            output[by_id[record_id]] = normalized
        else:
            by_id[record_id] = len(output)
            output.append(normalized)
    return output


def _claim_from_reference(
    *,
    claim: str,
    subject_id: str,
    material: Mapping[str, Any],
    evidence: Mapping[str, Any],
    reference: Mapping[str, Any] | None,
    normalized_value: Any = None,
    unit: str = "",
    section: str = "",
) -> dict[str, Any]:
    documentation = as_dict(material.get("documentation"))
    reference = as_dict(reference)
    extraction_method = text(evidence.get("extraction_method")) or "document_extract"
    deterministic = "deterministic" in extraction_method or normalized_value not in (None, "")
    return normalize_claim_evidence({
        "claim": claim,
        "subject_ids": [subject_id] if subject_id else [],
        "source": {
            "source_type": "manufacturer_datasheet",
            "title": text(reference.get("document") or documentation.get("mpn") or material.get("name") or "Datasheet"),
            "manufacturer": text(documentation.get("manufacturer") or material.get("manufacturer")),
            "document_hash": text(evidence.get("document_hash")),
            "url": text(reference.get("url") or documentation.get("datasheet_url")),
            "page": reference.get("page"),
            "section": text(reference.get("section") or section),
            "excerpt": text(reference.get("quote")),
            "hardware_revision": text(material.get("hardware_revision") or material.get("revision")),
        },
        "extraction": {
            "method": "model_extracted" if "+llm" in extraction_method else "deterministic_pdf",
            "status": "complete",
            "parser_version": "evidence-contract-v2",
            "extracted_at": text(evidence.get("extracted_at")),
        },
        "verification": {
            "method": "table_parse" if deterministic else "not_checked",
            "status": "passed" if deterministic else "not_checked",
            "normalized_value": normalized_value,
            "unit": unit,
            "parser_version": "evidence-contract-v2",
            "checked_at": text(evidence.get("extracted_at")),
        },
        "restrictions": ([{
            "type": "hardware_revision",
            "value": text(material.get("hardware_revision") or material.get("revision")),
        }] if text(material.get("hardware_revision") or material.get("revision")) else []),
    })


def claims_from_materials(materials: Iterable[Any]) -> list[dict[str, Any]]:
    """Project parsed datasheet facts into claim-level evidence records."""
    claims: list[dict[str, Any]] = []
    for material in materials:
        if not isinstance(material, Mapping):
            continue
        evidence = as_dict(material.get("evidence"))
        if not evidence:
            continue
        subject_id = text(material.get("id") or material.get("part_id"))
        references = [item for item in as_list(evidence.get("source_references")) if isinstance(item, Mapping)]

        for index, supply in enumerate(as_list(evidence.get("supply_ranges"))):
            if not isinstance(supply, Mapping):
                continue
            minimum = supply.get("minimum_v")
            maximum = supply.get("maximum_v")
            if minimum in (None, "") or maximum in (None, ""):
                continue
            reference = next((item for item in references if item.get("page") == supply.get("page")), None) or (references[index] if index < len(references) else None)
            claims.append(_claim_from_reference(
                claim=f"{text(material.get('name') or material.get('exact_part') or subject_id)} supply supports {minimum} V to {maximum} V input",
                subject_id=subject_id,
                material=material,
                evidence=evidence,
                reference=reference,
                normalized_value={"minimum": minimum, "maximum": maximum},
                unit="V",
                section="Electrical characteristics",
            ))

        for pin in as_list(evidence.get("pinout")):
            if not isinstance(pin, Mapping) or not text(pin.get("name")):
                continue
            claims.append(_claim_from_reference(
                claim=f"{text(material.get('name') or material.get('exact_part') or subject_id)} pin {text(pin.get('number'))} is {text(pin.get('name'))}",
                subject_id=subject_id,
                material=material,
                evidence=evidence,
                reference={
                    "document": "Datasheet",
                    "url": as_dict(material.get("documentation")).get("datasheet_url"),
                    "page": pin.get("page"),
                    "section": "Pinout",
                    "quote": pin.get("description"),
                },
                normalized_value=text(pin.get("name")),
                section="Pinout",
            ))

        for support in as_list(evidence.get("required_support")):
            if not isinstance(support, Mapping) or not text(support.get("statement")):
                continue
            claims.append(_claim_from_reference(
                claim=text(support.get("statement")),
                subject_id=subject_id,
                material=material,
                evidence=evidence,
                reference={
                    "document": "Datasheet",
                    "url": as_dict(material.get("documentation")).get("datasheet_url"),
                    "page": support.get("page"),
                    "section": "Required support circuitry",
                    "quote": support.get("statement"),
                },
                section="Required support circuitry",
            ))
    return normalize_evidence_collection(claims)


def evidence_summary(records: Iterable[Any]) -> dict[str, Any]:
    normalized = normalize_evidence_collection(records)
    counts = {state: 0 for state in EVIDENCE_AUTHORITY_STATES}
    confidence = {"high": 0, "medium": 0, "low": 0}
    for record in normalized:
        counts[record["authority_state"]] += 1
        confidence[as_dict(record.get("confidence")).get("level", "low")] += 1
    unresolved = counts["requires_confirmation"] + counts["conflicting_evidence"] + counts["proposed"]
    return {
        "total": len(normalized),
        "counts": counts,
        "confidence": confidence,
        "unresolved": unresolved,
        "highest_authority": max(
            (record.get("authority_state") for record in normalized),
            key=lambda state: EVIDENCE_STATE_RANK.get(str(state), -99),
            default="proposed",
        ),
    }


__all__ = [
    "EVIDENCE_AUTHORITY_STATES",
    "EVIDENCE_STATE_RANK",
    "infer_authority_state",
    "normalize_claim_evidence",
    "normalize_evidence_collection",
    "claims_from_materials",
    "evidence_summary",
]

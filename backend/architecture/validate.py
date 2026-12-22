"""Deterministic architecture issue classification and aggregation.

The LLM may provide evidence, but it does not decide whether the generated graph
is structurally broken. This module accepts legacy warning strings and structured
issue dictionaries, normalizes them, deduplicates root causes, and projects the
four public severity buckets.
"""

import re

from .normalize import (
    is_external_item,
    is_optional_item,
    normalize_selected_status,
    requires_exact_bom_identity,
)
from .schema import (
    ELECTRONIC_ISSUE_BUCKETS,
    ISSUE_BUCKETS,
    ISSUE_SEVERITIES,
    ISSUE_SEVERITY_ALIASES,
)

REVIEW_ONLY_TERMS = (
    "exact pad name",
    "exact pad names",
    "pad name inferred",
    "pad names inferred",
    "needs_datasheet",
    "needs datasheet",
    "datasheet",
    "may need verification",
    "must be verified",
    "requires verification",
    "needs verification",
    "verify",
    "confirm",
    "check",
    "lookup",
    "exact pad",
    "pad names",
    "silkscreen",
    "exact purchased unit",
    "exact current draw unknown",
    "exact pin name inferred",
    "generated text contains unresolved uncertainty",
    "uncertainty",
    "uncertain",
    "unverified",
    "verification_status unverified",
    "verification_status uncertain",
    "sbus inversion",
    "interface mode uncertainty",
    "current rating",
    "bec current",
    "bec rating",
    "bec current",
    "bec current rating",
    "vtx voltage range",
    "vtx input voltage",
    "vtx supply voltage",
    "current budget",
    "combined current",
    "current draw",
    "motor direction",
    "rotation direction",
    "before flying",
    "before soldering",
    "before use",
    "firmware",
    "configure",
    "configuration",
    "calibration",
    "bench test",
    "test before",
)

STRUCTURAL_TERMS = (
    "schema invalid",
    "truncated",
    "incomplete generation",
    "connection references missing component",
    "missing edge endpoint after cleanup",
    "visible important live node isolated after cleanup",
    "important component is isolated",
    "power source missing",
    "missing source path after cleanup",
    "power path missing",
    "driver power missing",
    "driver input/control missing",
    "driver output missing",
    "load driver path missing",
    "missing driver/load path after cleanup",
    "mechanical path missing",
    "control path missing",
    "functional input/source missing",
    "connector/adapter/interface missing",
    "conversion/driver/processing stage missing",
    "requested output/load missing",
    "requested output/load is isolated",
    "support part used as active path",
    "external tool placement error",
    "power and data/control appear merged",
    "polarity mismatch",
    "voltage mismatch",
    "explicit incompatible",
    "cannot connect",
    "missing endpoint",
    "missing edge endpoint",
    "isolated important node",
    "missing power path",
    "missing driver path",
    "invalid self-loop",
    "unresolved selected bom alternative",
    "unresolved bom choice",
)

ADVISORY_TERMS = (
    "optional ventilation",
    "optional grill",
    "optional grille",
    "acoustic tuning",
    "emi layout",
    "emi-layout",
    "best practice",
    "optimization",
    "upgrade path",
    "higher-current regulator for increased performance",
)

INFORMATIONAL_TERMS = (
    "external/user-supplied",
    "external user-supplied",
    "user-supplied equipment",
    "user-owned equipment",
    "optional add-on",
    "optional addon",
    "assumption:",
    "general note",
    "only during bring-up/testing",
    "omitted from live operating graph",
    "bring-up/testing tool",
    "external bench tool",
)

_GENERIC_UNCERTAINTY_PHRASES = (
    "generated text contains unresolved uncertainty",
    "unresolved uncertainty or verification language",
    "generic uncertainty",
)

_SEVERITY_PRIORITY = {
    "informational": 0,
    "advisory": 1,
    "build_time_test": 2,
    "verification": 2,
    "structural_blocker": 3,
}


def is_review_only_issue(issue):
    text = str(issue or "").lower().strip()
    if not text:
        return False

    has_review = any(term in text for term in REVIEW_ONLY_TERMS)
    has_structural = any(term in text for term in STRUCTURAL_TERMS)

    # Review wording wins unless the issue is a true graph/schema/path failure.
    return has_review and not has_structural


def _clean_token(value, default=""):
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return text or default


def _message(issue):
    if isinstance(issue, dict):
        return str(
            issue.get("message")
            or issue.get("problem")
            or issue.get("reason")
            or issue.get("title")
            or ""
        ).strip()
    return str(issue or "").strip()


def _explicit_severity(issue):
    if not isinstance(issue, dict):
        return ""
    if issue.get("blocking") is True or issue.get("blocks_buildability") is True:
        return "structural_blocker"
    raw = _clean_token(issue.get("severity") or issue.get("level") or issue.get("bucket"))
    if raw in ISSUE_SEVERITIES:
        return raw
    if raw in ISSUE_SEVERITY_ALIASES:
        return ISSUE_SEVERITY_ALIASES[raw]
    category = _clean_token(issue.get("category"))
    if category in {"verification", "datasheet", "compatibility"}:
        return "verification"
    if category in {"advisory", "optimization", "best_practice"}:
        return "advisory"
    if category in {"informational", "assumption", "external", "optional"}:
        return "informational"
    return ""


def classify_issue_severity(issue):
    """Return one of the four public severities for a string or issue object."""
    explicit = _explicit_severity(issue)
    if explicit:
        return explicit
    text = _message(issue).lower()
    if any(term in text for term in STRUCTURAL_TERMS):
        return "structural_blocker"
    if any(term in text for term in INFORMATIONAL_TERMS):
        return "informational"
    if any(term in text for term in ADVISORY_TERMS) or "optional" in text:
        return "advisory"
    # Any unresolved legacy warning that reaches this boundary is conservatively
    # a verification item. Mere prose containing "may" or "check" is not an issue
    # until a caller has evidence and deliberately passes it here.
    return "verification"


def _infer_required_fields(message):
    text = str(message or "").lower()
    fields = []
    if "impedance" in text or "ohm" in text or "ω" in text:
        fields.append("minimum_load_ohms")
    if "continuous output" in text or "continuous power" in text:
        fields.append("continuous_output_w")
    if "peak current" in text or "inrush" in text or "stall current" in text:
        fields.append("peak_current_a")
    if "current" in text or "amp" in text or "power budget" in text:
        fields.append("continuous_current_a")
    if "voltage" in text or "supply rail" in text:
        fields.append("input_voltage_v")
    if "pin" in text or "pad name" in text or "pinout" in text:
        fields.append("pinout")
    if "protocol" in text or "interface" in text or "can " in text or "usb" in text:
        fields.append("interface_compatibility")
    if any(term in text for term in ("mount", "clearance", "enclosure volume", "mechanical")):
        fields.append("mechanical_fit")
    return list(dict.fromkeys(fields))


def _subject_from_message(message):
    text = str(message or "").strip()
    prefix = re.split(r"\s+-\s+|:\s+", text, maxsplit=1)[0].strip()
    if 1 <= len(prefix.split()) <= 8 and not any(term in prefix.lower() for term in (
        "generated text", "validation requirement", "unresolved bom", "architecture",
    )):
        return _clean_token(prefix, "architecture")
    return "architecture"


def normalize_issue(issue, default_severity=None):
    """Normalize a legacy string or structured issue into the public schema."""
    source = dict(issue) if isinstance(issue, dict) else {}
    message = _message(issue)
    severity = default_severity or classify_issue_severity(issue)
    severity = ISSUE_SEVERITY_ALIASES.get(_clean_token(severity), severity)
    if severity not in ISSUE_SEVERITIES:
        severity = "verification"
    subject_type = str(source.get("subject_type") or source.get("affected_type") or "architecture").strip() or "architecture"
    subject_id = str(
        source.get("subject_id")
        or source.get("affected_id")
        or source.get("affected")
        or _subject_from_message(message)
    ).strip() or "architecture"
    category = _clean_token(source.get("category"), "model_quality")
    required_fields = source.get("required_fields") or []
    if isinstance(required_fields, str):
        required_fields = [required_fields]
    required_fields = [str(field).strip() for field in required_fields if str(field or "").strip()]
    if not required_fields:
        required_fields = _infer_required_fields(message)
    issue_id = _clean_token(source.get("id") or source.get("code"))
    if not issue_id:
        issue_id = _clean_token(f"{category}_{subject_id}", "architecture_issue")
    evidence = source.get("evidence") or []
    if not isinstance(evidence, list):
        evidence = [evidence]
    normalized = {
        "id": issue_id,
        "severity": severity,
        "category": category,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "message": message,
        "required_fields": list(dict.fromkeys(required_fields)),
        "evidence": [entry for entry in evidence if entry not in (None, "")],
        "blocking": severity == "structural_blocker",
    }
    for key in (
        "suggested_resolution", "why_it_matters", "source", "confidence", "priority",
        "rule_id", "code", "repairability", "repair_strategy",
        "repair_promoted_from", "repair_promotion_reason",
        "resolver_registered", "resolver_name", "resolver_fallback_tier",
        "safe_for_automatic_execution", "requires_external_evidence",
        "requires_user_confirmation", "affected_scope", "resolver_execution_path",
        "resolution_contract_error", "declared_repairability",
        "affected_ids", "component_ids",
        "interface_ids", "connection_ids", "net_ids", "buildability_impact",
        "root_cause_id", "root_cause_family", "repair_group_title",
        "related_issue_count", "suppressed_derivative_count",
        "is_root_cause_representative",
    ):
        if source.get(key) not in (None, ""):
            normalized[key] = source[key]
    if normalized.get("blocking"):
        # Detection stays validator-owned, while the canonical blocker resolver
        # registry owns whether an automatic repair path actually exists.  The
        # lazy import keeps validate.py usable by the registry without creating
        # an import cycle through the electronic rule modules.
        from .blocker_resolvers import canonicalize_structural_finding

        normalized = canonicalize_structural_finding(normalized)
    return normalized


def make_issue(
    issue_id,
    severity,
    category,
    subject_type,
    subject_id,
    message,
    required_fields=None,
    evidence=None,
    **extra,
):
    return normalize_issue({
        "id": issue_id,
        "severity": severity,
        "category": category,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "message": message,
        "required_fields": required_fields or [],
        "evidence": evidence or [],
        **extra,
    })


def _normalized_message_key(message):
    text = str(message or "").lower()
    text = re.sub(r"\b\d+(?:\.\d+)?\b", "#", text)
    text = re.sub(r"[^a-z#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def issue_dedup_key(issue):
    """Key by canonical root identity before falling back to wording.

    Global architecture invariants can enter the report through both the typed
    engine and the auditor projection with slightly different labels or
    required-field lists. They are still one root cause and must render once.
    """
    normalized = normalize_issue(issue)
    rule_id = _clean_token(
        normalized.get("rule_id") or normalized.get("code") or normalized.get("id"),
        "",
    )
    if rule_id in {"power no source", "power_no_source", "power.no_source"}:
        return ("architecture_root", "architecture", "power_path", ("operating_source",), "")
    fields = tuple(sorted(_clean_token(field) for field in normalized["required_fields"] if field))
    fallback = "" if fields else _normalized_message_key(normalized["message"])
    return (
        _clean_token(normalized["subject_type"], "architecture"),
        _clean_token(normalized["subject_id"], "architecture"),
        _clean_token(normalized["category"], "model_quality"),
        fields,
        fallback,
    )


def _is_generic_uncertainty(issue):
    text = f"{issue.get('id', '')} {issue.get('message', '')}".lower()
    return any(phrase in text for phrase in _GENERIC_UNCERTAINTY_PHRASES)


def _precision_score(issue):
    score = 3 if issue.get("required_fields") else 0
    score += 2 if issue.get("evidence") else 0
    score += 0 if _is_generic_uncertainty(issue) else 4
    score += min(len(str(issue.get("message") or "")) // 80, 2)
    return score


def _as_issue_list(issues):
    if issues is None:
        return []
    if isinstance(issues, (str, dict)):
        return [issues]
    return list(issues)


def _unique_evidence(values):
    unique = []
    for value in values:
        if value in (None, ""):
            continue
        if not any(value == existing for existing in unique):
            unique.append(value)
    return unique


def deduplicate_issues(issues):
    """Collapse duplicate root causes without merging unrelated constraints."""
    normalized = [normalize_issue(issue) for issue in _as_issue_list(issues) if _message(issue)]
    precise_subjects = {
        (_clean_token(item["subject_type"]), _clean_token(item["subject_id"]))
        for item in normalized
        if item["severity"] in {"structural_blocker", "verification"}
        and not _is_generic_uncertainty(item)
    }
    normalized = [
        item for item in normalized
        if not (
            _is_generic_uncertainty(item)
            and (_clean_token(item["subject_type"]), _clean_token(item["subject_id"])) in precise_subjects
        )
    ]
    by_key = {}
    order = []
    for item in normalized:
        key = issue_dedup_key(item)
        if key not in by_key:
            by_key[key] = item
            order.append(key)
            continue
        current = by_key[key]
        current_rank = (_SEVERITY_PRIORITY[current["severity"]], _precision_score(current))
        incoming_rank = (_SEVERITY_PRIORITY[item["severity"]], _precision_score(item))
        preferred, other = (item, current) if incoming_rank > current_rank else (current, item)
        preferred = dict(preferred)
        preferred["required_fields"] = list(dict.fromkeys(
            list(preferred.get("required_fields") or []) + list(other.get("required_fields") or [])
        ))
        preferred["evidence"] = _unique_evidence(
            list(preferred.get("evidence") or []) + list(other.get("evidence") or [])
        )
        preferred["blocking"] = preferred["severity"] == "structural_blocker"
        by_key[key] = preferred
    return [by_key[key] for key in order]



_PROTOCOL_ROOT_RULE_PREFIXES = {
    "I2C": "i2c_bundle",
    "SPI": "spi_bundle",
    "UART": "uart_bundle",
    "CAN": "can_bundle",
    "RS485": "rs485_bundle",
}


def _issue_rule_id(issue):
    return str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "").upper()


def _empty_available_source_evidence(issue):
    for entry in issue.get("evidence") or []:
        if isinstance(entry, dict) and "available_source_ids" in entry:
            return not bool(entry.get("available_source_ids"))
    return False


def _root_cause_key(issue, *, no_source_present=False):
    """Return a stable product-agnostic repair transaction key.

    Findings remain individually inspectable, but the UI and repair planner can
    reason in atomic root causes instead of treating every missing conductor as
    an independent design failure.
    """
    rule_id = _issue_rule_id(issue)
    subject_id = _clean_token(issue.get("subject_id"), "architecture")
    severity = issue.get("severity") or "verification"
    explicit_root = _clean_token(issue.get("root_cause_id"), "")
    if explicit_root:
        return severity, explicit_root.removeprefix("root_")

    if rule_id == "POWER.NO_SOURCE":
        return severity, "power_operating_source_missing"
    if (
        no_source_present
        and rule_id in {"POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}
        and _empty_available_source_evidence(issue)
    ):
        return severity, "power_operating_source_missing"
    if rule_id in {
        "GRAPH.ISOLATED_LIVE_COMPONENT",
        "POWER.MISSING_POSITIVE",
        "POWER.MISSING_RETURN",
        "POWER.SOURCE_REFERENCE_MISMATCH",
    }:
        return severity, f"component_integration_{subject_id}"
    if rule_id == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH":
        return severity, f"actuator_driver_contract_{subject_id}"
    if rule_id.startswith("DRIVER.MISSING_"):
        return severity, f"driver_integration_{subject_id}"
    for prefix, family in _PROTOCOL_ROOT_RULE_PREFIXES.items():
        if rule_id.startswith(prefix + ".MISSING_"):
            return severity, f"{family}_{subject_id}"
    if rule_id.startswith("GRAPH.INVALID_INTERFACE") or "COMPATIBILITY" in rule_id:
        connection_ids = issue.get("connection_ids") or []
        connection_key = _clean_token(connection_ids[0], "") if connection_ids else ""
        return severity, f"interface_compatibility_{connection_key or subject_id}"
    return severity, f"{_clean_token(rule_id, 'issue')}_{subject_id}"


def group_issue_root_causes(issues):
    """Annotate issues and return canonical root-cause repair groups."""
    normalized = [dict(issue) for issue in issues]
    no_source_present = any(_issue_rule_id(issue) == "POWER.NO_SOURCE" for issue in normalized)
    grouped = {}
    order = []
    for issue in normalized:
        severity, key = _root_cause_key(issue, no_source_present=no_source_present)
        group_id = f"root_{key}"
        if group_id not in grouped:
            grouped[group_id] = {
                "id": group_id,
                "severity": severity,
                "issue_ids": [],
                "rule_ids": [],
                "subject_ids": [],
                "issues": [],
            }
            order.append(group_id)
        group = grouped[group_id]
        group["issues"].append(issue)
        issue_id = str(issue.get("id") or issue.get("rule_id") or "")
        if issue_id and issue_id not in group["issue_ids"]:
            group["issue_ids"].append(issue_id)
        rule_id = _issue_rule_id(issue)
        if rule_id and rule_id not in group["rule_ids"]:
            group["rule_ids"].append(rule_id)
        subject_id = str(issue.get("subject_id") or "architecture")
        if subject_id and subject_id not in group["subject_ids"]:
            group["subject_ids"].append(subject_id)

    groups = []
    annotated = []
    for group_id in order:
        group = grouped[group_id]
        issues_in_group = group.pop("issues")
        def representative_rank(item):
            rule = _issue_rule_id(item)
            return (
                0 if rule == "POWER.NO_SOURCE" else
                1 if rule == "GRAPH.ISOLATED_LIVE_COMPONENT" else
                2 if rule.endswith("MISSING_POSITIVE") else
                3 if rule.endswith("MISSING_RETURN") else 4,
                str(item.get("subject_id") or ""),
            )
        representative = sorted(issues_in_group, key=representative_rank)[0]
        related_count = sum(
            max(1, int(item.get("related_issue_count") or 1))
            for item in issues_in_group
        )
        group.update({
            "representative_issue_id": str(representative.get("id") or representative.get("rule_id") or ""),
            "title": str(
                representative.get("repair_group_title")
                or representative.get("message")
                or representative.get("rule_id")
                or "Architecture root cause"
            ),
            "summary": str(representative.get("suggested_resolution") or representative.get("message") or ""),
            "related_issue_count": related_count,
            "issue_count": len(issues_in_group),
        })
        groups.append(group)
        for item in issues_in_group:
            annotated_item = dict(item)
            annotated_item.update({
                "root_cause_id": group_id,
                "root_cause_rule_ids": list(group["rule_ids"]),
                "root_cause_subject_ids": list(group["subject_ids"]),
                "root_cause_issue_count": len(issues_in_group),
                "related_issue_count": related_count,
                "is_root_cause_representative": (
                    str(item.get("id") or item.get("rule_id") or "") == group["representative_issue_id"]
                ),
            })
            annotated.append(annotated_item)
    return annotated, groups

def status_for_issues(issues):
    normalized = deduplicate_issues(issues)
    if any(issue["severity"] == "structural_blocker" for issue in normalized):
        return "needs_structural_fix"
    if any(issue["severity"] == "verification" for issue in normalized):
        return "needs_verification"
    if any(issue["severity"] == "build_time_test" for issue in normalized):
        return "ready_for_build_checks"
    return "buildable_draft"


def build_validation_report(issues, include_build_time_bucket=False):
    """Project issues into the exact public buckets and final status."""
    normalized = deduplicate_issues(issues)
    normalized, root_cause_groups = group_issue_root_causes(normalized)
    # Engine rule identifiers are a public contract.  Generic issue
    # normalization slugifies ``id`` for legacy strings, so restore the exact
    # dotted identifier when a validator supplied ``rule_id`` explicitly.
    for issue in normalized:
        if issue.get("rule_id"):
            issue["id"] = issue["rule_id"]
            issue["code"] = issue["rule_id"]
    buckets = ELECTRONIC_ISSUE_BUCKETS if include_build_time_bucket else ISSUE_BUCKETS
    # A build-time bucket is also included automatically when one is present so
    # callers never lose a physical check merely because they used the legacy
    # function signature.
    if not include_build_time_bucket and any(
        issue["severity"] == "build_time_test" for issue in normalized
    ):
        buckets = ELECTRONIC_ISSUE_BUCKETS
    report = {bucket: [] for bucket in buckets.values()}
    for issue in normalized:
        bucket = ELECTRONIC_ISSUE_BUCKETS[issue["severity"]]
        report.setdefault(bucket, []).append(issue)
    report["status"] = status_for_issues(normalized)
    report["issue_counts"] = {bucket: len(report[bucket]) for bucket in buckets.values()}
    report["root_cause_groups"] = root_cause_groups
    report["root_cause_counts"] = {
        bucket: sum(1 for group in root_cause_groups if group.get("severity") == severity)
        for severity, bucket in ELECTRONIC_ISSUE_BUCKETS.items()
        if bucket in report
    }
    report["issues"] = normalized
    return report


def build_electronic_validation_report(issues):
    """Return the complete five-bucket electronic design-gate report."""
    return build_validation_report(issues, include_build_time_bucket=True)


def legacy_review_warning(issue):
    """Backward-compatible warning object derived from a structured issue."""
    item = normalize_issue(issue)
    return {
        "code": item["id"].upper(),
        "severity": "blocker" if item["blocking"] else "warning",
        "category": item["category"],
        "affected_type": item["subject_type"],
        "affected": item["subject_id"],
        "affected_ids": [item["subject_id"]] if item["subject_id"] != "architecture" else [],
        "problem": item["message"],
        "suggested_resolution": item.get("suggested_resolution") or "Verify the required fields and update the architecture evidence.",
        "repairability": "true_blocker" if item["blocking"] else "needs_lookup",
        "blocks_buildability": item["blocking"],
        "required_fields": item["required_fields"],
        "evidence": item["evidence"],
    }


def _uncertainty_entry_issue(item, entry, subject_type):
    subject_id = str(item.get("id") or item.get("name") or item.get("label") or subject_type)
    if isinstance(entry, dict):
        field = str(entry.get("field") or "compatibility_evidence")
        message = str(entry.get("issue") or entry.get("message") or entry.get("reason") or "Unresolved structured verification item.")
        evidence = entry.get("evidence")
    else:
        field = "compatibility_evidence"
        message = str(entry)
        evidence = None
    return make_issue(
        f"{subject_id}_{field}_verification",
        "verification",
        "external_compatibility" if is_external_item(item) else "component_verification",
        subject_type,
        subject_id,
        message,
        required_fields=[field],
        evidence=[evidence] if evidence else [],
    )


def collect_uncertainty_issues(architecture):
    """Prefer structured uncertainty; use one high-signal text fallback per item."""
    issues = []
    for collection_name, subject_type in (("materials", "material"), ("components", "component")):
        for item in architecture.get(collection_name) or []:
            if is_optional_item(item):
                continue
            entries = [entry for entry in (item.get("uncertainty") or []) if entry]
            if entries:
                issues.extend(_uncertainty_entry_issue(item, entry, subject_type) for entry in entries)
                continue
            status = _clean_token(item.get("verification_status"))
            explicit_fields = [
                field for field in (item.get("verification_required_fields") or [])
                if str(field or "").strip()
            ]
            if status in {"uncertain", "needs_datasheet"} or (status == "unverified" and explicit_fields):
                subject_id = str(item.get("id") or item.get("name") or item.get("label") or subject_type)
                issues.append(make_issue(
                    f"{subject_id}_verification_status",
                    "verification",
                    "component_verification",
                    subject_type,
                    subject_id,
                    f"Confirm the unresolved ratings or interface constraints for {item.get('name') or item.get('label') or subject_id}.",
                    required_fields=explicit_fields or ["compatibility_evidence"],
                    evidence=[{"verification_status": status}],
                ))
                continue
            # Free text is a last resort and deliberately ignores weak modal words
            # such as may/check/verify. One fallback per subject prevents spam.
            fallback_text = " ".join(str(item.get(key) or "") for key in ("notes", "description", "role"))
            if re.search(r"\b(?:unknown|uncertain|tbd|needs[ _-]?datasheet|datasheet required)\b", fallback_text, flags=re.IGNORECASE):
                subject_id = str(item.get("id") or item.get("name") or item.get("label") or subject_type)
                issues.append(make_issue(
                    f"{subject_id}_free_text_uncertainty",
                    "verification",
                    "component_verification",
                    subject_type,
                    subject_id,
                    f"Resolve the documented uncertainty for {item.get('name') or item.get('label') or subject_id}.",
                    required_fields=["compatibility_evidence"],
                    evidence=[fallback_text[:240]],
                ))
    return deduplicate_issues(issues)


def validate_bom_semantics(architecture):
    """Apply external/optional/exact-selection semantics to BOM materials."""
    issues = []
    for material in architecture.get("materials") or []:
        subject_id = str(material.get("id") or material.get("name") or "material")
        alternatives = [entry for entry in (material.get("alternatives") or []) if str(entry or "").strip()]
        selection_text = str(material.get("exact_part") or material.get("name") or "")
        if not alternatives and re.search(r"\b(?:or|either|choose)\b", selection_text, flags=re.IGNORECASE):
            alternatives = [part.strip() for part in re.split(r"\s+or\s+|\s*/\s*", selection_text, flags=re.IGNORECASE) if part.strip()]
        status = normalize_selected_status(material.get("selected_status"), material, alternatives)
        if status == "external":
            issues.append(make_issue(
                "external_user_supplied", "informational", "external", "material", subject_id,
                f"{material.get('name') or subject_id} is external/user-supplied equipment.",
            ))
            continue
        if status == "optional" or is_optional_item(material):
            issues.append(make_issue(
                "optional_add_on", "informational", "optional", "material", subject_id,
                f"{material.get('name') or subject_id} is an optional add-on.",
            ))
            continue
        if alternatives and material.get("required", True):
            issues.append(make_issue(
                "unresolved_selected_bom_alternative", "structural_blocker", "bom_selection",
                "material", subject_id,
                f"Select one exact {material.get('name') or subject_id} required for operation; mutually exclusive BOM alternatives remain unresolved.",
                required_fields=["exact_part"], evidence=alternatives,
            ))
            continue
        if requires_exact_bom_identity(material) and not str(material.get("exact_part") or "").strip():
            issues.append(make_issue(
                "selected_bom_identity_missing", "verification", "bom_selection", "material", subject_id,
                f"Confirm one exact selected part for {material.get('name') or subject_id}; compatibility depends on its electrical or mechanical identity.",
                required_fields=["exact_part"],
            ))
    return deduplicate_issues(issues)


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _nested(mapping, *path):
    value = mapping or {}
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _first_number(item, paths):
    for path in paths:
        value = _nested(item, *path) if isinstance(path, tuple) else item.get(path)
        parsed = _number(value)
        if parsed is not None:
            return parsed
    return None


def _quantity(item):
    value = _number((item or {}).get("active_quantity") or (item or {}).get("quantity") or 1)
    return max(value or 1, 1)


def _current_from_text(item):
    text = " ".join(str((item or {}).get(key) or "") for key in (
        "name", "label", "exact_part", "notes", "description", "role",
    ))
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*(ma|a)\b", text, flags=re.IGNORECASE)
    if not match:
        return None
    value = float(match.group(1))
    return value / 1000 if match.group(2).lower() == "ma" else value


def _regulator_rating(regulator, peak=False):
    if peak:
        paths = (
            "peak_rating_a", "peak_current_a",
            ("normalized_specs", "power", "current", "peak_a"),
        )
    else:
        paths = (
            "continuous_rating_a", "continuous_current_a", "rated_current_a",
            "output_current_a", "regulator_current_a",
            ("normalized_specs", "power", "current", "continuous_a"),
            ("specs", "regulator_current_a"), ("specs", "current_a"),
        )
    return _first_number(regulator or {}, paths) or (None if peak else _current_from_text(regulator))


def _load_current(load):
    known = _first_number(load, (
        "known_current_a", "continuous_current_a", "load_current_a", "current_a",
    ))
    estimated = _first_number(load, ("estimated_current_a", "typical_current_a"))
    peak = _first_number(load, (
        "peak_current_a", "inrush_current_a", "stall_current_a",
        ("normalized_specs", "power", "current", "peak_a"),
    ))
    structured = _first_number(load, (("normalized_specs", "power", "current", "continuous_a"),))
    if known is None and estimated is None and structured is not None:
        if _clean_token(load.get("verification_status")) == "verified":
            known = structured
        else:
            estimated = structured
    if known is None and estimated is None:
        parsed = _current_from_text(load)
        if parsed is not None:
            estimated = parsed
    quantity = _quantity(load)
    return {
        "known_a": known * quantity if known is not None else None,
        "estimated_a": estimated * quantity if estimated is not None else None,
        "peak_a": peak * quantity if peak is not None else None,
    }


def _load_is_high_current(load):
    text = " ".join(str((load or {}).get(key) or "") for key in (
        "name", "label", "type", "category", "role", "notes",
    )).lower()
    return (
        _clean_token((load or {}).get("load_class")) == "high_current"
        or bool(re.search(r"\b(?:high[- ]current|motor|heater|solenoid|esc|propulsion|compressor|pump)\b", text))
    )


def calculate_power_budget(regulator, loads, safety_margin=0.2):
    """Return an evidence summary without deciding risk from component count."""
    load_rows = []
    known_total = estimated_total = peak_total = 0.0
    unknown_ids = []
    high_current_ids = []
    for load in loads or []:
        row = _load_current(load or {})
        subject_id = str((load or {}).get("id") or (load or {}).get("name") or (load or {}).get("label") or "load")
        row["id"] = subject_id
        load_rows.append(row)
        if row["known_a"] is not None:
            known_total += row["known_a"]
        elif row["estimated_a"] is not None:
            estimated_total += row["estimated_a"]
        else:
            unknown_ids.append(subject_id)
        if row["peak_a"] is not None:
            peak_total += row["peak_a"]
        if _load_is_high_current(load):
            high_current_ids.append(subject_id)
    continuous_rating = _regulator_rating(regulator, peak=False)
    peak_rating = _regulator_rating(regulator, peak=True)
    margin = min(max(float(safety_margin), 0.0), 0.9)
    return {
        "regulator_id": str((regulator or {}).get("id") or (regulator or {}).get("name") or "regulator"),
        "known_load_a": round(known_total, 6),
        "estimated_load_a": round(estimated_total, 6),
        "combined_known_estimated_a": round(known_total + estimated_total, 6),
        "known_peak_a": round(peak_total, 6),
        "unknown_load_ids": unknown_ids,
        "high_current_load_ids": high_current_ids,
        "continuous_rating_a": continuous_rating,
        "peak_rating_a": peak_rating,
        "safety_margin": margin,
        "safe_continuous_budget_a": continuous_rating * (1 - margin) if continuous_rating is not None else None,
        "loads": load_rows,
    }


def evaluate_power_budget(regulator, loads, safety_margin=0.2):
    """Create evidence-based regulator issues; never warn from board count alone."""
    budget = calculate_power_budget(regulator, loads, safety_margin=safety_margin)
    regulator_id = budget["regulator_id"]
    evidence = [budget]
    issues = []
    rating = budget["continuous_rating_a"]
    known = budget["known_load_a"]
    estimated = budget["combined_known_estimated_a"]
    if rating is None and (loads or []):
        load_description = "connected high-current load budget" if budget["high_current_load_ids"] else "connected load budget"
        issues.append(make_issue(
            "regulator_continuous_rating_unknown", "verification", "power_budget",
            "component", regulator_id,
            f"Confirm the continuous output-current rating for {regulator_id} against the {load_description}.",
            required_fields=["continuous_rating_a", "load_current_a"], evidence=evidence,
        ))
    elif known > rating:
        issues.append(make_issue(
            "regulator_known_load_exceeds_rating", "structural_blocker", "power_budget",
            "component", regulator_id,
            f"Known connected load ({known:.2f} A) exceeds {regulator_id}'s continuous rating ({rating:.2f} A).",
            required_fields=["continuous_rating_a", "load_current_a"], evidence=evidence,
        ))
    elif estimated >= budget["safe_continuous_budget_a"] and estimated > 0:
        issues.append(make_issue(
            "regulator_margin_needs_verification", "verification", "power_budget",
            "component", regulator_id,
            f"Confirm regulator margin: known/estimated load is {estimated:.2f} A versus a {rating:.2f} A continuous rating.",
            required_fields=["continuous_rating_a", "load_current_a", "safety_margin"], evidence=evidence,
        ))
    if budget["unknown_load_ids"]:
        issues.append(make_issue(
            "regulator_load_current_unknown", "verification", "power_budget",
            "component", regulator_id,
            f"Confirm current draw for connected loads with unknown ratings before accepting {regulator_id}'s capacity.",
            required_fields=["load_current_a", "continuous_rating_a"], evidence=evidence,
        ))
    peak_rating = budget["peak_rating_a"]
    peak_load = budget["known_peak_a"]
    if peak_load and peak_rating is not None and peak_load > peak_rating:
        issues.append(make_issue(
            "regulator_peak_load_exceeds_rating", "structural_blocker", "power_budget",
            "component", regulator_id,
            f"Known peak/inrush load ({peak_load:.2f} A) exceeds {regulator_id}'s peak rating ({peak_rating:.2f} A).",
            required_fields=["peak_rating_a", "peak_current_a"], evidence=evidence,
        ))
    elif peak_load and peak_rating is None:
        issues.append(make_issue(
            "regulator_peak_rating_unknown", "verification", "power_budget",
            "component", regulator_id,
            f"Confirm {regulator_id}'s peak rating against known inrush/stall current.",
            required_fields=["peak_rating_a", "peak_current_a"], evidence=evidence,
        ))
    return deduplicate_issues(issues)

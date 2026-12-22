"""Canonical HTTP surface for the Maverick backend.

The route registry is intentionally compact.  It is used for authentication,
rate/cost policy, content-type policy, and a startup audit that rejects routes
which accidentally escape `/api`, use broad path converters, or duplicate an
existing method contract.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import FrozenSet, Mapping

from flask import Flask, request
from werkzeug.routing import BaseConverter

API_PREFIX = "/api"
_SAFE_ID_RE = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"


class SafeIdConverter(BaseConverter):
    regex = _SAFE_ID_RE


@dataclass(frozen=True)
class RouteSpec:
    methods: FrozenSet[str]
    auth_required: bool = True
    heavy: bool = False
    upload: bool = False
    json_body: bool = True
    max_body_fields: int = 32
    max_request_bytes: int | None = None
    max_json_depth: int | None = None
    max_json_nodes: int | None = None
    max_json_string_chars: int | None = None
    max_json_object_fields: int | None = None
    max_json_list_items: int | None = None
    skip_json_complexity: bool = False


def _spec(
    *methods: str,
    auth_required: bool = True,
    heavy: bool = False,
    upload: bool = False,
    json_body: bool = True,
    max_body_fields: int = 32,
    max_request_bytes: int | None = None,
    max_json_depth: int | None = None,
    max_json_nodes: int | None = None,
    max_json_string_chars: int | None = None,
    max_json_object_fields: int | None = None,
    max_json_list_items: int | None = None,
    skip_json_complexity: bool = False,
) -> RouteSpec:
    def _bounded(value: int | None, minimum: int, maximum: int) -> int | None:
        if value is None:
            return None
        return max(minimum, min(maximum, int(value)))

    return RouteSpec(
        methods=frozenset(method.upper() for method in methods),
        auth_required=auth_required,
        heavy=heavy,
        upload=upload,
        json_body=json_body,
        max_body_fields=max(1, min(64, int(max_body_fields))),
        max_request_bytes=_bounded(max_request_bytes, 64 * 1024, 64 * 1024 * 1024),
        max_json_depth=_bounded(max_json_depth, 4, 64),
        max_json_nodes=_bounded(max_json_nodes, 1_000, 250_000),
        max_json_string_chars=_bounded(max_json_string_chars, 1_000, 1_000_000),
        max_json_object_fields=_bounded(max_json_object_fields, 16, 512),
        max_json_list_items=_bounded(max_json_list_items, 100, 100_000),
        skip_json_complexity=bool(skip_json_complexity),
    )




ARTIFACT_ROUTE_LIMITS = dict(
    max_request_bytes=8 * 1024 * 1024,
    max_body_fields=48,
    max_json_depth=28,
    max_json_nodes=180000,
    max_json_string_chars=600000,
    max_json_object_fields=192,
    max_json_list_items=40000,
)


# Schematic generation receives a compact electrical projection from current
# clients. Keep extra byte headroom for older saved projects, while relying on
# the authenticated heavy-route byte ceiling instead of rejecting valid typed
# interface graphs with a generic recursive scalar count.
SCHEMATIC_GENERATION_ROUTE_LIMITS = dict(
    max_request_bytes=16 * 1024 * 1024,
    max_body_fields=48,
    max_json_depth=32,
    max_json_nodes=250000,
    max_json_string_chars=800000,
    max_json_object_fields=256,
    max_json_list_items=60000,
    skip_json_complexity=True,
)

WORKSPACE_ROUTE_LIMITS = dict(
    max_request_bytes=12 * 1024 * 1024,
    max_body_fields=56,
    max_json_depth=32,
    max_json_nodes=220000,
    max_json_string_chars=700000,
    max_json_object_fields=224,
    max_json_list_items=50000,
)

# Auditor mutations can carry the canonical model, revision lineage, validation
# envelopes, and repair provenance together. Keep the byte ceiling strict, but
# do not reject a valid committed project merely because its derived metadata
# contains more scalar nodes than the generic workspace counter allows.
AUDITOR_ROUTE_LIMITS = dict(
    max_request_bytes=32 * 1024 * 1024,
    max_body_fields=56,
    max_json_depth=40,
    max_json_nodes=250000,
    max_json_string_chars=900000,
    max_json_object_fields=256,
    max_json_list_items=75000,
    skip_json_complexity=True,
)

# The Virtual Prototype update path can carry a canonical architecture and the
# existing visible assembly in one request. The client now sends compact
# physical projections, while this route-specific ceiling provides headroom for
# older saved projects during the transition without weakening every endpoint.
VIRTUAL_PROTOTYPE_ROUTE_LIMITS = dict(
    max_request_bytes=32 * 1024 * 1024,
    max_body_fields=48,
    max_json_depth=32,
    max_json_nodes=250000,
    max_json_string_chars=800000,
    max_json_object_fields=256,
    max_json_list_items=60000,
    # This authenticated generation route is already bounded by a strict byte
    # ceiling and the client sends a compact projection. Counting every scalar
    # in a valid architecture adds no safety value here and previously rejected
    # legitimate updates before the endpoint could run.
    skip_json_complexity=True,
)

API_ROUTE_SPECS: Mapping[str, RouteSpec] = {
    "/api/auth/session": _spec("POST", auth_required=False),
    "/api/auth/status": _spec("GET", auth_required=False, json_body=False),
    "/api/auth/logout": _spec("POST"),
    "/api/extract-component": _spec("POST", heavy=True, upload=True, json_body=False),
    "/api/generate-wiring": _spec("POST", heavy=True),
    "/api/upload-datasheet-wiring": _spec("POST", heavy=True, upload=True, json_body=False),
    "/api/schematic/validate": _spec("POST", **ARTIFACT_ROUTE_LIMITS),
    "/api/schematic/evidence/jobs": _spec("POST", heavy=True),
    "/api/schematic/evidence/jobs/<safeid:job_id>": _spec("GET", json_body=False),
    "/api/schematic/evidence/review": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/schematic/evidence/review/stream": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/schematic/evidence/chat": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    # Architecture auditor calls carry the full canonical architecture plus
    # issues/evidence. Treat them as workspace-sized requests just like the
    # schematic auditor; the compact default (60k JSON nodes) rejects valid
    # generated designs before the endpoint can prepare a repair.
    "/api/auditor/run": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/resolve-safe": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/recover-architecture": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/propose-operation": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/chat": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/apply-operation": _spec("POST", **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/respond-to-decision": _spec("POST", **AUDITOR_ROUTE_LIMITS),
    "/api/auditor/runs/<safeid:auditor_run_id>": _spec("GET", json_body=False),
    # Schematic auditor requests may carry the rendered workspace plus compact
    # source-graph/evidence envelopes. Use the same strict 32 MiB byte ceiling
    # as the architecture auditor and skip recursive scalar-count rejection;
    # the frontend also sends a compact schematic state.
    "/api/schematic/auditor/run": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/schematic/auditor/apply-operation": _spec("POST", **AUDITOR_ROUTE_LIMITS),
    "/api/schematic/auditor/resolve-safe": _spec("POST", heavy=True, **AUDITOR_ROUTE_LIMITS),
    "/api/schematic/auditor/runs/<safeid:run_id>": _spec("GET", json_body=False),
    "/api/documents/upload": _spec("POST", upload=True, json_body=False),
    "/api/documents/<safeid:attachment_id>": _spec("GET", json_body=False),
    "/api/schematic/agent/plan/stream": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/schematic/agent/preview": _spec("POST"),
    "/api/schematic/agent/apply": _spec("POST"),
    "/api/schematic/agent/undo": _spec("POST"),
    "/api/schematic/agent/history/<safeid:workspace_id>": _spec("GET", json_body=False),
    "/api/system/change/preview": _spec("POST", heavy=True, **ARTIFACT_ROUTE_LIMITS),
    "/api/system/patch/apply": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/system/patch/undo": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/system/propagation/resolve": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    # Generation cancellation is a tiny authenticated control-plane request.
    # Keep it out of the heavy-route budget while still enforcing a strict JSON
    # body ceiling. This route must live in the canonical contract because the
    # startup audit intentionally rejects every unregistered API surface.
    "/api/schematic/generate/cancel": _spec(
        "POST",
        max_body_fields=4,
        max_request_bytes=64 * 1024,
        max_json_depth=8,
        max_json_nodes=1000,
        max_json_string_chars=4096,
        max_json_object_fields=16,
        max_json_list_items=100,
    ),
    "/api/schematic/generate/stream": _spec("POST", heavy=True, **SCHEMATIC_GENERATION_ROUTE_LIMITS),
    "/api/virtual-prototype/generate/stream": _spec("POST", heavy=True, **VIRTUAL_PROTOTYPE_ROUTE_LIMITS),
    "/api/software/generate": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/software/generate/stream": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/software/patch/propose": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/software/validate": _spec("POST"),
    "/api/software/download": _spec("POST"),
    "/api/review/orchestrate": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/review/runs/<safeid:review_run_id>": _spec("GET", json_body=False),
    "/api/virtual-prototype/cad/derive": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/virtual-prototype/cad/patch/propose": _spec("POST", heavy=True, **WORKSPACE_ROUTE_LIMITS),
    "/api/virtual-prototype/cad/patch/apply": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/virtual-prototype/cad/validate": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/virtual-prototype/cad/query": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/virtual-prototype/cad/export": _spec("POST", **WORKSPACE_ROUTE_LIMITS),
    "/api/idea/requirements/extract": _spec("POST", heavy=True),
    "/api/idea/architecture-brief": _spec("POST", heavy=True),
    "/api/idea/chat/stream": _spec("POST", heavy=True),
    "/api/build-plan/chat": _spec("POST", heavy=True),
    "/api/architecture/chat": _spec("POST", heavy=True, **ARTIFACT_ROUTE_LIMITS),
    "/api/architecture/chat/stream": _spec("POST", heavy=True, **ARTIFACT_ROUTE_LIMITS),
}


def route_spec_for_request() -> RouteSpec | None:
    rule = getattr(request, "url_rule", None)
    return API_ROUTE_SPECS.get(rule.rule) if rule is not None else None


def install_url_converters(app: Flask) -> None:
    app.url_map.converters["safeid"] = SafeIdConverter
    app.url_map.strict_slashes = True
    if hasattr(app.url_map, "merge_slashes"):
        app.url_map.merge_slashes = False


def audit_registered_routes(app: Flask) -> None:
    """Fail startup when the actual Flask surface drifts from the contract."""
    seen: set[tuple[str, str]] = set()
    actual_api_rules: set[str] = set()

    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            raise RuntimeError("The API process must not expose Flask's implicit static route.")
        path = rule.rule
        methods = {method for method in rule.methods if method not in {"HEAD", "OPTIONS"}}
        if not path.startswith(API_PREFIX):
            if path != "/health":
                raise RuntimeError(f"Unexpected non-API backend route: {path}")
            continue
        if path.endswith("/") or "//" in path or "<path:" in path:
            raise RuntimeError(f"Loose backend URL rule is not allowed: {path}")
        if re.search(r"<(?!(?:safeid):)", path):
            raise RuntimeError(f"API route parameters must use the safeid converter: {path}")
        spec = API_ROUTE_SPECS.get(path)
        if spec is None:
            raise RuntimeError(f"API route is missing from the canonical contract: {path}")
        actual_api_rules.add(path)
        if methods != set(spec.methods):
            raise RuntimeError(
                f"API method contract mismatch for {path}: actual={sorted(methods)} "
                f"expected={sorted(spec.methods)}"
            )
        for method in methods:
            key = (path, method)
            if key in seen:
                raise RuntimeError(f"Duplicate API route contract: {method} {path}")
            seen.add(key)

    missing = set(API_ROUTE_SPECS) - actual_api_rules
    if missing:
        raise RuntimeError(f"Canonical API routes were not registered: {sorted(missing)}")

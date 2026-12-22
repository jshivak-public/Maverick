from __future__ import annotations

import pytest

pytest.importorskip('flask')

from api_contract import API_ROUTE_SPECS


def test_large_artifact_routes_have_expanded_json_budgets():
    review_spec = API_ROUTE_SPECS['/api/review/orchestrate']
    schematic_spec = API_ROUTE_SPECS['/api/schematic/generate/stream']
    virtual_spec = API_ROUTE_SPECS['/api/virtual-prototype/generate/stream']

    assert review_spec.max_request_bytes and review_spec.max_request_bytes >= 8 * 1024 * 1024
    assert review_spec.max_json_nodes and review_spec.max_json_nodes >= 180000
    assert review_spec.max_json_list_items and review_spec.max_json_list_items >= 40000

    assert schematic_spec.max_request_bytes and schematic_spec.max_request_bytes >= 16 * 1024 * 1024
    assert schematic_spec.max_json_nodes and schematic_spec.max_json_nodes >= 250000
    assert schematic_spec.max_json_list_items and schematic_spec.max_json_list_items >= 60000
    assert schematic_spec.skip_json_complexity is True

    assert virtual_spec.max_request_bytes and virtual_spec.max_request_bytes >= 32 * 1024 * 1024
    assert virtual_spec.max_json_nodes and virtual_spec.max_json_nodes >= 250000
    assert virtual_spec.max_json_list_items and virtual_spec.max_json_list_items >= 60000
    assert virtual_spec.skip_json_complexity is True


def test_standard_routes_remain_compact():
    validate_spec = API_ROUTE_SPECS['/api/schematic/validate']
    auth_spec = API_ROUTE_SPECS['/api/auth/session']

    assert validate_spec.max_request_bytes is None
    assert validate_spec.max_json_nodes is None
    assert validate_spec.max_body_fields == 32
    assert validate_spec.skip_json_complexity is False

    assert auth_spec.max_request_bytes is None
    assert auth_spec.max_json_nodes is None
    assert auth_spec.max_body_fields == 32


def test_architecture_auditor_routes_accept_workspace_sized_payloads():
    routes = [
        "/api/auditor/run",
        "/api/auditor/resolve-safe",
        "/api/auditor/propose-operation",
        "/api/auditor/chat",
        "/api/auditor/apply-operation",
        "/api/auditor/respond-to-decision",
    ]

    for route in routes:
        spec = API_ROUTE_SPECS[route]
        assert spec.max_request_bytes and spec.max_request_bytes >= 32 * 1024 * 1024
        assert spec.max_json_nodes and spec.max_json_nodes >= 250000
        assert spec.max_json_list_items and spec.max_json_list_items >= 75000
        assert spec.skip_json_complexity is True

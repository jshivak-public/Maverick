from api_contract import API_ROUTE_SPECS


def test_schematic_review_and_auditor_routes_accept_workspace_sized_payloads():
    routes = [
        "/api/schematic/evidence/review",
        "/api/schematic/evidence/review/stream",
        "/api/schematic/evidence/chat",
        "/api/schematic/auditor/run",
        "/api/schematic/auditor/apply-operation",
        "/api/schematic/auditor/resolve-safe",
    ]
    for route in routes:
        spec = API_ROUTE_SPECS[route]
        assert spec.max_request_bytes and spec.max_request_bytes >= 12 * 1024 * 1024
        assert spec.max_json_nodes and spec.max_json_nodes >= 220000
        assert spec.max_json_list_items and spec.max_json_list_items >= 50000

from api_contract import API_ROUTE_SPECS


def test_schematic_generation_cancel_is_registered_in_canonical_contract():
    spec = API_ROUTE_SPECS["/api/schematic/generate/cancel"]
    assert spec.methods == frozenset({"POST"})
    assert spec.auth_required is True
    assert spec.heavy is False
    assert spec.json_body is True
    assert spec.max_request_bytes == 64 * 1024

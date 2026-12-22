from __future__ import annotations

import pytest

flask = pytest.importorskip("flask")

from flask import Flask

from api_contract import API_ROUTE_SPECS
from security import DemoSecurity


def test_virtual_prototype_route_keeps_byte_cap_but_skips_scalar_node_walk(monkeypatch):
    monkeypatch.setenv("MAVERICK_DEMO_MODE", "false")
    monkeypatch.setenv("MAVERICK_RATE_LIMITS_ENABLED", "false")
    monkeypatch.setenv("MAVERICK_CONCURRENCY_LIMITS_ENABLED", "false")

    app = Flask(__name__)

    @app.post("/api/virtual-prototype/generate/stream")
    def virtual_prototype_generate():
        return {"ok": True}

    security = DemoSecurity(app)
    spec = API_ROUTE_SPECS["/api/virtual-prototype/generate/stream"]
    assert spec.skip_json_complexity is True

    # Larger than the generic 60k scalar-node limit, but tiny in bytes and valid
    # for this authenticated, byte-bounded artifact-generation route.
    payload = {"architecture": {"values": list(range(70000))}}
    with app.test_request_context(
        "/api/virtual-prototype/generate/stream",
        method="POST",
        json=payload,
    ):
        app.preprocess_request()
        response = security._enforce_contract_and_size()
    assert response is None

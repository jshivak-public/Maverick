from __future__ import annotations

from flask import Flask

from api_contract import API_ROUTE_SPECS, install_url_converters
from auditor import auditor_bp


def test_manual_architecture_recovery_route_is_in_canonical_contract():
    spec = API_ROUTE_SPECS["/api/auditor/recover-architecture"]

    assert spec.methods == frozenset({"POST"})
    assert spec.auth_required is True
    assert spec.heavy is True
    assert spec.skip_json_complexity is True


def test_manual_architecture_recovery_blueprint_passes_route_audit():
    app = Flask(__name__, static_folder=None)
    install_url_converters(app)
    app.register_blueprint(auditor_bp, url_prefix="/api")

    # Audit only the auditor routes that are registered in this focused app.
    # The production startup audit checks the full route set in main.py.
    actual = {
        rule.rule
        for rule in app.url_map.iter_rules()
        if rule.endpoint != "static" and rule.rule.startswith("/api/auditor/")
    }
    assert "/api/auditor/recover-architecture" in actual
    assert "/api/auditor/recover-architecture" in API_ROUTE_SPECS

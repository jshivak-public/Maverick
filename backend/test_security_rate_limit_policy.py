from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("flask")
pytest.importorskip("flask_limiter")

from flask import Flask, g

from security import DemoSecurity


def _clear_security_env(monkeypatch):
    for name in (
        "MAVERICK_ENV",
        "MAVERICK_DEMO_MODE",
        "MAVERICK_RATE_LIMITS_ENABLED",
        "MAVERICK_DEMO_ACCESS_CODE_HASHES",
        "MAVERICK_DEMO_ACCESS_CODES",
        "MAVERICK_SESSION_SECRET",
        "RATELIMIT_STORAGE_URI",
    ):
        monkeypatch.delenv(name, raising=False)


def test_local_development_does_not_rate_limit_by_default(monkeypatch):
    _clear_security_env(monkeypatch)
    monkeypatch.setenv("MAVERICK_ENV", "development")
    monkeypatch.setenv("MAVERICK_DEMO_MODE", "false")

    app = Flask(__name__, static_folder=None)
    security = DemoSecurity(app)

    assert security.config.rate_limits_enabled is False
    with app.test_request_context("/api/idea/chat/stream", method="POST"):
        assert security._rate_limit_exempt() is True
        assert security._acquire_generation_slot() is None


def test_request_only_demo_keeps_limits_but_allows_parallel_requirement_extraction(monkeypatch):
    _clear_security_env(monkeypatch)
    monkeypatch.setenv("MAVERICK_ENV", "development")
    monkeypatch.setenv("MAVERICK_DEMO_MODE", "true")
    monkeypatch.setenv(
        "MAVERICK_DEMO_ACCESS_CODE_HASHES",
        hashlib.sha256(b"demo-code").hexdigest(),
    )

    app = Flask(__name__, static_folder=None)

    @app.post("/api/idea/requirements/extract")
    def _requirements_extract_fixture():
        return {"ok": True}

    security = DemoSecurity(app)
    assert security.config.rate_limits_enabled is True

    with app.test_request_context("/api/idea/requirements/extract", method="POST"):
        g.demo_subject = "fixture-session"
        assert security._acquire_generation_slot() is None
        assert security.guard._active_global == 0

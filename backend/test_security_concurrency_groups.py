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
        "MAVERICK_CONCURRENCY_LIMITS_ENABLED",
        "MAVERICK_DEMO_ACCESS_CODE_HASHES",
        "MAVERICK_DEMO_ACCESS_CODES",
        "MAVERICK_SESSION_SECRET",
        "RATELIMIT_STORAGE_URI",
    ):
        monkeypatch.delenv(name, raising=False)


def _app_with_generation_routes() -> Flask:
    app = Flask(__name__, static_folder=None)

    @app.post("/api/architecture/chat/stream")
    def architecture_stream_fixture():
        return {"ok": True}

    @app.post("/api/idea/chat/stream")
    def idea_chat_fixture():
        return {"ok": True}

    @app.post("/api/idea/requirements/extract")
    def requirements_fixture():
        return {"ok": True}

    return app


def test_local_development_disables_request_and_concurrency_limits(monkeypatch):
    _clear_security_env(monkeypatch)
    monkeypatch.setenv("MAVERICK_ENV", "development")
    monkeypatch.setenv("MAVERICK_DEMO_MODE", "false")

    app = _app_with_generation_routes()
    security = DemoSecurity(app)

    assert security.config.rate_limits_enabled is False
    assert security.config.concurrency_limits_enabled is False

    with app.test_request_context("/api/architecture/chat/stream", method="POST"):
        g.demo_subject = "local-session"
        assert security._rate_limit_exempt() is True
        assert security._acquire_generation_slot() is None
        assert security.guard._active_global == 0


def test_demo_conversation_does_not_compete_with_artifact_generation(monkeypatch):
    _clear_security_env(monkeypatch)
    monkeypatch.setenv("MAVERICK_ENV", "development")
    monkeypatch.setenv("MAVERICK_DEMO_MODE", "true")
    monkeypatch.setenv("MAVERICK_RATE_LIMITS_ENABLED", "true")
    monkeypatch.setenv("MAVERICK_CONCURRENCY_LIMITS_ENABLED", "true")
    monkeypatch.setenv(
        "MAVERICK_DEMO_ACCESS_CODE_HASHES",
        hashlib.sha256(b"demo-code").hexdigest(),
    )

    app = _app_with_generation_routes()
    security = DemoSecurity(app)

    with app.test_request_context("/api/architecture/chat/stream", method="POST"):
        g.demo_subject = "fixture-session"
        assert security._acquire_generation_slot() is None
        assert security.guard._active_global == 1

    # Idea chat and its parallel requirement extraction remain usable while the
    # architecture artifact holds the scarce generation slot.
    with app.test_request_context("/api/idea/chat/stream", method="POST"):
        g.demo_subject = "fixture-session"
        assert security._acquire_generation_slot() is None
        assert security.guard._active_global == 1

    with app.test_request_context("/api/idea/requirements/extract", method="POST"):
        g.demo_subject = "fixture-session"
        assert security._acquire_generation_slot() is None
        assert security.guard._active_global == 1

    security.guard.release("fixture-session")
    assert security.guard._active_global == 0

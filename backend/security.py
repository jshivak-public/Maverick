"""Security controls for Maverick's request-only demo deployment."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import posixpath
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, Response, g, has_request_context, jsonify, request
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix

from api_contract import RouteSpec, route_spec_for_request
from runtime_config import env_bool, env_csv, env_int, environment_name, is_production

_SESSION_COOKIE = "maverick_demo_session"
_SESSION_SALT = "maverick-request-only-demo-v2"
_DEFAULT_DEV_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
)
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Only long-running artifact/review operations consume the scarce generation
# pool. Conversational endpoints (idea chat, requirement extraction, build-plan
# chat) are independently rate-limited and must remain usable while an artifact
# is generating. Do not derive this from RouteSpec.heavy: "heavy" is a cost/rate
# policy, not a concurrency contract.
_CONCURRENCY_PROTECTED_ROUTES = frozenset({
    "/api/architecture/chat",
    "/api/architecture/chat/stream",
    "/api/schematic/generate/stream",
    "/api/virtual-prototype/generate/stream",
    "/api/software/generate",
    "/api/software/generate/stream",
    "/api/review/orchestrate",
    "/api/schematic/evidence/review",
    "/api/schematic/evidence/review/stream",
})

_CHAT_RATE_ROUTES = frozenset({
    "/api/idea/chat/stream",
    "/api/idea/requirements/extract",
    "/api/idea/architecture-brief",
    "/api/build-plan/chat",
    "/api/architecture/chat",
    "/api/architecture/chat/stream",
})

_FORBIDDEN_RAW_PATH_FRAGMENTS = ("\\", "%2f", "%5c", "%00", "%2e")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_demo_access_code(value: str) -> str:
    return _sha256(str(value or "").strip())


def _json_error(message: str, code: str, status: int, *, retry_after: int | None = None):
    response = jsonify({"ok": False, "error": message, "error_code": code})
    response.status_code = status
    if retry_after is not None:
        response.headers["Retry-After"] = str(max(1, int(retry_after)))
    return response


def _valid_origin(value: str) -> str:
    origin = str(value or "").strip().rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise RuntimeError(f"Invalid CORS origin: {origin!r}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise RuntimeError(f"CORS origins must be exact origins without paths or credentials: {origin!r}")
    if "*" in origin:
        raise RuntimeError("Wildcard CORS origins are not allowed.")
    return origin


def _request_identity() -> str:
    remote = get_remote_address()
    if has_request_context():
        subject = str(getattr(g, "demo_subject", "") or "")[:32]
        if subject:
            return f"{remote}:{subject}"
    return remote


def _walk_json_complexity(
    value: Any,
    *,
    max_depth: int,
    max_nodes: int,
    max_string: int,
    max_object_keys: int,
    max_list_items: int,
) -> None:
    stack: list[tuple[Any, int]] = [(value, 0)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            raise ValueError("JSON payload contains too many values.")
        if depth > max_depth:
            raise ValueError("JSON payload is nested too deeply.")
        if isinstance(current, str):
            if len(current) > max_string:
                raise ValueError("JSON payload contains an oversized string.")
        elif isinstance(current, dict):
            if len(current) > max_object_keys:
                raise ValueError("JSON payload contains an object with too many fields.")
            if any(not isinstance(key, str) or len(key) > 128 for key in current):
                raise ValueError("JSON object keys are invalid or oversized.")
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            if len(current) > max_list_items:
                raise ValueError("JSON payload contains an oversized list.")
            stack.extend((item, depth + 1) for item in current)


@dataclass(frozen=True)
class SecurityConfig:
    environment: str
    production: bool
    demo_mode: bool
    rate_limits_enabled: bool
    concurrency_limits_enabled: bool
    session_ttl_seconds: int
    access_code_hashes: frozenset[str]
    allowed_origins: tuple[str, ...]
    max_concurrent_per_session: int
    max_concurrent_global: int


class _GenerationConcurrencyGuard:
    def __init__(self, per_session: int, global_limit: int):
        self.per_session = max(1, int(per_session))
        self.global_limit = max(self.per_session, int(global_limit))
        self._lock = threading.Lock()
        self._active_by_subject: dict[str, int] = defaultdict(int)
        self._active_global = 0

    def acquire(self, subject: str) -> bool:
        with self._lock:
            if self._active_global >= self.global_limit:
                return False
            if self._active_by_subject[subject] >= self.per_session:
                return False
            self._active_global += 1
            self._active_by_subject[subject] += 1
            return True

    def release(self, subject: str) -> None:
        with self._lock:
            count = self._active_by_subject.get(subject, 0)
            if count <= 0:
                return
            if count == 1:
                self._active_by_subject.pop(subject, None)
            else:
                self._active_by_subject[subject] = count - 1
            self._active_global = max(0, self._active_global - 1)


class DemoSecurity:
    def __init__(self, app: Flask):
        self.app = app
        self.config = self._load_config()
        self.serializer = URLSafeTimedSerializer(
            self._session_secret(),
            salt=_SESSION_SALT,
            signer_kwargs={"digest_method": hashlib.sha256},
        )
        self.guard = _GenerationConcurrencyGuard(
            self.config.max_concurrent_per_session,
            self.config.max_concurrent_global,
        )
        rate_limit_storage_uri = str(os.getenv("RATELIMIT_STORAGE_URI") or "memory://").strip()
        if self.config.rate_limits_enabled and self.config.production and rate_limit_storage_uri == "memory://":
            workers = env_int("MAVERICK_GUNICORN_WORKERS", 1, minimum=1, maximum=32)
            allow_memory = env_bool("MAVERICK_ALLOW_IN_MEMORY_RATE_LIMITS", False)
            if workers != 1 or not allow_memory:
                raise RuntimeError(
                    "Production rate limiting requires a shared RATELIMIT_STORAGE_URI, or an explicit "
                    "MAVERICK_ALLOW_IN_MEMORY_RATE_LIMITS=true deployment with exactly one worker."
                )
        self.limiter = Limiter(
            key_func=_request_identity,
            default_limits=[self._minute_limit, self._daily_limit],
            default_limits_exempt_when=self._rate_limit_exempt,
            meta_limits=[os.getenv("MAVERICK_RATE_LIMIT_META", "20 per hour")],
            storage_uri=rate_limit_storage_uri,
            headers_enabled=True,
            retry_after="delta-seconds",
            in_memory_fallback_enabled=not self.config.production,
            swallow_errors=False,
            key_prefix="maverick-private-demo",
        )

    def _load_config(self) -> SecurityConfig:
        production = is_production()
        demo_mode = env_bool("MAVERICK_DEMO_MODE", production)
        hashes = {
            item.lower()
            for item in env_csv("MAVERICK_DEMO_ACCESS_CODE_HASHES")
            if len(item) == 64 and all(char in "0123456789abcdefABCDEF" for char in item)
        }
        plaintext = env_csv("MAVERICK_DEMO_ACCESS_CODES")
        if plaintext and production and not env_bool("MAVERICK_ALLOW_PLAINTEXT_ACCESS_CODES", False):
            raise RuntimeError("Production demo passwords must be configured as SHA-256 hashes.")
        hashes.update(hash_demo_access_code(item) for item in plaintext)
        if demo_mode and not hashes:
            raise RuntimeError("Demo mode requires MAVERICK_DEMO_ACCESS_CODE_HASHES containing at least one password hash.")

        origin_defaults = _DEFAULT_DEV_ORIGINS if not production else ()
        allowed_origins = tuple(_valid_origin(item) for item in env_csv("MAVERICK_ALLOWED_ORIGINS", origin_defaults))
        if len(set(allowed_origins)) != len(allowed_origins):
            raise RuntimeError("MAVERICK_ALLOWED_ORIGINS contains duplicates.")

        return SecurityConfig(
            environment=environment_name(),
            production=production,
            demo_mode=demo_mode,
            rate_limits_enabled=env_bool("MAVERICK_RATE_LIMITS_ENABLED", production or demo_mode),
            concurrency_limits_enabled=env_bool("MAVERICK_CONCURRENCY_LIMITS_ENABLED", production or demo_mode),
            session_ttl_seconds=env_int(
                "MAVERICK_DEMO_SESSION_TTL_SECONDS", 6 * 60 * 60, minimum=300, maximum=24 * 60 * 60
            ),
            access_code_hashes=frozenset(hashes),
            allowed_origins=allowed_origins,
            max_concurrent_per_session=env_int(
                "MAVERICK_MAX_CONCURRENT_GENERATIONS_PER_SESSION", 1, minimum=1, maximum=4
            ),
            max_concurrent_global=env_int(
                "MAVERICK_MAX_CONCURRENT_GENERATIONS_GLOBAL", 2, minimum=1, maximum=16
            ),
        )

    def _session_secret(self) -> str:
        secret = str(os.getenv("MAVERICK_SESSION_SECRET") or "").strip()
        if secret:
            if self.config.production and len(secret) < 32:
                raise RuntimeError("MAVERICK_SESSION_SECRET must be at least 32 characters.")
            return secret
        if self.config.production:
            raise RuntimeError("MAVERICK_SESSION_SECRET is required in production.")
        return secrets.token_urlsafe(48)

    def _issue_session(self, subject_hash: str) -> tuple[str, str]:
        csrf = secrets.token_urlsafe(24)
        token = self.serializer.dumps(
            {"scope": "demo", "sub": subject_hash, "csrf": csrf, "iat": int(time.time()), "v": 2}
        )
        return token, csrf

    def _decode_session(self) -> dict[str, Any] | None:
        token = str(request.cookies.get(_SESSION_COOKIE) or "").strip()
        if not token:
            return None
        try:
            payload = self.serializer.loads(token, max_age=self.config.session_ttl_seconds)
        except (BadSignature, SignatureExpired):
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("scope") != "demo" or payload.get("v") != 2:
            return None
        subject = str(payload.get("sub") or "")
        csrf = str(payload.get("csrf") or "")
        if len(subject) != 64 or len(csrf) < 20:
            return None
        return payload

    def _route_spec(self) -> RouteSpec | None:
        return route_spec_for_request()

    def _rate_limit_exempt(self) -> bool:
        # Local development is unlimited by default. Hosted demo and production
        # remain protected unless explicitly disabled.
        return (
            not self.config.rate_limits_enabled
            or request.method == "OPTIONS"
            or request.path == "/health"
        )

    def _minute_limit(self) -> str:
        rule = getattr(getattr(request, "url_rule", None), "rule", "")
        if rule == "/api/auth/session":
            return os.getenv("MAVERICK_LOGIN_RATE_LIMIT", "5 per 15 minutes")
        if rule in _CHAT_RATE_ROUTES:
            return os.getenv("MAVERICK_CHAT_RATE_LIMIT", "20 per 15 minutes")
        spec = self._route_spec()
        return os.getenv("MAVERICK_HEAVY_RATE_LIMIT", "8 per 15 minutes") if spec and spec.heavy else os.getenv(
            "MAVERICK_API_RATE_LIMIT", "120 per minute"
        )

    def _daily_limit(self) -> str:
        rule = getattr(getattr(request, "url_rule", None), "rule", "")
        if rule in _CHAT_RATE_ROUTES:
            return os.getenv("MAVERICK_CHAT_DAILY_LIMIT", "150 per day")
        spec = self._route_spec()
        return os.getenv("MAVERICK_HEAVY_DAILY_LIMIT", "60 per day") if spec and spec.heavy else os.getenv(
            "MAVERICK_API_DAILY_LIMIT", "1500 per day"
        )

    def _validate_raw_path(self):
        raw_uri = str(request.environ.get("RAW_URI") or request.environ.get("REQUEST_URI") or request.full_path)
        raw_path = raw_uri.split("?", 1)[0]
        lowered = raw_path.lower()
        if any(fragment in lowered for fragment in _FORBIDDEN_RAW_PATH_FRAGMENTS):
            return _json_error("The request URL is invalid.", "invalid_request_path", 400)
        if "//" in raw_path or ";" in raw_path:
            return _json_error("The request URL is invalid.", "invalid_request_path", 400)
        normalized = posixpath.normpath(request.path)
        if normalized != request.path or not request.path.startswith("/"):
            return _json_error("The request URL is invalid.", "invalid_request_path", 400)
        return None

    def _enforce_origin(self):
        origin = str(request.headers.get("Origin") or "").strip().rstrip("/")
        if not origin:
            return None
        if origin not in self.config.allowed_origins:
            return _json_error("This origin is not allowed.", "origin_not_allowed", 403)
        return None

    def _enforce_contract_and_size(self):
        if request.method == "OPTIONS" or not request.path.startswith("/api/"):
            return None
        spec = self._route_spec()
        if spec is None:
            return None
        default_max_bytes = 26 * 1024 * 1024 if spec.upload else 2 * 1024 * 1024
        configured_max_bytes = env_int(
            "MAVERICK_MAX_UPLOAD_REQUEST_BYTES" if spec.upload else "MAVERICK_MAX_JSON_REQUEST_BYTES",
            default_max_bytes,
            minimum=64 * 1024,
            maximum=64 * 1024 * 1024,
        )
        # Route-specific artifact budgets are minimum floors, not defaults.
        # A stale local .env must not lower review/generation endpoints back to
        # the compact generic budget and reject valid canonical architectures.
        max_bytes = max(configured_max_bytes, int(spec.max_request_bytes or 0))
        if request.content_length is not None and request.content_length > max_bytes:
            return _json_error("The request is larger than this demo accepts.", "request_too_large", 413)
        if request.method in _MUTATING_METHODS and spec.json_body and not request.is_json:
            return _json_error("Content-Type must be application/json.", "json_content_type_required", 415)
        if request.is_json:
            payload = request.get_json(silent=True)
            if payload is None:
                return _json_error("The JSON request body is invalid.", "invalid_json", 400)
            if not isinstance(payload, dict):
                return _json_error("The JSON request body must be an object.", "json_object_required", 400)
            if len(payload) > spec.max_body_fields:
                return _json_error("The JSON request contains too many top-level fields.", "json_contract_too_wide", 413)
            # The Virtual Prototype generation route is an authenticated,
            # byte-bounded heavy operation. Its architecture projection can
            # legitimately contain hundreds of thousands of small scalar values,
            # so a recursive node counter is the wrong denial-of-service control
            # for that one route. The 32 MiB request ceiling remains enforced.
            if not spec.skip_json_complexity:
                try:
                    configured_depth = env_int("MAVERICK_MAX_JSON_DEPTH", 20, minimum=4, maximum=64)
                    configured_nodes = env_int("MAVERICK_MAX_JSON_NODES", 60000, minimum=1000, maximum=250000)
                    configured_string = env_int("MAVERICK_MAX_JSON_STRING_CHARS", 400000, minimum=1000, maximum=1000000)
                    configured_object_fields = env_int("MAVERICK_MAX_JSON_OBJECT_FIELDS", 128, minimum=16, maximum=512)
                    configured_list_items = env_int("MAVERICK_MAX_JSON_LIST_ITEMS", 20000, minimum=100, maximum=100000)
                    _walk_json_complexity(
                        payload,
                        max_depth=max(configured_depth, int(spec.max_json_depth or 0)),
                        max_nodes=max(configured_nodes, int(spec.max_json_nodes or 0)),
                        max_string=max(configured_string, int(spec.max_json_string_chars or 0)),
                        max_object_keys=max(configured_object_fields, int(spec.max_json_object_fields or 0)),
                        max_list_items=max(configured_list_items, int(spec.max_json_list_items or 0)),
                    )
                except ValueError as error:
                    return _json_error(str(error), "json_contract_too_large", 413)
        return None

    def _authenticate(self):
        request_id = str(request.headers.get("X-Request-ID") or "").strip()
        if not request_id or len(request_id) > 96 or not request_id.replace("-", "").replace("_", "").isalnum():
            request_id = secrets.token_hex(12)
        g.maverick_request_id = request_id

        spec = self._route_spec()
        if request.method == "OPTIONS" or spec is None or not spec.auth_required:
            return None
        if not self.config.demo_mode:
            g.demo_subject = "development"
            g.demo_subject_hash = "development"
            g.demo_session = {"csrf": "development"}
            return None
        payload = self._decode_session()
        if payload is None:
            return _json_error("Demo access is required.", "demo_access_required", 401)
        subject_hash = str(payload["sub"])
        g.demo_subject = subject_hash[:24]
        g.demo_subject_hash = subject_hash
        g.demo_session = payload
        return None

    def _enforce_csrf(self):
        spec = self._route_spec()
        if request.method not in _MUTATING_METHODS or spec is None or not spec.auth_required:
            return None
        if not self.config.demo_mode:
            return None
        supplied = str(request.headers.get("X-CSRF-Token") or "").strip()
        expected = str(getattr(g, "demo_session", {}).get("csrf") or "")
        if not supplied or not expected or not hmac.compare_digest(supplied, expected):
            return _json_error("The request could not be verified.", "csrf_validation_failed", 403)
        return None

    def _acquire_generation_slot(self):
        rule = getattr(getattr(request, "url_rule", None), "rule", "")
        if (
            not self.config.concurrency_limits_enabled
            or request.method == "OPTIONS"
            or rule not in _CONCURRENCY_PROTECTED_ROUTES
        ):
            return None
        subject = str(getattr(g, "demo_subject", "") or _request_identity())
        if not self.guard.acquire(subject):
            return _json_error(
                "Another generation is already running for this demo session.",
                "generation_concurrency_limit",
                429,
                retry_after=15,
            )
        g.maverick_generation_slot = subject
        g.maverick_generation_slot_released = False
        return None

    def _release_generation_slot(self) -> None:
        subject = getattr(g, "maverick_generation_slot", None)
        if not subject or getattr(g, "maverick_generation_slot_released", False):
            return
        self.guard.release(subject)
        g.maverick_generation_slot_released = True

    def _after_request(self, response: Response) -> Response:
        request_id = str(getattr(g, "maverick_request_id", "") or "")
        if request_id:
            response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-XSS-Protection", "0")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store, max-age=0")
            response.headers.setdefault("Pragma", "no-cache")
        if self.config.production and request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        response.headers.pop("Server", None)

        slot_subject = getattr(g, "maverick_generation_slot", None)
        if slot_subject:
            if response.is_streamed:
                response.call_on_close(lambda subject=slot_subject: self.guard.release(subject))
                g.maverick_generation_slot_released = True
            else:
                self._release_generation_slot()
        return response

    def _teardown_request(self, _error=None):
        if getattr(g, "maverick_generation_slot", None) and not getattr(
            g, "maverick_generation_slot_released", False
        ):
            self._release_generation_slot()

    def _set_session_cookie(self, response: Response, value: str) -> None:
        response.set_cookie(
            _SESSION_COOKIE,
            value,
            max_age=self.config.session_ttl_seconds,
            secure=self.config.production,
            httponly=True,
            samesite="Strict",
            path="/api",
        )

    def _clear_session_cookie(self, response: Response) -> None:
        response.delete_cookie(
            _SESSION_COOKIE,
            secure=self.config.production,
            httponly=True,
            samesite="Strict",
            path="/api",
        )

    def register(self) -> None:
        app = self.app
        proxy_count = env_int("MAVERICK_TRUSTED_PROXY_COUNT", 0, minimum=0, maximum=4)
        if proxy_count:
            app.wsgi_app = ProxyFix(
                app.wsgi_app,
                x_for=proxy_count,
                x_proto=proxy_count,
                x_host=proxy_count,
                x_port=proxy_count,
            )

        app.config["MAX_CONTENT_LENGTH"] = env_int(
            "MAVERICK_MAX_REQUEST_BYTES", 26 * 1024 * 1024, minimum=64 * 1024, maximum=64 * 1024 * 1024
        )
        app.config["MAX_FORM_MEMORY_SIZE"] = env_int(
            "MAVERICK_MAX_FORM_MEMORY_BYTES", 512 * 1024, minimum=64 * 1024, maximum=4 * 1024 * 1024
        )
        app.config["MAX_FORM_PARTS"] = env_int("MAVERICK_MAX_FORM_PARTS", 40, minimum=1, maximum=100)
        trusted_hosts = env_csv("MAVERICK_TRUSTED_HOSTS")
        if self.config.production and not trusted_hosts:
            raise RuntimeError("MAVERICK_TRUSTED_HOSTS is required in production.")
        if trusted_hosts:
            app.config["TRUSTED_HOSTS"] = list(trusted_hosts)

        if self.config.allowed_origins:
            CORS(
                app,
                resources={r"^/api/.*$": {"origins": list(self.config.allowed_origins)}},
                methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
                expose_headers=[
                    "X-Request-ID",
                    "X-RateLimit-Limit",
                    "X-RateLimit-Remaining",
                    "X-RateLimit-Reset",
                    "Retry-After",
                ],
                supports_credentials=True,
                max_age=600,
                vary_header=True,
            )

        app.before_request(self._validate_raw_path)
        app.before_request(self._enforce_origin)
        app.before_request(self._enforce_contract_and_size)
        app.before_request(self._authenticate)
        app.before_request(self._enforce_csrf)
        app.before_request(self._acquire_generation_slot)
        app.after_request(self._after_request)
        app.teardown_request(self._teardown_request)
        self.limiter.init_app(app)

        @app.errorhandler(429)
        def rate_limit_exceeded(_error):
            return _json_error("This demo session has reached its request limit.", "rate_limit_exceeded", 429, retry_after=60)

        @app.errorhandler(413)
        def request_too_large(_error):
            return _json_error("The request is larger than this demo accepts.", "request_too_large", 413)

        @app.post("/api/auth/session")
        @self.limiter.limit(os.getenv("MAVERICK_LOGIN_RATE_LIMIT", "5 per 15 minutes"))
        def create_demo_session():
            if not self.config.demo_mode:
                return jsonify({"ok": True, "authenticated": True, "expires_in": 0, "csrf_token": "development"})
            payload = request.get_json(silent=True) or {}
            if set(payload) != {"access_code"}:
                return _json_error("Only access_code is accepted.", "invalid_auth_contract", 400)
            access_code = str(payload.get("access_code") or "").strip()
            if not access_code or len(access_code) > 256:
                return _json_error("The password is invalid.", "invalid_demo_access_code", 401)
            candidate = hash_demo_access_code(access_code)
            matched = next(
                (digest for digest in self.config.access_code_hashes if hmac.compare_digest(candidate, digest)),
                None,
            )
            if matched is None:
                return _json_error("The password is invalid.", "invalid_demo_access_code", 401)
            token, csrf = self._issue_session(matched)
            response = jsonify(
                {"ok": True, "authenticated": True, "expires_in": self.config.session_ttl_seconds, "csrf_token": csrf}
            )
            self._set_session_cookie(response, token)
            return response

        @app.get("/api/auth/status")
        def demo_status():
            if not self.config.demo_mode:
                return jsonify({"ok": True, "authenticated": True, "expires_in": 0, "csrf_token": "development"})
            payload = self._decode_session()
            if payload is None:
                return jsonify({"ok": True, "authenticated": False, "expires_in": 0, "csrf_token": ""})
            issued_at = int(payload.get("iat") or 0)
            age = max(0, int(time.time()) - issued_at)
            return jsonify(
                {
                    "ok": True,
                    "authenticated": True,
                    "expires_in": max(0, self.config.session_ttl_seconds - age),
                    "csrf_token": str(payload.get("csrf") or ""),
                }
            )

        @app.post("/api/auth/logout")
        def demo_logout():
            response = jsonify({"ok": True, "authenticated": False})
            self._clear_session_cookie(response)
            return response

        if self.config.production:
            local_env = Path(__file__).resolve().parent / ".env"
            if local_env.exists() and not env_bool("MAVERICK_ALLOW_PRODUCTION_DOTENV", False):
                raise RuntimeError("backend/.env must not be included in a production deployment.")


def configure_security(app: Flask) -> DemoSecurity:
    security = DemoSecurity(app)
    security.register()
    app.extensions["maverick_security"] = security
    return security


def current_demo_subject() -> str:
    if not has_request_context():
        return ""
    return str(getattr(g, "demo_subject", "") or "")


def demo_scoped_key(value: str) -> str:
    raw = str(value or "").strip()
    subject = current_demo_subject()
    return f"{subject}:{raw}" if subject and raw else raw

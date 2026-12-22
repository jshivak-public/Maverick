import os
import re
from pathlib import Path

from dotenv import load_dotenv

from runtime_config import env_bool, is_production

if not is_production():
    load_dotenv()

from flask import Flask, Response, abort, jsonify, send_from_directory
from werkzeug.exceptions import HTTPException

from api_contract import audit_registered_routes, install_url_converters
from auditor import auditor_bp
from cad_workspace import cad_workspace_bp
from chatbot_backend import chatbot_bp
from document_upload import document_upload_bp
from error_handling import frontend_safe_error, log_backend_exception
from review_orchestrator import review_orchestrator_bp
from schematic_agent import schematic_agent_bp
from schematic_auditor import schematic_auditor_bp
from schematic_evidence import schematic_evidence_bp
from schematic_generation import schematic_generation_bp
from security import configure_security
from software_workspace import software_workspace_bp
from system_patch import system_patch_bp
from virtual_prototype_generation import virtual_prototype_generation_bp
from wiring_backend import wiring_bp

app = Flask(__name__, static_folder=None)
install_url_converters(app)
security = configure_security(app)

for blueprint in (
    wiring_bp,
    schematic_evidence_bp,
    auditor_bp,
    schematic_auditor_bp,
    document_upload_bp,
    schematic_agent_bp,
    system_patch_bp,
    schematic_generation_bp,
    virtual_prototype_generation_bp,
    software_workspace_bp,
    review_orchestrator_bp,
    cad_workspace_bp,
    chatbot_bp,
):
    app.register_blueprint(blueprint, url_prefix="/api")


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


audit_registered_routes(app)

# The API surface is audited before these frontend-only routes are registered.
# In production, Flask serves the Vite build from the same origin as /api so
# the password session cookie and CSRF protection work without cross-origin
# exceptions. Unknown /api paths still return JSON 404 responses.
_FRONTEND_DIST = Path(__file__).resolve().parents[1] / "dist"
_FRONTEND_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "upgrade-insecure-requests"
)


_FRONTEND_FILE_SUFFIXES = {
    ".avif",
    ".css",
    ".eot",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".json",
    ".map",
    ".png",
    ".svg",
    ".ttf",
    ".txt",
    ".webmanifest",
    ".webp",
    ".woff",
    ".woff2",
    ".wasm",
}
_VITE_HASH_RE = re.compile(r"[A-Za-z0-9_$-]{6,}")


def _is_frontend_file_request(asset_path: str) -> bool:
    return asset_path.startswith("assets/") or Path(asset_path).suffix.lower() in _FRONTEND_FILE_SUFFIXES


def _stable_asset_alias(asset_path: str) -> str | None:
    """Resolve a stale Vite hash name to the current deploy-safe asset."""
    if not asset_path.startswith("assets/"):
        return None

    requested_name = Path(asset_path).name
    requested = Path(requested_name)
    if requested.suffix.lower() not in {".css", ".js"}:
        return None

    def matches_hash_alias(stable_name: str, previous_stem: str | None = None) -> bool:
        stable = Path(stable_name)
        if stable.suffix.lower() != requested.suffix.lower():
            return False
        prefix = f"{previous_stem or stable.stem}-"
        if not requested.stem.startswith(prefix):
            return False
        hash_token = requested.stem[len(prefix) :]
        return bool(_VITE_HASH_RE.fullmatch(hash_token))

    stable_entry = f"app{requested.suffix.lower()}"
    if matches_hash_alias(stable_entry, previous_stem="index"):
        candidate_path = Path("assets") / stable_entry
        if (_FRONTEND_DIST / candidate_path).is_file():
            return candidate_path.as_posix()

    assets_dir = _FRONTEND_DIST / "assets"
    if not assets_dir.is_dir():
        return None
    for stable_file in assets_dir.glob(f"*{requested.suffix.lower()}"):
        if stable_file.name.startswith("app."):
            continue
        if matches_hash_alias(stable_file.name):
            return (Path("assets") / stable_file.name).as_posix()
    return None


def _apply_frontend_security_headers(response):
    response.headers["Content-Security-Policy"] = _FRONTEND_CSP
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _send_frontend_file(asset_path: str, *, recovered_from: str | None = None):
    response = send_from_directory(_FRONTEND_DIST, asset_path, conditional=True)
    if asset_path.startswith("assets/"):
        # Entry and lazy-chunk names are stable across Render rolling deploys,
        # so they must be re-fetched rather than cached as immutable content.
        response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
    else:
        response.headers["Cache-Control"] = "public, max-age=3600"
    if recovered_from:
        response.headers["Content-Location"] = f"/{asset_path}"
        response.headers["X-Maverick-Asset-Recovery"] = "stable-alias"
    return _apply_frontend_security_headers(response)


def _serve_frontend(asset_path: str = ""):
    if asset_path.startswith("api/") or asset_path == "health" or asset_path.startswith("health/"):
        abort(404)
    if not _FRONTEND_DIST.is_dir():
        return jsonify({"ok": False, "error": "Frontend build is unavailable.", "error_code": "frontend_build_missing"}), 503

    requested = _FRONTEND_DIST / asset_path if asset_path else _FRONTEND_DIST / "index.html"
    if asset_path and requested.is_file():
        return _send_frontend_file(asset_path)

    if asset_path:
        stable_alias = _stable_asset_alias(asset_path)
        if stable_alias:
            # A tab opened during a rolling deploy can still request the prior
            # Vite hash. Serve the current stable entry/chunk with its real MIME
            # type so the UI recovers instead of receiving index.html as JS/CSS.
            return _send_frontend_file(stable_alias, recovered_from=asset_path)

    if asset_path and _is_frontend_file_request(asset_path):
        # Never return the SPA shell for a missing script, stylesheet, font, or
        # image. Returning HTML here is what triggers strict MIME-type failures.
        response = Response(status=404, mimetype="text/plain")
        response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
        return _apply_frontend_security_headers(response)

    response = send_from_directory(_FRONTEND_DIST, "index.html", conditional=True)
    response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
    return _apply_frontend_security_headers(response)


app.add_url_rule("/", endpoint="frontend_index", view_func=_serve_frontend, methods=["GET"])
app.add_url_rule("/<path:asset_path>", endpoint="frontend_asset", view_func=_serve_frontend, methods=["GET"])

if not security.config.production and env_bool("MAVERICK_PRINT_ROUTES", False):
    print(app.url_map)


@app.errorhandler(Exception)
def unexpected_backend_error(error):
    if isinstance(error, HTTPException):
        if error.code == 404 and str(getattr(error, "description", "")):
            return jsonify({"ok": False, "error": "Not found.", "error_code": "not_found"}), 404
        return error
    log_backend_exception("Unhandled backend request", error)
    return jsonify(
        frontend_safe_error(
            "The backend could not complete the request.",
            "internal_server_error",
        )
    ), 500


if __name__ == "__main__":
    host = os.getenv("MAVERICK_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("PORT", os.getenv("MAVERICK_PORT", "5000")))
    debug = not security.config.production and env_bool("MAVERICK_DEBUG", True)
    app.run(host=host, debug=debug, port=port, use_reloader=False)

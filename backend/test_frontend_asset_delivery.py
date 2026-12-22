from pathlib import Path

import main


def _write_frontend(tmp_path: Path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (tmp_path / "index.html").write_text("<main>Maverick</main>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('maverick')", encoding="utf-8")
    (assets / "app.css").write_text("body { margin: 0; }", encoding="utf-8")
    (assets / "PrototypeWebGLScene.js").write_text("export default {};", encoding="utf-8")


def test_missing_frontend_asset_does_not_fall_back_to_html(tmp_path, monkeypatch):
    _write_frontend(tmp_path)
    monkeypatch.setattr(main, "_FRONTEND_DIST", tmp_path)

    response = main.app.test_client().get("/assets/not-a-real-build.js")

    assert response.status_code == 404
    assert response.mimetype == "text/plain"
    assert b"<main>Maverick</main>" not in response.data
    assert response.headers["Cache-Control"].startswith("no-store")


def test_stable_assets_are_never_cached_as_immutable(tmp_path, monkeypatch):
    _write_frontend(tmp_path)
    monkeypatch.setattr(main, "_FRONTEND_DIST", tmp_path)

    response = main.app.test_client().get("/assets/app.js")

    assert response.status_code == 200
    assert response.mimetype in {"application/javascript", "text/javascript"}
    assert response.headers["Cache-Control"] == "no-store, max-age=0, must-revalidate"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_old_hashed_entry_assets_recover_to_current_stable_files(tmp_path, monkeypatch):
    _write_frontend(tmp_path)
    monkeypatch.setattr(main, "_FRONTEND_DIST", tmp_path)
    client = main.app.test_client()

    script = client.get("/assets/index-C5pZ_Yr1.js")
    stylesheet = client.get("/assets/index-B9_l5qDg.css")

    assert script.status_code == 200
    assert script.mimetype in {"application/javascript", "text/javascript"}
    assert b"console.log" in script.data
    assert script.headers["Content-Location"] == "/assets/app.js"
    assert script.headers["X-Maverick-Asset-Recovery"] == "stable-alias"
    assert stylesheet.status_code == 200
    assert stylesheet.mimetype == "text/css"
    assert stylesheet.headers["Content-Location"] == "/assets/app.css"


def test_old_hashed_lazy_chunk_recovers_to_stable_chunk(tmp_path, monkeypatch):
    _write_frontend(tmp_path)
    monkeypatch.setattr(main, "_FRONTEND_DIST", tmp_path)

    response = main.app.test_client().get("/assets/PrototypeWebGLScene-AbC_1234.js")

    assert response.status_code == 200
    assert response.headers["Content-Location"] == "/assets/PrototypeWebGLScene.js"
    assert b"export default" in response.data


def test_client_routes_still_receive_spa_shell(tmp_path, monkeypatch):
    _write_frontend(tmp_path)
    monkeypatch.setattr(main, "_FRONTEND_DIST", tmp_path)

    response = main.app.test_client().get("/projects/example/architecture")

    assert response.status_code == 200
    assert b"<main>Maverick</main>" in response.data
    assert response.headers["Cache-Control"] == "no-store, max-age=0, must-revalidate"

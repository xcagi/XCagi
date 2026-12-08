"""Exercise the explicit root asset routes and the SPA fallback with real files."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import spa_fallback
from app.fastapi_routes.domains.static import static_routes


@pytest.mark.parametrize("explicit_routes", [False, True], ids=["spa", "explicit"])
@pytest.mark.parametrize(
    ("filename", "media_type", "explicit_public"),
    [
        ("sw.js", "application/javascript", False),
        ("workflow-employee-docs.json", "application/json", False),
        ("workflow-employees.json", "application/json", True),
        ("vite.svg", "image/svg+xml", False),
        ("brand-xc-logo.jpg", "image/jpeg", False),
        ("brand-xc-logo.png", "image/png", False),
        ("ai-butler-female-avatar-v1.png", "image/png", True),
        ("ai-butler-male-avatar-v1.jpg", "image/jpeg", True),
    ],
)
def test_root_asset_lookup_order_and_missing_response(
    tmp_path, monkeypatch, explicit_routes, filename, media_type, explicit_public
):
    vue = tmp_path / "templates" / "vue-dist"
    public = tmp_path / "frontend" / "public"
    source_data = tmp_path / "frontend" / "src" / "data"
    for directory in (vue, public, source_data):
        directory.mkdir(parents=True)
    (vue / "index.html").write_text("<html>SPA</html>")
    monkeypatch.setattr(static_routes, "get_base_dir", lambda: str(tmp_path))
    monkeypatch.setattr(spa_fallback, "get_base_dir", lambda: str(tmp_path))
    app = FastAPI()
    if explicit_routes:
        app.include_router(static_routes.router)
    spa_fallback.register_spa_history_fallback(app)

    with TestClient(app) as client:
        url = "/" + filename
        missing = client.get(url)
        assert missing.status_code == 404
        assert missing.json()["success"] is False

        (source_data / filename).write_bytes(b"source")
        response = client.get(url)
        if filename == "workflow-employees.json":
            assert response.content == b"source"
        else:
            assert response.status_code == 404

        (public / filename).write_bytes(b"public")
        response = client.get(url)
        if not explicit_routes or explicit_public:
            assert response.content == b"public"
        else:
            assert response.status_code == 404

        (vue / filename).write_bytes(b"built")
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == media_type
        assert response.content == b"built"

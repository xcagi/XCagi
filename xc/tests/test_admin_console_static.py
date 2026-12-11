from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_app import static_mounts


def test_admin_console_static_serves_history_fallback(monkeypatch, tmp_path: Path) -> None:
    dist = tmp_path / "templates" / "admin-vue-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><title>XCMAX 服务器后台</title><div id="app"></div>',
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text("console.log('admin')", encoding="utf-8")
    monkeypatch.setattr(static_mounts, "get_base_dir", lambda: str(tmp_path))

    app = FastAPI()
    static_mounts.mount_admin_console_static(app)
    client = TestClient(app)

    login = client.get("/admin/login")
    asset = client.get("/admin/assets/app.js")

    assert login.status_code == 200
    assert "XCMAX 服务器后台" in login.text
    assert asset.status_code == 200
    assert "console.log('admin')" in asset.text


def test_admin_entry_is_not_cached_across_releases(monkeypatch, tmp_path: Path) -> None:
    dist = tmp_path / "templates" / "admin-vue-dist"
    assets = dist / "assets" / "js"
    assets.mkdir(parents=True)
    index = dist / "index.html"
    index.write_text('<script type="module" src="/admin/assets/js/index-old.js"></script>', encoding="utf-8")
    (assets / "index-old.js").write_text("export default 1", encoding="utf-8")
    monkeypatch.setattr(static_mounts, "get_base_dir", lambda: str(tmp_path))
    app = FastAPI()
    static_mounts.mount_admin_console_static(app)
    client = TestClient(app)
    routes = (
        "/admin", "/admin/", "/admin/index.html", "/admin/login",
        "/admin/employee-workbench", "/admin/workflow-employee-space",
        "/admin/duty-roster-graph?view=department",
    )
    for path in routes:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "index-old.js" in response.text

    # Reproduce a static entry swap without creating another application.
    (assets / "index-old.js").unlink()
    (assets / "index-new.js").write_text("export default 2", encoding="utf-8")
    index.write_text('<script type="module" src="/admin/assets/js/index-new.js"></script>', encoding="utf-8")
    for path in routes:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "index-new.js" in response.text
    assert client.get("/admin/assets/js/index-old.js").status_code == 404
    asset = client.get("/admin/assets/js/index-new.js")
    assert asset.status_code == 200
    assert asset.text == "export default 2"
    assert asset.headers.get("cache-control") != "no-store"

    index.unlink()
    missing = client.get("/admin/employee-workbench")
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store"

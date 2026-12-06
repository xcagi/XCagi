"""Optional domain routes preserve the first HTTP owner and the remaining methods."""

from collections import Counter

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import register_legacy_gap_routers
from app.http.route_inventory import iter_effective_routes


def test_optional_routes_preserve_first_owner_and_mount_the_remaining_methods_once():
    app = FastAPI()

    @app.get("/api/ai/config/approval", operation_id="active_approval_config")
    def approval_config():
        return {"source": "active"}

    register_legacy_gap_routers(app)
    register_legacy_gap_routers(app)
    routes = list(iter_effective_routes(app.routes))
    keys = Counter((method, route.path) for route in routes for method in route.methods or ())
    assert max(keys.values()) == 1
    path = "/api/ai/config/approval"
    assert keys[("POST", path)] == keys[("GET", path)] == 1
    assert keys[("POST", "/api/ai/parse-single")] == 1
    assert (
        next(r.endpoint for r in routes if r.path == path and "GET" in r.methods) is approval_config
    )
    with TestClient(app) as client:
        assert client.get(path).json() == {"source": "active"}
        assert client.post(path, json={}).status_code in {401, 403}
        schema = client.get("/openapi.json").json()
    assert schema["paths"][path]["get"]["operationId"] == "active_approval_config"
    assert "post" in schema["paths"][path]


def test_optional_domains_keep_the_host_active_conversation_and_add_their_other_routes(monkeypatch):
    from app.legacy.routes import legacy_compat

    app = FastAPI()
    legacy_compat._register_xcagi_compat_routes(app)

    def operations():
        return {
            (method, route.path): route.endpoint
            for route in iter_effective_routes(app.routes)
            for method in route.methods or ()
        }

    original = operations()
    key = ("GET", "/api/conversations/active")
    assert key in original
    monkeypatch.setenv("XCAGI_REGISTER_LEGACY_ROUTES", "0")
    legacy_compat._register_legacy_gap_if_enabled(app)
    assert operations() == original
    monkeypatch.setenv("XCAGI_REGISTER_LEGACY_ROUTES", "1")
    legacy_compat._register_legacy_gap_if_enabled(app)
    routes = list(iter_effective_routes(app.routes))
    assert [r.endpoint for r in routes if r.path == key[1] and key[0] in r.methods] == [
        original[key]
    ]
    assert operations()[("POST", "/api/ai/parse-single")].__module__.endswith(".excel_routes")

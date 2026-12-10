from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "ops" / "deploy" / "patch-nginx-aiopen-websocket.py"
)


def _module():
    spec = importlib.util.spec_from_file_location("patch_nginx_aiopen_websocket", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_patch_adds_exact_aiopen_location_with_websocket_upgrade() -> None:
    module = _module()
    source = """
server {
    listen 443 ssl;
    server_name www.xiu-ci.com;
    location ^~ /api/ {
        proxy_pass http://127.0.0.1:5100;
    }
}
""".lstrip()

    patched, changed = module.patch_text(source)

    assert changed is True
    assert patched.count("location = /api/aiopen/ws") == 1
    location = patched.split("location = /api/aiopen/ws {", 1)[1].split("\n}", 1)[0]
    assert "proxy_pass http://127.0.0.1:5100;" in location
    assert "proxy_http_version 1.1;" in location
    assert "proxy_set_header Upgrade $http_upgrade;" in location
    assert 'proxy_set_header Connection "upgrade";' in location
    assert "proxy_set_header Host $host;" in location
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in location
    assert "proxy_read_timeout 3600s;" in location
    assert "include /etc/nginx/snippets/security-headers.conf;" in location
    assert module.patch_text(patched)[0] == patched
    assert module.patch_text(patched)[1] is False


def test_patch_rejects_unexpected_existing_aiopen_location() -> None:
    module = _module()
    source = """
server {
    location = /api/aiopen/ws {
        proxy_pass http://127.0.0.1:5099;
    }
}
""".lstrip()

    with pytest.raises(ValueError, match="unexpected existing"):
        module.patch_text(source)

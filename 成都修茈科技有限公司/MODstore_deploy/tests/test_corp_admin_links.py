"""Direct links, asset publication and public data on the corporate site."""

from __future__ import annotations

import http.client
import json
import runpy
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT.parent
LINKS = runpy.run_path(str(ROOT / "scripts/fix-nginx-admin-links.py"))
PATCH = LINKS["patch"]
VHOSTS = """server {
    listen 127.0.0.1:PORT;
    server_name www.xiu-ci.com;
    location /admin/ { return 200 'admin'; }
    location / { return 301 https://xiu-ci.com$request_uri; }
}
server {
    listen 127.0.0.1:PORT;
    server_name xiu-ci.com;
    location /admin/ { return 200 'market'; }
    location /api/ { return 200 'api'; }
    location / { return 404; }
}
"""


def test_patch_is_idempotent_and_scoped():
    other = "server {\n    server_name unrelated.example;\n}\n"
    patched = PATCH(VHOSTS + other)
    assert PATCH(patched) == patched
    assert patched.endswith(other)
    assert patched.count(LINKS["BEGIN"]) == 2
    assert patched.count("location = /site/data/public-site.json") == 1
    for rule in ("^~ /site/data/", "= /site/data/public-site.json"):
        existing = VHOSTS.replace(
            "server_name xiu-ci.com;",
            "server_name xiu-ci.com;\n    location " + rule + " { return 404; }",
        )
        assert PATCH(existing).count("/site/data/") == 1
    assert patched.index("rewrite ") < patched.index("return 301")
    assert "location /api/ { return 200 'api'; }" in patched
    with pytest.raises(ValueError):
        PATCH(other)
    with pytest.raises(ValueError):
        PATCH(patched.replace(LINKS["END"], ""))


def test_invalid_config_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "site.conf"
    path.write_text(VHOSTS)
    calls = []

    def reject(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", reject)
    with pytest.raises(subprocess.CalledProcessError):
        LINKS["install"](path, reload=True)
    assert path.read_text() == VHOSTS
    assert calls == [["nginx", "-t"]]


def test_public_site_projection_and_publication(tmp_path):
    builder = SITE / "scripts/build_public_site.py"
    output = tmp_path / "site/data/public-site.json"
    build = [sys.executable, str(builder), "--output", str(output)]
    subprocess.run(build, check=True)
    subprocess.run([*build, "--check"], check=True)
    assert output.read_bytes() == (SITE / "site/data/public-site.json").read_bytes()
    data = json.loads(output.read_text())
    assert output.stat().st_mode & 0o777 == 0o644
    output.write_text("{}")
    assert subprocess.run([*build, "--check"], capture_output=True).returncode != 0
    plans = json.loads((SITE.parent / "xc/config/saas_plans.json").read_text())
    assert data["product"]["version"]
    assert data["pricing"]["trial"]["id"] == "saas-trial-30"
    assert [p["id"] for p in data["pricing"]["all_plans"]] == [p["id"] for p in plans["plans"]]
    workflow = (SITE.parent / ".github/workflows/corp-site-deploy.yml").read_text()
    updater = (ROOT / "scripts/xcmax-site-auto-update.sh").read_text()
    for source in (workflow, updater):
        assert "fix-nginx-admin-links.py" in source
        assert 'build_public_site.py" --output' in source
        assert "styles.css" in source and "assets/screenshots/hero-workforce.png" in source
    assert (
        "scripts/build_public_site.py" in (ROOT / "scripts/xcmax-immutable-release.sh").read_text()
    )
    assert (
        "evidence_assets.py" not in workflow
        and 'materialize_media_assets.mjs" marketing' not in workflow
    )
    assert workflow.index('rsync -a --checksum "${GIT_SITE}/assets/"') < workflow.index(
        "/*.html; do publish_file"
    )
    assert 'cmp "${GIT_SITE}/$asset" "$probe"' in workflow


@pytest.mark.skipif(not shutil.which("nginx"), reason="nginx is required for the HTTP integration")
def test_nginx_redirects_only_console_links(tmp_path):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    config = tmp_path / "nginx.conf"
    summary = tmp_path / "site/data/public-site.json"
    summary.parent.mkdir(parents=True)
    summary.write_bytes((SITE / "site/data/public-site.json").read_bytes())
    (summary.parent / "unrelated.json").write_text("{}")
    hosts = PATCH(VHOSTS.replace("PORT", str(port))).replace(
        "/root/成都修茈科技有限公司", str(tmp_path)
    )
    paths = "".join(
        f"{name}_temp_path {name};\n"
        for name in ("client_body", "proxy", "fastcgi", "scgi", "uwsgi")
    )
    config.write_text(
        "daemon off; master_process off; pid nginx.pid; error_log stderr; events {}\n"
        "http { access_log off;\n" + paths + hosts + "}\n"
    )
    args = ["nginx", "-p", str(tmp_path), "-c", str(config)]
    subprocess.run([*args, "-t"], check=True)
    process = subprocess.Popen(args)

    def get(host, path):
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            client.request("GET", path, headers={"Host": host})
            response = client.getresponse()
            return response.status, response.getheader("Location"), response.read()
        finally:
            client.close()

    try:
        for _ in range(100):
            try:
                get("xiu-ci.com", "/")
                break
            except ConnectionRefusedError:
                time.sleep(0.02)
        for route in (
            "employee-workbench",
            "workflow-employee-space",
            "duty-roster-graph",
            "market-overview",
        ):
            suffix = route + "?task=a%2Fb&employee=3"
            expected = "https://www.xiu-ci.com/admin/" + suffix
            for host in ("xiu-ci.com", "www.xiu-ci.com"):
                assert get(host, "/" + suffix)[:2] == (302, expected)
            assert get("xiu-ci.com", "/admin/" + suffix)[:2] == (302, expected)
            assert get("www.xiu-ci.com", "/admin/" + suffix) == (200, None, b"admin")
        assert get("xiu-ci.com", "/admin/database") == (200, None, b"market")
        assert get("xiu-ci.com", "/api/health") == (200, None, b"api")
        assert get("xiu-ci.com", "/site/data/public-site.json?v=1") == (
            200,
            None,
            summary.read_bytes(),
        )
        assert get("xiu-ci.com", "/site/data/unrelated.json")[0] == 404
        assert get("xiu-ci.com", "/employee-workbench.js")[0] == 404
    finally:
        process.terminate()
        process.wait(timeout=5)


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node is required for the browser event harness"
)
def test_homepage_asset_retries_are_bounded_and_keep_the_version():
    html = (SITE / "index.html").read_text()
    tag = '<script id="site-asset-recovery">'
    assert html.index(tag) < html.index('<link rel="stylesheet"')
    script = html.split(tag, 1)[1].split("</script>", 1)[0]
    harness = """
    const assert = require('node:assert/strict')
    const location = { origin: 'https://xiu-ci.com' }
    class HTMLLinkElement { rel = 'stylesheet'; isConnected = true }
    class HTMLImageElement { isConnected = true }
    let onError, retry
    const document = { addEventListener(name, fn, capture) {
      assert.equal(name, 'error'); assert.equal(capture, true); onError = fn
    }}
    function setTimeout(fn) { retry = fn }
    function failed(target) { retry = null; onError({ target }); return retry }
    """
    cases = """
    const css = new HTMLLinkElement()
    css.href = location.origin + '/styles.css?v=42'
    failed(css)()
    assert.equal(css.href, location.origin + '/styles.css?v=42&xc_retry=1')
    failed(css)()
    assert.equal(css.href, location.origin + '/styles.css?v=42&xc_retry=2')
    assert.equal(failed(css), null)
    const logo = new HTMLImageElement()
    logo.src = 'https://example.org/assets/logo.png'
    assert.equal(failed(logo), null)
    logo.src = location.origin + '/assets/logo.png'
    const late = failed(logo)
    logo.src = location.origin + '/assets/new.png'
    late()
    assert.ok(logo.src.endsWith('/new.png'))
    failed(logo)()
    assert.ok(logo.src.endsWith('/new.png?xc_retry=1'))
    """
    subprocess.run(["node", "-e", harness + script + cases], check=True)

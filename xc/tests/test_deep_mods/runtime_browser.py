"""Exercise an installed Mod through the desktop runtime SDK in Chromium."""

import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.responses import HTMLResponse, Response

XC = Path(__file__).resolve().parents[2]


def run_installed_workspace(workspace, tmp_path, mod_id, script):
    """Mount the signed JS and use the actual host SDK against a listening API."""
    import uvicorn

    node = shutil.which("node")
    browser = os.environ.get("CHROMIUM_EXECUTABLE_PATH") or shutil.which("chromium")
    frontend = XC / "frontend"
    if not node or not browser or not (frontend / "node_modules/playwright/package.json").exists():
        pytest.skip("Requires frontend npm dependencies and Chromium")
    if subprocess.run([browser, "--version"], capture_output=True).returncode:
        pytest.skip("Chromium launcher has no installed browser executable")
    sdk_file = tmp_path / "host-sdk.js"
    # The shell normally supplies these two account-store values. Keep the
    # actual runtime loader, request scoping, fetch and CSRF implementation.
    account = tmp_path / "account-store.js"
    account.write_text(
        "export const LS_MARKET_USER_JSON = 'runtime-browser-test'; "
        "export const getRuntimeTenantStorageScopeInput = () => ({tenantId: 1});"
    )
    subprocess.run(
        [
            str(frontend / "node_modules/.bin/esbuild"),
            "src/utils/runtimeModSdk.ts",
            "--bundle",
            "--format=esm",
            "--define:import.meta.env={}",
            "--alias:@=./src",
            f"--alias:@/api/marketAccount={account}",
            f"--alias:@/utils/tenantStorageScopeRuntime={account}",
            f"--outfile={sdk_file}",
        ],
        check=True,
        cwd=frontend,
    )

    @workspace.get("/host-sdk.js")
    def sdk():
        return Response(sdk_file.read_bytes(), media_type="text/javascript")

    @workspace.get("/")
    def shell():
        return HTMLResponse(
            """
<main id="mount"></main><script type="module">
import {loadRuntimeMod, createRuntimeModSdk} from '/host-sdk.js'
const response = await fetch('/api/mods/runtime/__MOD_ID__')
const {data} = await response.json()
const mod = await loadRuntimeMod(data)
const controller = new AbortController()
window.dispose = await mod.mount(document.querySelector('#mount'),
  createRuntimeModSdk(data, {path: data.routes[0].path, query:{}}, controller.signal, () => {}))
</script>""".replace("__MOD_ID__", mod_id)
        )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(workspace, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            runner = Path(__file__).with_name(script)
            subprocess.run([node, str(runner), url, browser], cwd=frontend, check=True, timeout=65)
        finally:
            server.should_exit = True
            thread.join(timeout=5)

import os
import subprocess
import sys
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "append_evolution_event.py"


def test_cli_uses_configured_deployment_and_ignores_adjacent_store(tmp_path):
    deployment = tmp_path / "installed"
    adjacent = tmp_path / "成都修茈科技有限公司" / "MODstore_deploy"
    for root in (deployment, adjacent):
        package = root / "modstore_server"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "evolution_ledger.py").write_text(
            "def append_event(event):\n    return {'origin': " + repr(root.name) + "}\n",
            encoding="utf-8",
        )
    env = dict(os.environ)
    env.pop("MODSTORE_DEPLOY_ROOT", None)
    command = [sys.executable, "-I", "-S", str(RUN), "--event", "example"]
    absent = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert absent.returncode != 0
    assert "MODSTORE_DEPLOY_ROOT" in absent.stderr
    env["MODSTORE_DEPLOY_ROOT"] = str(deployment)
    configured = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert configured.returncode == 0, configured.stderr
    assert '"origin": "installed"' in configured.stdout

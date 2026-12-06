"""service-topology SSOT 派生守卫：4 目标无漂移 + 源 schema 合法。

自包含（subprocess，不 import app），不触发 app.services 的预存循环导入。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

FHD = Path(__file__).resolve().parents[2]
SCRIPT = FHD / "scripts" / "dev" / "service_topology_ssot.py"
SOURCE = FHD / "config" / "service_topology.yaml"


def test_service_topology_targets_in_sync():
    """4 个派生产物与 service_topology.yaml 一致；漂移则失败并提示重生成。"""
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "check"],
        cwd=str(FHD),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        "service-topology 派生漂移，请运行 "
        "python scripts/dev/service_topology_ssot.py generate --apply\n"
        + result.stdout
        + result.stderr
    )


def test_service_topology_source_schema():
    """源文件必填字段齐全、端口在合法范围、public_urls 每条有 const_name。"""
    import yaml

    data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    public = data.get("public") or {}
    assert public.get("host"), "public.host 不能为空"
    assert public.get("scheme") in {"http", "https"}, "public.scheme 必须为 http/https"

    services = data.get("services") or {}
    assert services, "至少声明一个服务"
    for sid, svc in services.items():
        for key in ("listen_port", "nginx_upstream_port"):
            port = (svc or {}).get(key)
            if port is not None:
                assert isinstance(port, int) and 1 <= port <= 65535, f"{sid}.{key} 端口非法: {port}"

    for item in data.get("public_urls") or []:
        assert item.get("const_name"), "public_urls 条目缺 const_name"


def test_service_topology_generate_is_idempotent():
    """连跑两次 generate --apply 后 check 仍为 0（确定性输出，无抖动）。"""
    for _ in range(2):
        subprocess.run(
            [sys.executable, str(SCRIPT), "generate", "--apply"],
            cwd=str(FHD),
            capture_output=True,
            text=True,
        )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "check"],
        cwd=str(FHD),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="the development launcher requires Bash")
@pytest.mark.parametrize("postgres_ready", [True, False])
def test_local_web_and_desktop_processes_use_separate_data_roots(tmp_path, postgres_ready):
    scripts = tmp_path / "scripts/dev"
    scripts.mkdir(parents=True)
    launcher = scripts / "start-enterprise-dev.sh"
    shutil.copy(FHD / "scripts/dev" / launcher.name, launcher)
    shutil.copy(FHD / "scripts/dev/ensure_dev_proxy_bypass.sh", scripts)
    for directory in ("XCAGI", "frontend", "admin-console", "bin"):
        (tmp_path / directory).mkdir()
    (tmp_path / "frontend/package.json").write_text("{}")

    def executable(file, command):
        file.write_text("#!/bin/sh\n" + command + "\n")
        file.chmod(0o755)

    # Exercise the launcher with real files, without stopping processes or opening ports.
    executable(scripts / "stop-dev-ports.sh", "exit 0")
    for name, command in {
        "pg_isready": "exit 0" if postgres_ready else "exit 1",
        "lsof": "exit 1",
        "sleep": "exit 0",
        "npm": "exit 0",
        "curl": "echo 200",
        "python3": """case "$1" in
  run.py|run_fastapi.py) printf '%s\\n' "$XCAGI_DATA_DIR" "$DATABASE_URL" "$VECTOR_DB_URL" > "$CAPTURE/$1" ;;
  */e2e_supervise.py) [ "$2" = "--wait-web-port" ] && echo 42422 || exit 1 ;;
  -) exit 1 ;;
esac""",
    }.items():
        executable(tmp_path / "bin" / name, command)

    desktop, admin = tmp_path / "desktop data", tmp_path / "admin data"
    desktop_db = desktop / "data/xcagi.db"
    desktop_db.parent.mkdir(parents=True)
    with sqlite3.connect(desktop_db) as conn:
        conn.execute("CREATE TABLE private_desktop_record (id INTEGER)")
    original = desktop_db.read_bytes()
    pg_url = "postgresql://localhost/management"
    vector_url = "postgresql://localhost/vectors"
    subprocess.run(
        ["bash", str(launcher)],
        check=True,
        timeout=15,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CAPTURE": str(tmp_path),
            "XCAGI_DATA_DIR": str(desktop),
            "XCAGI_ADMIN_DATA_DIR": str(admin),
            "DATABASE_URL": pg_url,
            "VECTOR_DB_URL": vector_url,
        },
    )
    sqlite_url = f"sqlite:///{admin}/data/xcagi.db"
    assert (tmp_path / "run_fastapi.py").read_text().splitlines() == [str(desktop), "", ""]
    assert (tmp_path / "run.py").read_text().splitlines() == [
        str(admin),
        pg_url if postgres_ready else sqlite_url,
        vector_url if postgres_ready else sqlite_url,
    ]
    assert not (admin / "data/xcagi.db").exists(), "only the web backend initializes its database"
    assert desktop_db.read_bytes() == original

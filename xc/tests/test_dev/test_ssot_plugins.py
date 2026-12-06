"""SSOT plugin 适配器集成测。

验证每个适配器能正确调用现有脚本并返回退出码。
不 mock 现有脚本（真实集成），但用真实注册表。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def test_mods_adapter_run_check():
    """mods 适配器调用 mods_ssot.py check。"""
    from scripts.dev.ssot_plugins.mods import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "mods")
    code = run("check", d, dry_run=True)
    # 真实环境可能 0（一致）或 1（漂移），不应是 2/3（配置/执行错）
    assert code in (0, 1)


def test_ci_workflows_adapter_run_check():
    """现行根级 CI 工作流须通过校验。"""
    from scripts.dev.ssot_plugins.ci_workflows import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "ci-workflows")
    code = run("check", d, dry_run=True)
    assert code == 0


@pytest.mark.parametrize("content", [None, "jobs: {}", "on: [push]"])
def test_ci_workflow_rejects_missing_entry_trigger_or_jobs(tmp_path, monkeypatch, content):
    from scripts.dev.ssot_plugins import ci_workflows

    import shutil

    shutil.copytree(ci_workflows.WORKFLOWS, tmp_path, dirs_exist_ok=True)
    monkeypatch.setattr(ci_workflows, "WORKFLOWS", tmp_path)
    assert ci_workflows.check_drift() == 0
    target = tmp_path / "fhd-changelog-gate.yml"
    if content is None:
        target.unlink()
    else:
        target.write_text(content)
    assert ci_workflows.check_drift() == 1


def test_coverage_adapter_run_check():
    """coverage 适配器调用 coverage_ratchet.py --check。"""
    from scripts.dev.ssot_plugins.coverage import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "coverage")
    code = run("check", d, dry_run=True)
    assert code in (0, 1, 3)  # 3=无 coverage 数据时可能


def test_version_adapter_run_check():
    """version 适配器调用 verify_version_anchors.py。"""
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry
    from scripts.dev.ssot_plugins.version import run

    d = find_domain(load_registry(), "version")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_docs_ssot_adapter_run_check():
    """docs_ssot 适配器调用 docs_ssot_lint.py。"""
    from scripts.dev.ssot_plugins.docs_ssot import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "docs-ssot")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_host_account_contract_uses_product_files(tmp_path, monkeypatch):
    from scripts.dev.ssot_plugins import account_system

    assert account_system.check_drift(host_only=True) == 0
    monkeypatch.setattr(account_system, "LOGIN_ACTIONS", tmp_path / "missing.vue")
    assert account_system.check_drift(host_only=True) == 1


def test_account_sync_uses_only_an_explicit_store_package(tmp_path, monkeypatch):
    from scripts.dev.ssot_plugins import account_system

    legacy = tmp_path / "old" / "成都修茈科技有限公司" / "MODstore_deploy"
    legacy.mkdir(parents=True)
    monkeypatch.setenv("XCMAX_REPO", str(tmp_path / "old"))
    monkeypatch.delenv("MODSTORE_DEPLOY_ROOT", raising=False)
    monkeypatch.delenv("XCAGI_MODSTORE_CONTRACT_ROOT", raising=False)
    assert account_system.run("sync", {}, dry_run=False) == 1
    assert list(legacy.iterdir()) == []
    store = tmp_path / "store"
    (store / "modstore_server").mkdir(parents=True)
    monkeypatch.setenv("MODSTORE_DEPLOY_ROOT", str(store))
    assert account_system.run("sync", {}, dry_run=False) == 0
    mirrors = [store / relative for relative in account_system.COMMERCE_TERMS_MIRRORS]
    assert mirrors[0].read_bytes() == mirrors[1].read_bytes()
    assert list(legacy.iterdir()) == []


def test_account_system_uses_registration_handoff_and_license_catalog():
    """宿主交接到市场统一注册；价格档位由独立账号授权目录展示。"""
    from scripts.dev.ssot_plugins import account_system

    market = account_system.contract_root()
    for path in (account_system.LOGIN_ACTIONS, market / account_system.MARKET_REGISTER_VIEW):
        assert path.is_file()
        assert path not in account_system.BUDGET_FRONT_FILES
    assert (market / account_system.ACCOUNT_LICENSE_CATALOG).is_file()
    assert (market / account_system.ACCOUNT_LICENSE_VIEW).is_file()
    assert account_system.check_drift() == 0


@pytest.mark.parametrize(
    ("source_name", "required", "message"),
    [
        ("LOGIN_ACTIONS", "marketRegisterUrl", "缺少市场注册入口"),
        ("MARKET_REGISTER_VIEW", "创建 XCAGI 账号", "缺少注册流程文案"),
        ("ACCOUNT_LICENSE_CATALOG", "个人使用版", "缺少方案名称"),
    ],
)
def test_account_system_rejects_registration_and_catalog_drift(
    tmp_path, monkeypatch, capsys, source_name, required, message
):
    from scripts.dev.ssot_plugins import account_system

    source = getattr(account_system, source_name)
    if not source.is_absolute():
        source = account_system.contract_root() / source
    text = source.read_text(encoding="utf-8")
    assert required in text
    changed = tmp_path / source.name
    changed.write_text(text.replace(required, "removed-contract"), encoding="utf-8")
    monkeypatch.setattr(account_system, source_name, changed)

    assert account_system.check_drift() == 1
    assert f"{changed} {message}" in capsys.readouterr().out


def test_test_files_adapter_run_check():
    """test_files 适配器 lint tests/ 目录。"""
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry
    from scripts.dev.ssot_plugins.test_files import run

    d = find_domain(load_registry(), "test-files")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_deploy_scripts_adapter_run_check():
    """deploy_scripts 适配器 lint scripts/deploy/。"""
    from scripts.dev.ssot_plugins.deploy_scripts import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "deploy-scripts")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_deps_adapter_run_check():
    """deps 适配器比较 pyproject vs requirements*.txt。"""
    from scripts.dev.ssot_plugins.deps import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "deps")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_error_codes_adapter_run_check():
    """error_codes 适配器 lint error_codes.py 自洽性。"""
    from scripts.dev.ssot_plugins.error_codes import run
    from scripts.dev.ssot_plugins.plugin_base import find_domain, load_registry

    d = find_domain(load_registry(), "error-codes")
    code = run("check", d, dry_run=True)
    assert code in (0, 1)


def test_all_adapters_conform_to_protocol():
    """所有 enabled 域的 check 命令可被 shlex 解析。"""
    import shlex

    from scripts.dev.ssot_plugins.plugin_base import load_registry

    for d in load_registry(enabled_only=True):
        cmd = d.get("check")
        assert cmd, f"{d['name']} 缺 check 命令"
        argv = shlex.split(cmd)
        assert len(argv) >= 1, f"{d['name']} check 命令解析为空"


def test_mobile_tri_platform_accepts_exact_typed_router_composition():
    from scripts.dev.ssot_plugins.mobile_tri_platform import _has_mobile_router_composition

    assert _has_mobile_router_composition("_mobile_router.include_router(extension_router)")
    assert _has_mobile_router_composition(
        "cast(APIRouter, _mobile_router).include_router(extension_router)"
    )


def test_mobile_tri_platform_rejects_missing_or_misdirected_router_composition():
    from scripts.dev.ssot_plugins.mobile_tri_platform import _has_mobile_router_composition

    assert not _has_mobile_router_composition("extension_router = APIRouter()")
    assert not _has_mobile_router_composition(
        "cast(APIRouter, _mobile_router).include_router(other_router)"
    )
    assert not _has_mobile_router_composition(
        "cast(OtherRouter, _mobile_router).include_router(extension_router)"
    )


def test_mobile_tri_platform_does_not_accept_composition_from_another_module(tmp_path, monkeypatch):
    from scripts.dev.ssot_plugins import mobile_tri_platform

    wrong_module = tmp_path / "wrong_module.py"
    wrong_module.write_text(
        "cast(APIRouter, _mobile_router).include_router(extension_router)\n",
        encoding="utf-8",
    )
    declared_module = tmp_path / "mobile_api_extensions.py"
    declared_module.write_text(
        "extension_router = APIRouter()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mobile_tri_platform, "FASTAPI_MOBILE_EXT", declared_module)
    errors: list[str] = []

    mobile_tri_platform._check_unified_stack(errors)

    assert any("mobile_api_extensions.py 缺少移动路由组合" in error for error in errors)

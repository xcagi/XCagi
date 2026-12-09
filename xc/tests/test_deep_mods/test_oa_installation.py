"""Verify public package classification, SDK compatibility and a signed install lifecycle."""

import json
from pathlib import Path

from app.db.models.user import Session as LoginSession
from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.infrastructure.mods.mod_manager import _register_single_mod_http_routes
from app.mod_sdk import oa_workspace
from app.mod_sdk.host_profile import get_protected_client_mod_ids
from app.mod_sdk.industry_baseline import (
    build_industry_baseline_plan,
    is_new_industry_choice_allowed,
)
from app.mod_sdk.industry_seed import open_industry_seed_mod_ids
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    _authenticated,
)
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    uninstall_client as uninstall_client,
)
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    upload_manager as upload_manager,
)

MOD = "xcagi-oa"
XC = Path(__file__).resolve().parents[2]
SOURCE = XC / "mods" / "system" / MOD


def test_optional_office_system_requires_compatible_host(monkeypatch):
    baseline = json.loads((XC / "config/industry_baseline.json").read_text())
    assert MOD in baseline["system_mod_ids"]
    assert MOD in get_protected_client_mod_ids()
    assert MOD not in open_industry_seed_mod_ids()
    assert MOD not in build_industry_baseline_plan("通用")["required_mod_ids"]
    assert not is_new_industry_choice_allowed(MOD, None)
    package = parse_manifest(str(SOURCE))
    assert package and validate_dependencies(package, [])
    monkeypatch.setattr(oa_workspace, "OA_WORKSPACE_API_VERSION", 2)
    assert not validate_dependencies(package, [])


def test_signed_office_install_read_revoke_and_remove(
    mod_accounts, signed_runtime_mod, upload_manager, uninstall_client
):
    client = uninstall_client
    headers = _authenticated(client, "mod-session-1")

    def grant(entitlements):
        with mod_accounts.sessions.begin() as db:
            db.query(LoginSession).filter_by(
                session_id="mod-session-1"
            ).one().entitled_mod_ids_json = json.dumps(entitlements)

    grant([MOD])
    path = f"/api/mod/{MOD}/requests"
    assert client.get(path).status_code == 404
    archive, _, _ = signed_runtime_mod.build_package(mod_id=MOD, source=SOURCE)
    with Path(archive).open("rb") as stream:
        uploaded = client.post(
            "/api/mod-store/upload",
            params={"activate": "true"},
            headers=headers,
            files={"file": (Path(archive).name, stream, "application/zip")},
        )
    assert uploaded.status_code == 200 and uploaded.json()["success"], uploaded.text
    assert _register_single_mod_http_routes(client.app, upload_manager, MOD)
    assert client.get(path).json()["pagination"]["total"] == 0
    runtime = client.get(f"/api/mods/runtime/{MOD}").json()["data"]
    assert runtime["routes"][0]["path"] == f"/mod/{MOD}/workspace"
    asset = runtime["entry_url"]
    assert client.get(asset).status_code == 200
    grant([])
    assert client.get(asset).status_code == client.get(path).status_code == 403
    grant([MOD])
    removed = client.post("/api/mod-store/uninstall", json={"mod_id": MOD}, headers=headers)
    assert removed.status_code == 200 and removed.json()["success"], removed.text
    assert client.get(path).status_code == 404

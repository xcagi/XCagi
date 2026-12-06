"""mod_sdk decoupling_progress 单测。"""

from __future__ import annotations

from app.mod_sdk.decoupling_progress import build_decoupling_progress_payload


def test_build_decoupling_progress_payload_shape():
    payload = build_decoupling_progress_payload(installed_mod_ids=[])
    assert payload["schema_version"] == 1
    assert payload["progress_percent"] == 100
    assert payload["adcdfg_complete"] is True
    assert isinstance(payload["milestones"], list)
    assert payload["milestones_total"] == len(payload["milestones"])
    assert "bridges" in payload
    assert "pages" in payload
    assert "repositories" in payload


def test_build_decoupling_progress_generic_pack_flag():
    from app.mod_sdk.platform_shell import GENERIC_HOST_MOD_IDS

    payload = build_decoupling_progress_payload(installed_mod_ids=list(GENERIC_HOST_MOD_IDS))
    assert payload["generic_pack_installed"] is True


def test_lan_status_uses_same_registry_as_bridge(monkeypatch):
    from app.application.lan_app_service import list_lan_facade_registry
    from app.mod_sdk import host_services

    assert host_services.list_lan_facade_registry is list_lan_facade_registry
    monkeypatch.setenv("XCAGI_LAN_VIA_MOD", "yes")
    for disabled, expected in (("0", True), ("1", False)):
        monkeypatch.setenv("XCAGI_DISABLE_LAN_MOD", disabled)
        registry = host_services.list_lan_facade_registry()
        payload = build_decoupling_progress_payload(installed_mod_ids=[])
        assert payload["bridges"]["lan"] == registry
        assert registry["execution_via_mod_facade"] is expected
        assert registry["endpoint_count"] == len(registry["endpoints"]) == 20
        assert "GET /lan/status" in registry["endpoints"]

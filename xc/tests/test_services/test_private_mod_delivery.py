"""客户私有 Mod 双轨交付状态与版本比较测试。"""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from app.application import private_mod_delivery_app as delivery
from app.application.private_mod_delivery_sync import apply_private_mod_delivery as sync_apply


def _use_temp_state(monkeypatch, tmp_path):
    state_path = tmp_path / "private-mod-state.json"
    monkeypatch.setattr(
        "app.application.private_mod_delivery_state._state_path", lambda: state_path
    )
    return state_path


def _advance(scope, mod_id, track, *statuses, note=""):
    project = None
    for status in statuses:
        project = delivery.set_track_status(
            scope, mod_id, track, status, note=note if status == statuses[-1] else ""
        )
    return project


def test_private_mod_tracks_are_independent(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)

    project = delivery.project_state("market:7", "customer-mod", name="客户 Mod")
    assert project["tracks"]["modules"]["status"] == "production"
    assert project["tracks"]["employees"]["status"] == "production"
    assert delivery.overall_status(project) == "production"

    project = _advance(
        "market:7",
        "customer-mod",
        "modules",
        "testing",
        "acceptance",
        "delivered",
        note="侧栏验收通过",
    )
    assert project["tracks"]["modules"]["status"] == "delivered"
    assert project["tracks"]["employees"]["status"] == "production"
    assert delivery.overall_status(project) == "partial"

    project = _advance("market:7", "customer-mod", "employees", "testing", "acceptance")
    assert project["tracks"]["employees"]["status"] == "acceptance"
    assert delivery.overall_status(project) == "acceptance"
    assert delivery.stage_label("employees", "delivered") == "已上岗"


def test_private_mod_business_alias_maps_to_modules(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    project = delivery.set_track_status("market:7", "customer-mod", "business", "testing")
    assert "business" not in project["tracks"]
    assert project["tracks"]["modules"]["status"] == "testing"


def test_private_mod_node_progress_rolls_up_track(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "testing",
        note="进入测试",
    )
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "acceptance",
    )
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "delivered",
        note="考勤表转化完成",
    )
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "personnel",
        "testing",
    )
    project = delivery.project_state("market:7", "taiyangniao-pro")
    assert project["tracks"]["modules"]["nodes"]["attendance-convert"]["status"] == "delivered"
    assert project["tracks"]["modules"]["status"] == "testing"

    attached = delivery.attach_track_nodes(
        project,
        {
            "modules": [
                {"id": "attendance-convert", "label": "考勤表转化"},
                {"id": "personnel", "label": "人员管理"},
            ],
            "employees": [{"id": "attendance_ai", "label": "考勤ai助手"}],
        },
    )
    assert attached["modules"][0]["status"] == "delivered"
    assert attached["modules"][0]["next_stages"] == []
    assert attached["modules"][1]["next_stages"] == ["acceptance", "rework"]
    assert attached["employees"][0]["status"] == "production"
    assert "timeline" in attached["modules"][0]


def test_private_mod_rework_note_surfaces_on_attached_node(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "testing",
    )
    delivery.set_node_status(
        "market:7",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "rework",
        note="[客服工单 CR-7-0001] 部门列错位",
    )
    project = delivery.project_state("market:7", "taiyangniao-pro")
    attached = delivery.attach_track_nodes(
        project,
        {"modules": [{"id": "attendance-convert", "label": "考勤表转化"}], "employees": []},
    )
    assert attached["modules"][0]["status"] == "rework"
    assert attached["modules"][0]["timeline"][-1]["note"].startswith("[客服工单")
    assert "rework" in attached["modules"][0]["next_stages"] or attached["modules"][0][
        "next_stages"
    ] == ["testing"]


def test_private_mod_stage_transition_rejects_skip(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    try:
        delivery.set_node_status(
            "market:7",
            "taiyangniao-pro",
            "modules",
            "attendance-convert",
            "delivered",
        )
        raise AssertionError("should reject skip")
    except ValueError as exc:
        assert "不可从" in str(exc)


def test_private_mod_state_is_account_scoped(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)

    delivery.set_track_status("market:7", "customer-mod", "modules", "testing")
    other_account = delivery.project_state("market:8", "customer-mod")

    assert other_account["tracks"]["modules"]["status"] == "production"
    assert (
        delivery.project_state("market:7", "customer-mod")["tracks"]["modules"]["status"]
        == "testing"
    )


def test_private_mod_delivery_snapshot_round_trips_for_management_view(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)

    _advance("market:7", "customer-mod", "employees", "testing", "rework", note="补充回归用例")
    snapshot = delivery.export_account_state("market:7")
    delivery.apply_account_state("market:8", snapshot)

    projects = delivery.account_projects("market:8", ["customer-mod"])
    assert projects[0]["tracks"]["employees"]["status"] == "rework"
    assert projects[0]["tracks"]["employees"]["timeline"][-1]["note"] == "补充回归用例"


def test_merge_orphan_local_delivery_into_market_scope(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    # 模拟企业端曾误写入 local:default
    delivery.set_node_status(
        "local:default",
        "taiyangniao-pro",
        "modules",
        "attendance-convert",
        "testing",
    )
    delivery.merge_orphan_local_delivery_into_market("market:29", {"taiyangniao-pro"})
    market = delivery.project_state("market:29", "taiyangniao-pro")
    assert market["tracks"]["modules"]["nodes"]["attendance-convert"]["status"] == "testing"
    orphan = delivery.account_projects("local:default", ["taiyangniao-pro"])
    assert orphan[0]["tracks"]["modules"].get("nodes", {}) == {} or "attendance-convert" not in (
        orphan[0]["tracks"]["modules"].get("nodes") or {}
    )


def test_private_mod_version_comparison_handles_common_versions():
    assert delivery.is_newer_version("v1.10.0", "1.9.9") is True
    assert delivery.is_newer_version("1.2.0", "v1.2.0") is False
    assert delivery.version_key("1.2.0") < delivery.version_key("1.2.0-beta")


# --------------------------------------------------------------------------- #
# apply_private_mod_delivery（inbox 应用器）— private_mod_delivery_sync.py
# --------------------------------------------------------------------------- #


def test_sync_apply_ignores_non_dict_payload(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    sync_apply({"payload": ["not", "a", "dict"]})  # 非 dict → 直接返回
    sync_apply({"payload": None})  # 空 payload → 直接返回
    # 未应用任何快照 → 项目保持默认 production
    project = delivery.project_state("market:7", "customer-mod")
    assert project["tracks"]["modules"]["status"] == "production"


def test_sync_apply_requires_entity_id(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    # 无 market_user_id 也无 entity_id → 直接返回
    sync_apply({"payload": {"username": "alice", "projects": {}}})
    project = delivery.project_state("market:7", "customer-mod")
    assert project["tracks"]["modules"]["status"] == "production"


def test_sync_apply_applies_snapshot_to_market_scope(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    sync_apply(
        {
            "payload": {
                "market_user_id": 7,
                "username": "alice",
                "projects": {
                    "customer-mod": {
                        "name": "客户 Mod",
                        "tracks": {
                            "modules": {"status": "testing", "nodes": {}},
                            "employees": {"status": "production", "nodes": {}},
                        },
                    }
                },
            }
        }
    )
    project = delivery.project_state("market:7", "customer-mod")
    assert project["tracks"]["modules"]["status"] == "testing"
    assert project["tracks"]["employees"]["status"] == "production"


def test_sync_apply_falls_back_to_entity_id(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    sync_apply(
        {
            "entity_id": "8",
            "payload": {
                "projects": {
                    "customer-mod": {
                        "name": "客户 Mod",
                        "tracks": {
                            "modules": {"status": "acceptance", "nodes": {}},
                            "employees": {"status": "production", "nodes": {}},
                        },
                    }
                }
            },
        }
    )
    project = delivery.project_state("market:8", "customer-mod")
    assert project["tracks"]["modules"]["status"] == "acceptance"


def test_sync_apply_swallows_invalid_entity_id(monkeypatch, tmp_path):
    _use_temp_state(monkeypatch, tmp_path)
    # market_user_id 非法 int → int() 抛 ValueError，属 OPERATIONAL_ERRORS，被吞掉
    sync_apply({"payload": {"market_user_id": "not-an-int", "projects": {}}})
    project = delivery.project_state("market:7", "customer-mod")
    assert project["tracks"]["modules"]["status"] == "production"

@pytest.mark.parametrize(
    "fault",
    [errno.EIO, errno.EACCES, b"!", b"[]", b'{"accounts":[]}', b"\xff"],
    ids=["eio", "permission", "json", "root-shape", "accounts-shape", "encoding"],
)
def test_unreadable_state_cannot_be_replaced_or_exported(monkeypatch, tmp_path, fault):
    path = _use_temp_state(monkeypatch, tmp_path)
    for scope in ("market:7", "market:8"):
        _advance(
            scope, "customer-mod", "modules", "testing", "acceptance", "delivered", note=scope
        )
    original = path.read_bytes()
    if isinstance(fault, bytes):
        path.write_bytes(fault)
    preserved = path.read_bytes()
    read_text = Path.read_text

    def fail_read(self, *args, **kwargs):
        if self == path and isinstance(fault, int):
            raise OSError(fault, "fixture read error")
        return read_text(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fail_read)
        operations = (
            lambda: delivery.project_state("market:7", "customer-mod"),
            lambda: delivery.set_track_status("market:7", "customer-mod", "modules", "testing"),
            lambda: delivery.set_node_status(
                "market:7", "customer-mod", "modules", "node", "testing"
            ),
            lambda: delivery.apply_account_state("market:7", {"projects": {"customer-mod": {}}}),
            lambda: delivery.merge_orphan_local_delivery_into_market("market:7", {"customer-mod"}),
            lambda: delivery.export_account_state("market:7"),
        )
        for operation in operations:
            with pytest.raises(OSError):
                operation()
            assert path.read_bytes() == preserved
    path.write_bytes(original)
    for scope in ("market:7", "market:8"):
        track = delivery.project_state(scope, "customer-mod")["tracks"]["modules"]
        assert track["status"] == "delivered"
        assert track["timeline"][-1]["note"] == scope


def test_sync_read_failure_returns_error_without_overwrite(monkeypatch, tmp_path):
    path = _use_temp_state(monkeypatch, tmp_path)
    path.write_bytes(b'{"accounts": []}')
    original = path.read_bytes()
    error = sync_apply({"entity_id": "7", "payload": {"projects": {"customer-mod": {}}}})
    assert error == "OSError"
    assert path.read_bytes() == original

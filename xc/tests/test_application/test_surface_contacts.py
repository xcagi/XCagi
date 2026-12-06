"""surface_contacts 解析器守卫:手机端固定联系人按端组成。"""

from __future__ import annotations

from app.application import surface_contacts
from app.mod_sdk import assistant_ssot


def _kinds(entries):
    return [e["kind"] for e in entries]


def test_mobile_enterprise_composition():
    r = surface_contacts.mobile_fixed_contacts("enterprise")
    assert r["side"] == "enterprise"
    assert r["top"][0]["name"] == "小C"
    # 平台员工之前: 小C助理 + 专属客服
    assert _kinds(r["top"]) == ["assistant", "dedicated_cs"]
    # 超级员工仅管理端开放：企业端固定区不含 super
    assert _kinds(r["bottom"]) == []


def test_mobile_admin_has_no_dedicated_cs():
    r = surface_contacts.mobile_fixed_contacts("admin")
    assert r["side"] == "admin"
    assert _kinds(r["top"]) == ["assistant"]
    contact = r["top"][0]
    assert (contact["name"], contact["avatar"]) == ("小X", "X")
    assert (contact["id"], contact["route"], contact["backend"]) == (
        "assistant",
        "assistant_chat",
        "assistant",
    )
    assert _kinds(r["bottom"]) == ["super", "super"]
    all_kinds = _kinds(r["top"]) + _kinds(r["bottom"])
    assert "dedicated_cs" not in all_kinds


def test_xiaoc_not_conflated_with_dedicated_cs():
    """小C助理(智能对话) 与 专属客服 路由/后端必须不同。"""
    r = surface_contacts.mobile_fixed_contacts("enterprise")
    by_kind = {e["kind"]: e for e in r["top"]}
    assert by_kind["assistant"]["name"] == "小C"
    assert by_kind["assistant"]["route"] == "assistant_chat"
    assert by_kind["dedicated_cs"]["route"] == "cs"
    assert by_kind["assistant"]["route"] != by_kind["dedicated_cs"]["route"]
    assert by_kind["assistant"]["backend"] != by_kind["dedicated_cs"]["backend"]


def test_super_employees_admin_only():
    # 超级员工仅管理端开放：admin 端有,enterprise 端无。
    admin = surface_contacts.mobile_fixed_contacts("admin")
    admin_super = {e["id"] for e in admin["bottom"] if e["kind"] == "super"}
    assert admin_super == {"claude-super-employee", "codex-super-employee"}

    ent = surface_contacts.mobile_fixed_contacts("enterprise")
    ent_super = {e["id"] for e in ent["bottom"] if e["kind"] == "super"}
    assert ent_super == set()


def test_unknown_side_defaults_enterprise():
    r = surface_contacts.mobile_fixed_contacts("garbage")
    assert r["side"] == "enterprise"
    assert r["top"][0]["name"] == "小C"


def test_existing_install_keeps_one_contact_for_both_display_names(monkeypatch):
    old = dict(assistant_ssot.xiaoc())
    old.pop("management_display")
    old["display_name"] = "小C助理"
    old_doc = {
        "assistants": {"xiaoc": old},
        "contact_kinds": {"assistant": {"tier": "assistant", "is_employee_tier": True}},
    }
    monkeypatch.setattr(assistant_ssot, "load_ai_workforce_document", lambda: old_doc)
    assert assistant_ssot.contact_kinds()["assistant"]["is_employee_tier"] is False
    assert assistant_ssot.xiaoc_display_name() == "小C"
    assert assistant_ssot.assistant_display_for_side("admin")["display_name"] == "小X"
    assert assistant_ssot.xiaoc()["id"] == old["id"]

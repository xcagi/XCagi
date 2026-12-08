"""Current group membership after duty employees are retired."""

from unittest.mock import AsyncMock

import pytest

from app.application.ai_group_chat_service import AiGroupChatService


@pytest.mark.parametrize("mode", ["admin", "enterprise"])
def test_retired_employee_cannot_be_selected_or_invited(tmp_path, mode):
    employees = [
        {"employee_id": "artifact-generator", "department_key": "prod_mod"},
        {"employee_id": "store-artifact-generator", "department_key": "prod_mod"},
    ]
    svc = AiGroupChatService(storage_root=tmp_path, employee_loader=lambda: employees, mode=mode)
    group = svc.create_group(user_id=1, name="项目群")
    assert {m["employee_id"] for m in svc.list_member_candidates()} == {"store-artifact-generator"}
    with pytest.raises(ValueError, match="岗位已退役"):
        svc.add_member(
            user_id=1, group_id=group["id"], member={"employee_id": " ARTIFACT-GENERATOR "}
        )
    result = svc.add_member(user_id=1, group_id=group["id"], member=employees[1])
    assert [m["employee_id"] for m in result["members"]] == [
        "xcagi-assistant",
        "store-artifact-generator",
    ]


async def test_old_group_excludes_retired_responder_and_keeps_past_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "group-chat-test")
    svc = AiGroupChatService(
        storage_root=tmp_path,
        completion_fn=AsyncMock(return_value={"success": True, "content": "收到"}),
    )
    group = svc.create_group(user_id=1, name="历史项目群")
    foreign = svc.create_group(user_id=2, name="另一账号的群")
    rows = svc._all_groups()
    for row in rows:
        row["members"].append({"employee_id": "artifact-generator", "name": "原产物生成岗"})
    svc._rewrite_groups(rows)
    historical = svc._message_row(
        user_id=1,
        group_id=group["id"],
        role="ai",
        sender_id="artifact-generator",
        sender_name="原产物生成岗",
        sender_avatar="",
        body="已归档的答复",
    )
    svc._append_messages([historical])
    # A returning client can post or update flags before reopening the room list.
    preview = svc.toggle_pinned(user_id=1, group_id=group["id"])
    assert [m["employee_id"] for m in preview["members"]] == ["xcagi-assistant"]
    assert preview["member_count"] == 1
    response = await svc.post_message(
        user_id=1, group_id=group["id"], text="进度如何？", mentions=["artifact-generator"]
    )
    assert all(m["sender_id"] != "artifact-generator" for m in response["messages"])
    assert [m["employee_id"] for m in svc.list_groups(user_id=1)[0]["members"]] == [
        "xcagi-assistant"
    ]
    history = svc.get_messages(user_id=1, group_id=group["id"])
    assert any(
        m["sender_id"] == "artifact-generator" and m["body"] == "已归档的答复" for m in history
    )
    assert svc._user_groups(2) == [next(row for row in rows if row["id"] == foreign["id"])]

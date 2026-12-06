"""JSONL encoder convergence must preserve the actual file contracts."""

import json

import pytest

from app.application import ai_group_chat_service, conversation_state_service, super_employee_service
from app.application.group_chat import storage
from app.infrastructure.tenant_scope import tenant_scope
from app.utils.path_io.json_records import encode_json_line


def test_consumers_share_one_encoder():
    assert conversation_state_service._safe_json_line is encode_json_line
    assert storage._safe_json_line is encode_json_line
    assert ai_group_chat_service._safe_json_line is encode_json_line
    assert super_employee_service._safe_json_line is encode_json_line


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"text": "中文\n第二行", "nested": [1, {"bool": False, "null": None}]},
        {"quote": '"', "backslash": "\\", "tabs": "\t"},
    ],
)
def test_record_bytes_preserve_legacy_format(payload, tmp_path):
    expected = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    path = tmp_path / "records.jsonl"
    path.write_bytes(encode_json_line(payload).encode("utf-8"))
    assert path.read_bytes() == expected.encode("utf-8")
    assert len(path.read_bytes().splitlines()) == 1
    assert json.loads(path.read_bytes()) == payload


def test_conversation_state_write_and_reopen(tmp_path):
    service = conversation_state_service.ConversationStateService(tmp_path)
    result = service.toggle_pinned(user_id=17, conversation_id="工作\n记录")
    reopened = conversation_state_service.ConversationStateService(tmp_path)
    assert reopened.get_state(user_id=17, conversation_id="工作\n记录") == result
    assert result["is_pinned"]
    assert reopened.get_all_states(user_id=18) == []
    raw = (tmp_path / "conversation_state.jsonl").read_bytes()
    assert raw == encode_json_line(result).encode("utf-8")


def test_group_append_rewrite_and_tenant_readback(tmp_path):
    with tenant_scope(101):
        repo = storage.GroupChatRepository(tmp_path)
        row = {"id": "组\n1", "user_id": 17, "members": [{"name": "小C"}]}
        repo.append_group(row)
        assert row["tenant_id"] == 101
        reopened = storage.GroupChatRepository(tmp_path)
        assert reopened.user_groups(17) == [row]
        assert reopened.user_groups(18) == []
        row["is_pinned"] = True
        reopened.rewrite_groups([row])
        assert storage.GroupChatRepository(tmp_path).user_groups(17) == [row]
        raw = (tmp_path / "ai_group_chat" / "groups.jsonl").read_bytes()
        assert raw == encode_json_line(row).encode("utf-8")
    with tenant_scope(102):
        assert storage.GroupChatRepository(tmp_path).user_groups(17) == []

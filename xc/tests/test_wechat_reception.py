from app.application.wechat_reception import build_wechat_prompt, clean_wechat_reply, generate_reply


def test_prompt_and_clean_reply():
    p = build_wechat_prompt("张三", "在吗", ["对方: 你好", "我: 在"], False)
    assert "张三" in p and "在吗" in p and "微信好友" in p
    assert clean_wechat_reply("```\n你好呀！  \n```") == "你好呀！"


import asyncio


def test_generate_reply_success(monkeypatch):
    async def fake_chat(request, body):
        assert body.source == "wechat_auto"
        assert body.context["conversation_id"].startswith("wechat-auto-")
        assert body.context["memory_capture_enabled"] is True
        assert body.context["memory_recall_query"] == "报价发我"
        assert "微信好友「张三」发来：报价发我" in body.context["memory_capture_message"]
        return {"success": True, "response": "  好的，明天发你  "}

    monkeypatch.setattr("app.application.ai_chat.compat.entry.execute_compat_chat", fake_chat)
    out = asyncio.run(generate_reply(object(), {"tenant_id": 1}, {"contact": "张三", "message": "报价发我"}))
    assert out["action"] == "send" and out["reply"] == "好的，明天发你"


def test_generate_reply_skip_empty():
    out = asyncio.run(generate_reply(object(), {}, {"message": "  "}))
    assert out["action"] == "skip"

import asyncio
import base64

import pytest
from fastapi import HTTPException

from modstore_server import market_employee_trial_api as trial


def test_trial_system_prompt_uses_employee_prompt_and_limits():
    manifest = {
        "employee_config_v2": {
            "cognition": {
                "agent": {
                    "system_prompt": "你负责处理上传的表格并输出结论。",
                    "behavior_rules": ["先核对字段", "再给出结果"],
                }
            }
        }
    }
    prompt = trial._trial_system_prompt(manifest, "表格处理员工", "处理 Excel")
    assert "表格处理员工" in prompt
    assert "你负责处理上传的表格并输出结论。" in prompt
    assert "先核对字段" in prompt
    assert "在线对话风格" in prompt
    assert "不要使用 Markdown 标题" in prompt
    assert "不能声称已经真实写出文件" in prompt


def test_trial_file_extract_accepts_text_data_url_and_limits_size():
    raw = "姓名,金额\n张三,100\n".encode("utf-8")
    payload = trial.TrialFilePayload(
        name="demo.csv",
        content_base64="data:text/csv;base64," + base64.b64encode(raw).decode("ascii"),
    )
    filename, text, truncated = asyncio.run(trial._extract_upload(payload))
    assert filename == "demo.csv"
    assert text == "姓名 | 金额\n张三 | 100"
    assert truncated is False

    oversized = trial.TrialFilePayload(
        name="big.txt",
        content_base64=base64.b64encode(b"x" * (trial._MAX_FILE_BYTES + 1)).decode("ascii"),
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(trial._extract_upload(oversized))
    assert exc.value.status_code == 400


def test_trial_reply_incomplete_retries_reasoning_only_cutoff():
    assert trial._trial_reply_incomplete(
        {"ok": False, "content": "", "finish_reason": "length", "reasoning_trace": "思考..."}
    )
    assert trial._trial_reply_incomplete({"ok": False, "content": "", "reasoning_trace": "思考..."})
    assert not trial._trial_reply_incomplete({"ok": True, "content": "结果", "finish_reason": "stop"})
    assert not trial._trial_reply_incomplete({"ok": False, "error": "network", "finish_reason": None})


def test_trial_rate_limit_blocks_after_quota(monkeypatch):
    monkeypatch.setattr(trial, "_TRIAL_TIMES", trial.defaultdict(list))
    for _ in range(trial._TRIAL_LIMIT):
        trial._trial_rate_allow("1.2.3.4")
    with pytest.raises(HTTPException) as exc:
        trial._trial_rate_allow("1.2.3.4")
    assert exc.value.status_code == 429
    trial._trial_rate_allow("5.6.7.8")

"""Long-task prompt deduplication keeps the frozen goal and changed input intact."""

import copy
import json

from app.application.agent_runtime.instructions import _input_text


def _goal(task, data):
    return {
        "request": {"text": task, "input_data": data},
        "scope": {"constraints": {"max_writes": 0}, "requested_deliverable": "核验报告"},
    }


def test_long_identical_request_and_data_are_sent_once_without_losing_authority():
    task = "逐项核对订单并保留全部否定约束。" * 100
    data = {"rows": [{"id": i, "description": f"订单记录{i}"} for i in range(100)]}
    goal = _goal(task, data)
    original = copy.deepcopy(goal)
    answers = [{"answer": "不可修改库存"}]
    prompt = _input_text(task, [], data, goal=goal, answers=answers)
    frozen = json.loads(prompt.split("\n\n", 1)[0].split("\n", 1)[1])
    assert frozen == {
        "request": task,
        "input_data": data,
        "answers": answers,
        "constraints": {"max_writes": 0},
        "requested_deliverable": "核验报告",
    }
    assert prompt.count(task) == 1
    assert prompt.count(json.dumps(data, ensure_ascii=False)) == 1
    assert "本轮用户请求：与上述宿主持久原始需求的 request 完全一致" in prompt
    assert "本轮附加数据：与上述宿主持久原始需求的 input_data 完全一致" in prompt
    assert goal == original
    legacy = (
        prompt.split("\n\n本轮附加数据：", 1)[0]
        + "\n\n本轮附加数据：\n"
        + json.dumps(data, ensure_ascii=False)
        + "\n\n本轮用户请求：\n"
        + task
    )
    assert len(prompt.encode("utf-8")) < len(legacy.encode("utf-8")) * 0.6


def test_changed_current_task_and_data_are_never_collapsed():
    task = "原始任务和约束。" * 100
    original_data = {"detail": "原始业务记录" * 100, "enabled": True}
    new_data = {**original_data, "enabled": 1}
    current = task + "追加独立核验。"
    prompt = _input_text(current, [], new_data, goal=_goal(task, original_data))
    assert "本轮用户请求：\n" + current in prompt
    assert "本轮附加数据：\n" + json.dumps(new_data, ensure_ascii=False) in prompt
    assert json.dumps(original_data, ensure_ascii=False) in prompt


def test_no_frozen_goal_and_small_inputs_remain_verbatim():
    task = "查询订单"
    data = {"id": 42}
    for goal in (None, _goal(task, data)):
        prompt = _input_text(task, [], data, goal=goal)
        assert "本轮用户请求：\n" + task in prompt
        assert "本轮附加数据：\n" + json.dumps(data, ensure_ascii=False) in prompt

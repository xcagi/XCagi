"""Resolve ``{{node_id.path}}`` step references before an agent step runs (#2288).

The planner sometimes writes parameters that point at an earlier step's output,
e.g. ``{{query_product.data_preview[0].id}}``. They are resolved against the
outputs of completed steps only when the reference names exactly one value; a
list with several rows is ambiguous and is never silently narrowed to its first
row. Anything left unresolved is reported so the step is refused before any
tool (and therefore any business write) is called.
"""

from __future__ import annotations

import re
import sys
from typing import Any

_FULL = re.compile(r"^\s*\{\{([^{}]+)\}\}\s*$")
_EMBEDDED = re.compile(r"\{\{([^{}]+)\}\}")
_TOKEN = re.compile(r"\[(\d+)\]|\.?([A-Za-z_\u4e00-\u9fff][\w\-\u4e00-\u9fff]*)")
_ALIASES = {"data_preview": "data", "rows": "data", "items": "data", "result": "data"}
_PREFIXES = ("node_outputs", "outputs", "steps", "nodes")
_NO_SELECTION = object()


class UnresolvedReference(ValueError):
    pass


class AmbiguousReference(UnresolvedReference):
    """前序结果有多条候选；携带候选行，供上层转为澄清而不是直接失败。"""

    def __init__(self, message: str, *, rows: list[Any], path: str) -> None:
        super().__init__(message)
        self.rows = rows
        self.path = path
        self.expected_type = ""


def validate_plan_references(value: Any, allowed_sources: set[str] | frozenset[str]) -> str | None:
    """Reject malformed or undeclared plan references before any tool can run."""
    allowed = {str(item) for item in allowed_sources}
    if isinstance(value, dict):
        for item in value.values():
            error = validate_plan_references(item, allowed)
            if error:
                return error
        return None
    if isinstance(value, list):
        for item in value:
            error = validate_plan_references(item, allowed)
            if error:
                return error
        return None
    if not isinstance(value, str) or ("{{" not in value and "}}" not in value):
        return None
    matches = list(_EMBEDDED.finditer(value))
    residue = _EMBEDDED.sub("", value)
    if not matches or "{{" in residue or "}}" in residue:
        return "参数引用格式无效"
    for match in matches:
        path = match.group(1).strip()
        try:
            tokens = _tokens(path)
        except UnresolvedReference:
            return "参数引用路径无效"
        source = tokens[0] if tokens else ""
        if len(tokens) < 2 or not isinstance(source, str):
            return "参数引用必须包含前序节点和结果字段"
        if source not in allowed:
            return f"参数引用的前序节点 {source} 未声明为直接依赖"
    return None


def host_reference_params(
    tool_id: str, action: str, params: dict[str, Any]
) -> tuple[dict[str, Any], list[tuple[tuple[Any, ...], dict[str, Any]]]]:
    """Separate the existing employee chain's own prior-node references from its host.

    Only valid references within the four-step chain are deferred. Its original
    runtime resolves them after each registered child, before the child tool's
    normal schema, permission and unresolved-reference gates.
    """
    if (tool_id, action) != ("employee", "execute"):
        return params, []
    input_params = params.get("input")
    nested = input_params if isinstance(input_params, dict) else {}
    if nested.get("continuity_action", params.get("continuity_action")) != "chain":
        return params, []
    location = ("input", "steps") if "steps" in nested else ("steps",)
    steps = nested.get("steps", params.get("steps"))
    if not isinstance(steps, list) or len(steps) != 4:
        return params, []
    from copy import deepcopy

    host = deepcopy(params)
    host_steps = host["input"]["steps"] if len(location) == 2 else host["steps"]
    if not isinstance(host_steps, list):
        return params, []
    allowed: set[str] = set()
    deferred = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("params"), dict):
            return params, []
        identity = str(step.get("step_id") or f"s{index + 1}")
        if identity in allowed or validate_plan_references(step["params"], allowed):
            return params, []
        allowed.add(identity)
        deferred.append(((*location, index, "params"), deepcopy(step["params"])))
        host_steps[index]["params"] = {}
    return host, deferred


def _tokens(path: str) -> list[str | int]:
    tokens: list[str | int] = []
    pos = 0
    while pos < len(path):
        match = _TOKEN.match(path, pos)
        if match is None or match.end() == pos:
            raise UnresolvedReference(f"无法识别的引用 {{{{{path}}}}}")
        index = match.group(1)
        if index is None:
            tokens.append(match.group(2))
        else:
            # [0] denotes a unique row, never a positional choice. Keep admission
            # and replay identical, even when Python limits integer conversion.
            if len(index) > sys.int_info.str_digits_check_threshold or int(index) != 0:
                raise UnresolvedReference("引用的下标无法唯一确定")
            tokens.append(0)
        pos = match.end()
    while len(tokens) > 1 and tokens[0] in _PREFIXES:
        tokens.pop(0)
    return tokens


def _single(rows: list[Any], path: str, selected_row: Any = _NO_SELECTION) -> Any:
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise UnresolvedReference(f"{{{{{path}}}}} 引用的前序结果为空")
    if selected_row is not _NO_SELECTION and any(row is selected_row for row in rows):
        return selected_row
    raise AmbiguousReference(
        f"{{{{{path}}}}} 引用的前序结果有 {len(rows)} 条，无法确定是哪一条",
        rows=rows,
        path=path,
    )


def _lookup(
    outputs: dict[str, Any],
    path: str,
    expected_type: str = "",
    *,
    selected_row: Any = _NO_SELECTION,
) -> Any:
    tokens = _tokens(path.strip())
    head = tokens[0] if tokens else ""
    if not isinstance(head, str) or head not in outputs:
        raise UnresolvedReference(f"{{{{{path}}}}} 引用的步骤 {head or '?'} 尚未完成")
    current: Any = outputs[head]
    for token in tokens[1:]:
        if isinstance(token, int):
            if not isinstance(current, list) or token != 0:
                raise UnresolvedReference(f"{{{{{path}}}}} 的下标无法唯一确定")
            current = _single(current, path, selected_row)
            continue
        for _ in range(3):
            if isinstance(current, list):
                current = _single(current, path, selected_row)
            elif isinstance(current, dict):
                key = token if token in current else _ALIASES.get(token, token)
                if key in current:
                    current = current[key]
                    break
                if "data" not in current:
                    raise UnresolvedReference(f"{{{{{path}}}}} 在前序结果中找不到字段 {token}")
                current = current["data"]
            else:
                raise UnresolvedReference(f"{{{{{path}}}}} 在前序结果中找不到字段 {token}")
        else:
            raise UnresolvedReference(f"{{{{{path}}}}} 在前序结果中找不到字段 {token}")
    if (expected_type == "array" and isinstance(current, list)) or (
        expected_type == "object" and isinstance(current, dict)
    ):
        from copy import deepcopy

        return deepcopy(current)
    if isinstance(current, list):
        current = _single(current, path, selected_row)
    if current is None or current == "" or isinstance(current, (dict, list)):
        raise UnresolvedReference(f"{{{{{path}}}}} 没有解析出具体值")
    return current


def substitute_selected_reference(value: str, path: str, selected: Any) -> Any:
    """Replace only the answered reference, preserving other text and placeholders."""
    full = _FULL.match(value)
    if full and full.group(1).strip() == path.strip():
        from copy import deepcopy

        return deepcopy(selected)
    if not any(match.group(1).strip() == path.strip() for match in _EMBEDDED.finditer(value)):
        raise UnresolvedReference("澄清目标引用已变化，请重新规划任务")
    return _EMBEDDED.sub(
        lambda match: str(selected) if match.group(1).strip() == path.strip() else match.group(0),
        value,
    )


def resolve_references(
    value: Any,
    outputs: dict[str, Any],
    problems: list[str],
    schema: dict[str, Any] | None = None,
    ambiguities: list[AmbiguousReference] | None = None,
) -> Any:
    """Return ``value`` with references substituted; unresolved ones go to ``problems``."""
    schema = schema or {}
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        return {
            k: resolve_references(v, outputs, problems, properties.get(k), ambiguities)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            resolve_references(v, outputs, problems, schema.get("items"), ambiguities)
            for v in value
        ]
    if not isinstance(value, str) or "{{" not in value:
        return value
    full = _FULL.match(value)
    try:
        if full:
            return _lookup(outputs, full.group(1), str(schema.get("type") or ""))
        return _EMBEDDED.sub(lambda m: str(_lookup(outputs, m.group(1))), value)
    except AmbiguousReference as exc:
        exc.expected_type = str(schema.get("type") or "")
        problems.append(str(exc))
        if ambiguities is not None:
            ambiguities.append(exc)
        return value
    except UnresolvedReference as exc:
        problems.append(str(exc))
        return value


def unresolved_placeholders(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [
            p
            for k, v in value.items()
            if k != "_runtime_context"
            for p in unresolved_placeholders(v)
        ]
    if isinstance(value, list):
        return [p for v in value for p in unresolved_placeholders(v)]
    return [value] if isinstance(value, str) and "{{" in value else []


def unresolved_message(step_label: str, problems: list[str]) -> str:
    detail = "；".join(dict.fromkeys(problems))[:400]
    return (
        f"步骤「{step_label}」的参数引用了前序结果但无法确定具体值（{detail}），"
        "本步骤未执行；此前已完成的步骤保持不变。请先核对原任务进度，再说明具体的产品、客户或仓库。"
    )


UNRESOLVED_CODE = "unresolved_param_reference"


def refuse_unresolved_step(run: Any, step: Any, node_outputs: dict[str, Any]) -> bool:
    """Resolve ``step.params`` in place; on failure fail the run without calling a tool.

    Runs before the confirmation gate, so the approval card and its grant hash
    cover the concrete values rather than the template text.
    """
    problems: list[str] = []
    from app.application.agent_orchestrator.tool_spec import build_tool_specs_v2

    spec = build_tool_specs_v2().get((step.tool_id, step.action))
    ambiguities: list[AmbiguousReference] = []
    host, deferred = host_reference_params(step.tool_id, step.action, dict(step.params or {}))
    resolved = resolve_references(
        host,
        node_outputs,
        problems,
        spec.input_schema if spec else None,
        ambiguities,
    )
    if not problems:
        problems = [f"无法识别的占位符 {p[:80]}" for p in unresolved_placeholders(resolved)]
    if not problems:
        for path, original in deferred:
            target = resolved
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = original
        if resolved != step.params:
            step.params = resolved
            run.add_event("step.references_resolved", f"步骤 {step.node_id} 参数引用已解析")
        return False
    mutating = str(getattr(step, "risk", "")) in {"medium", "high"} or any(
        token in str(step.action).lower()
        for token in ("create", "update", "delete", "write", "clear", "correct", "stock_in")
    )
    if ambiguities and mutating:
        from app.application.agent_orchestrator.clarification import (
            _ambiguous_field,
            pause_for_ambiguous_target,
        )

        ambiguity = ambiguities[0]
        destination = _ambiguous_field(step.params, ambiguity.path)
        try:
            projections = [
                _lookup(node_outputs, ambiguity.path, ambiguity.expected_type, selected_row=row)
                for row in ambiguity.rows[:20]
            ]
        except UnresolvedReference:
            projections = []
        if (
            destination
            and projections
            and pause_for_ambiguous_target(
                run,
                step,
                ambiguity.rows,
                field=str(destination[-1]),
                field_path=destination,
                reference=ambiguity.path,
                projections=projections,
            )
        ):
            return True
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    unsafe = []
    for completed in run.steps:
        if completed.status != "completed":
            continue
        spec = get_tool_action_spec(completed.tool_id, completed.action)
        if not (completed.idempotent and spec and spec.idempotent):
            unsafe.append(completed.step_id)
    if unsafe:
        run.metadata["non_retryable"] = True
        run.metadata["recovery"] = {
            "state": "manual_reconciliation_required",
            "error_code": UNRESOLVED_CODE,
            "step_ids": unsafe,
        }
    message = unresolved_message(step.description or step.node_id, problems)
    step.status = "failed"
    step.error = message
    step.output = {"success": False, "error_code": UNRESOLVED_CODE, "message": message}
    run.status = "failed"
    run.error = message
    run.final_output = {
        "node_outputs": dict(node_outputs),
        "failed_step_id": step.step_id,
        "error": message,
        "error_code": UNRESOLVED_CODE,
    }
    run.add_event(
        "step.reference_unresolved",
        message,
        {"step_id": step.step_id, "node_id": step.node_id, "problems": problems[:5]},
    )
    return True

"""Reviewed employee computations. A trial is never an execution grant."""

import json
from contextlib import closing
from time import perf_counter_ns

from app.application.agent_tool_contracts import Actor, ToolLifecycleError, _dumps, _redact, apply_arguments
from app.application.agent_tool_registry_store import (
    _audit, _bump, _connect, _ensure_principal, _tool_row, _tx, _version_row
)

def _calculate(steps, arguments):
    """Bounded dataflow over the existing dataframe tools. No user expressions."""
    import math

    from app.application.tools.safe_dataframe_query import _ARITHMETIC_OPERATORS, _COMPARE_OPERATORS

    ops = {
        op.__name__: op for op in (*_ARITHMETIC_OPERATORS.values(), *_COMPARE_OPERATORS.values())
    }
    values = dict(arguments)
    try:
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
            raise ValueError
        for index, step in enumerate(steps):
            if (
                not isinstance(step, list)
                or len(step) != 3
                or not all(isinstance(k, str) for k in step)
            ):
                raise ValueError
            op, left, right = step
            if op == "aggregate":
                import pandas as pd

                from app.application.tools.workflow_tools.excel_analysis import aggregate_frame

                column = values[left]
                if (
                    not isinstance(column, list)
                    or not 1 <= len(column) <= 512
                    or any(type(v) not in (int, float) or not abs(v) <= 2**43 for v in column)
                ):
                    raise ValueError
                metric = {"column": "value", "op": right}
                result = (
                    aggregate_frame(pd.DataFrame({"value": column}), {"metrics": [metric]})
                    .iat[0, 0]
                    .item()
                )
            else:
                a, b = values[left], values[right]
                if any(type(v) not in (int, float) or not abs(v) <= 2**53 - 1 for v in (a, b)):
                    raise ValueError
                result = ops[op](a, b)
            key = f"@{index}"
            if key in values or not math.isfinite(result) or abs(result) > 2**53 - 1:
                raise ValueError
            values[key] = result
        return result
    except (KeyError, ValueError, ArithmeticError, TypeError) as exc:
        raise ToolLifecycleError(
            "invalid_composition", "仅支持有限数值字段的受控运算和比较", 422
        ) from exc


def _grant(conn, actor, row, version):
    if (
        actor.role != "employee"
        or row["scope"] != "employee"
        or row["employee_id"] != actor.employee_id
        or version["id"] != row["current_version_id"]
    ):
        return None
    ids = conn.execute(
        """SELECT id FROM permissions WHERE tenant_id=? AND tool_id=? AND subject_type='employee'
        AND subject_id=? AND effect='grant' AND revoked_at IS NULL LIMIT 2""",
        (actor.tenant_id, row["id"], actor.employee_id),
    ).fetchall()
    return ids[0]["id"] if len(ids) == 1 else None


def _source(conn, actor, row, version, grant, source_id, *, approved=None):
    import hashlib

    if not grant or not isinstance(source_id, str) or version["tenant_id"] != actor.tenant_id:
        return None
    call = conn.execute(
        """SELECT * FROM calls WHERE tenant_id=? AND employee_id=? AND tool_id=?
        AND version_id=? AND id=? AND status='trial_completed'""",
        (actor.tenant_id, actor.employee_id, row["id"], version["id"], source_id),
    ).fetchone()
    if not call or not call["finished_at"] or not call["actor_id"] or not call["result_json"]:
        return None
    digest = hashlib.sha256(call["result_json"].encode()).hexdigest()
    if approved is not None and digest != approved.get("receipt_sha256"):
        return None
    saved = json.loads(call["result_json"])
    if (
        not isinstance(saved, dict)
        or saved.get("version_id") != version["id"]
        or saved.get("tool_id") != row["id"]
        or saved.get("execution_status") != "trial_completed"
        or saved.get("grant_id") != grant
        or saved.get("success") is not True
        or saved.get("call_id") != source_id
    ):
        return None
    args = apply_arguments(json.loads(version["schema_json"]), json.loads(call["args_json"]))
    if args != saved.get("validated") or _dumps(args) != _dumps(saved["validated"]) or (
        approved is None and _dumps(_calculate(saved["steps"], args)) != _dumps(saved["output"])
    ):
        return None
    return {
        "source_call_id": source_id,
        "receipt_sha256": digest,
        "grant_id": grant,
        "version_id": version["id"],
        "employee_id": actor.employee_id,
        "steps": saved["steps"],
    }


def _binding(conn, actor, row, version, grant):
    if not grant:
        return None
    event = conn.execute(
        """SELECT detail_json FROM events WHERE tenant_id=? AND tool_id=?
        AND kind='composition_approved' AND actor_role='admin' ORDER BY id DESC LIMIT 1""",
        (actor.tenant_id, row["id"]),
    ).fetchone()
    if event:
        try:
            detail = json.loads(event["detail_json"])
            if isinstance(detail,dict) and detail == _source(
                conn, actor, row, version, grant, detail.get("source_call_id"), approved=detail
            ):
                return detail
        except (ToolLifecycleError, ValueError, KeyError, TypeError):
            # A damaged original cannot confer execution rights.
            return None
    return None


def review_composition(actor, tool_id, body, *, preview=False):
    from app.application.agent_tool_lifecycle import _assert_invoke, _require_admin

    _require_admin(actor)
    with closing(_connect()) as conn, _tx(conn):
        row = _tool_row(conn, actor, tool_id)
        version = _version_row(conn, tool_id, row["current_version_id"])
        employee = Actor(actor.actor_id, "employee", row["employee_id"], actor.tenant_id)
        _assert_invoke(conn, employee, row, version)
        grant = _grant(conn, employee, row, version)
        detail = _source(conn, employee, row, version, grant, body.get("source_call_id"))
        if not detail:
            raise ToolLifecycleError("unverified_source", "原单证据无效", 409)
        saved = json.loads(
            conn.execute(
                "SELECT result_json FROM calls WHERE id=?", (body["source_call_id"],)
            ).fetchone()[0]
        )
        if preview:
            return {**detail, "arguments": saved["validated"], "output": saved["output"]}
        if set(body) != {
            "source_call_id",
            "version_id",
            "steps",
            "expected",
            "receipt_sha256",
        } or any(body[k] != detail[k] for k in ("version_id", "steps", "receipt_sha256")):
            raise ToolLifecycleError("unverified_source", "原单与审核内容不一致", 409)
        if _dumps(body["expected"]) != _dumps(saved["output"]):
            raise ToolLifecycleError("unexpected_result", "原单复算与审核预期不一致", 409)
        current = _binding(conn, employee, row, version, grant)
        if current and current != detail:
            raise ToolLifecycleError("review_conflict", "请先撤销旧授权", 409)
        if not current:
            _audit(conn, actor, "composition_approved", tool_id, detail)
    _bump()
    return detail



def approved_rows(conn, tenant, employee=None):
    # Start with reviews, not with the entire catalogue. A review is only a
    # candidate. Check the current grant, principal and original on this snapshot.
    query = """SELECT t.* FROM (
        SELECT DISTINCT tool_id FROM events
        WHERE tenant_id=? AND kind='composition_approved' AND actor_role='admin'
        ) e JOIN tools t ON t.id=e.tool_id
        WHERE t.tenant_id=? AND t.scope='employee' AND t.status='published'"""
    if employee is None:
        return conn.execute(query + " ORDER BY t.id", (tenant,tenant))
    return conn.execute(query + " AND t.employee_id=?", (tenant,tenant,employee))


def reviewed(conn,actor,args=None):
    from app.application.agent_tool_lifecycle import _can_invoke

    if actor.role!="employee" or not actor.employee_id:
        return
    _ensure_principal(conn,actor)
    for row in approved_rows(conn,actor.tenant_id,actor.employee_id):
        if not _can_invoke(conn,actor,row,quiet=True):
            continue
        version = _version_row(conn,row["id"],row["current_version_id"])
        if version["state"]=="deprecated" or version["tenant_id"]!=actor.tenant_id:
            continue
        if args is not None:
            try:
                apply_arguments(json.loads(version["schema_json"]),args)
            except ToolLifecycleError:
                continue
        binding=_binding(conn,actor,row,version,_grant(conn,actor,row,version))
        if binding:
            yield row["id"], binding


def select_reviewed(conn, actor, body):
    args=body.get("arguments")
    if actor.role != "employee" or set(body)!={"arguments"} or not isinstance(args,dict):
        raise ToolLifecycleError("invalid_reuse","需要当前岗位和新参数",403)
    choices=reviewed(conn,actor,args)
    match=next(choices,None)
    if match is None or next(choices,None) is not None:
        raise ToolLifecycleError("no_unique_binding","没有唯一匹配的已审核工具",409)
    return match


def execute(conn,actor,row,version,body,trial,selected,result,started):
    grant=None
    if selected is None:
        grant = _grant(conn,actor,row,version)
        binding = _binding(conn,actor,row,version,grant)
    else:
        binding=selected
    validated=result["validated"]
    if trial:
        if (selected is not None or not grant or binding or set(body)!={"version_id","arguments","steps"} or body["version_id"]!=version["id"]):
            raise ToolLifecycleError("trial_denied","仅限已授权且尚未绑定的当前岗位版本",403)
        if result["definition"]["function"]["parameters"]["additionalProperties"] or _redact(body["steps"])!=body["steps"]:
            raise ToolLifecycleError("unsafe_trial","需要可复核的封闭参数契约",400)
        binding={"steps":body["steps"],"grant_id":grant}
    if not binding:
        return "validated"
    if _redact(validated)!=validated:
        raise ToolLifecycleError("unsafe_arguments","受保护参数不能进入工具回授",400)
    output=_calculate(binding["steps"],validated)
    status="trial_completed" if trial else "completed"
    result.pop("error_code")
    result.pop("message")
    result.update(binding, success=True,execution_status=status,output=output,elapsed_ns=perf_counter_ns()-started)
    return status

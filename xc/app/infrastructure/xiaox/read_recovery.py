"""Read-only recovery projections. The bridge remains the only dispatch path."""

from __future__ import annotations

from app.application.agent_runtime.verification_budget import execution_headroom
from app.domain.task_lifecycle.runtime_read_failures import read_diagnostic, read_diagnostics, read_rows
from app.infrastructure.xiaox.binding import XiaoxBindingError
from app.infrastructure.xiaox.tool_schemas import host_read_eligible


def prepare_alternate_read(run, runtime, args, result):
    """One separately charged preparation per settled gap, never an execution or progress."""
    cap = result.get("capability") or {}
    target = args.get("tool_id")
    if (result.get("success") is not True or cap.get("read_only") is not True
            or cap.get("risk") != "low" or cap.get("approval_required") is not False
            or cap.get("idempotent") is not True or not cap.get("schema_digest")
            or cap.get("tool_id") != target or cap.get("action") != args.get("action")
            or any(call.get("tool_id") == target for call in runtime["calls"].values())):
        return False
    if not (diagnostics := read_diagnostics(read_rows(runtime))):
        return False
    source = diagnostics["gaps"][-1]["child_run_id"]
    if runtime.get("read_preparation") == source:
        return False
    runtime["read_preparation"] = source
    run.add_event("runtime.read.prepared", data={"after": source, "schema_digest": cap["schema_digest"]})
    return True


def resume_read_stop(run, runtime, result) -> str | None:
    """Only explicit queued continuation, inside the existing locked admission transaction."""
    from app.application.agent_runtime.verification_budget import JOB_KEY
    from app.domain.task_lifecycle.react_progress import CONTROL_KEY
    from app.domain.task_lifecycle.runtime_read_failures import settled_read_stop
    from app.infrastructure.xiaox.lifecycle import (
        native_attempt_unsettled,
        native_terminal_observed,
    )

    stop = runtime.get("tool_call_limit") or {}
    used = runtime.get("tool_invocation_count")
    cap = (run.metadata.get("runtime_interactive_budget") or {}).get("tool_calls")
    attempt = runtime.get("runtime_attempt") or {}
    turn = ((runtime.get("lifecycle") or {}).get("turns") or {}).get(attempt.get("turn_id")) or {}
    control = runtime.get(CONTROL_KEY) or {}
    code = result.get("error_code")
    if (result.get("read_stop") is not True or result.get("run_id") != run.run_id
            or result.get("execution_state") != "blocked" or result.get("reconciliation_required")
            or result.get("pending_approval") or result.get("needs_user_input") or result.get("ok") is not False
            or type(used) is not int or type(cap) is not int or not 0 <= used <= cap
            or not native_terminal_observed(runtime) or native_attempt_unsettled(runtime)
            or turn.get("state") != "completed" or turn.get("native_status") != "completed"
            or attempt.get("generation") != runtime.get("generation") or attempt.get("host_exit")
            or not result.get("business_receipts")
            or not (proof := settled_read_stop(runtime, result["business_receipts"]))
            or proof != result.get("read_evidence")):
        return None
    if run.metadata.get("runtime_native_workspace"):
        # A chat tool filter cannot reduce the existing native writer's authority.
        return "blocked"
    if used == cap:
        if (code == result.get("planning_stop_reason") == stop.get("reason") == "tool_call_budget_exhausted"
                and used == stop.get("used_tool_calls")):
            return "blocked"
        return None
    # Retire only the original stop signal, never the accounting or hard ceilings.
    if code == "tool_loop_detected" and stop.get("reason") == code and used == stop.get("used_tool_calls"):
        stop = runtime.pop("tool_call_limit")
    elif code == "react_no_progress_exhausted" and control.get("blocked_reason") == code and not stop:
        job = run.metadata.get(JOB_KEY) or {}
        if (control.get("execution_turns", 0) >= control.get("limits", {}).get("execution", 0)
                or job and (job.get("state") != "blocked" or job.get("terminal_code") != code)):
            return None
        # A new user request can spend an unused execution turn. No repair slot is restored.
        stop = {"reason": control.pop("blocked_reason"), "repair_turns": control["repair_turns"]}
        control["repairing"] = False
        if job:
            from app.application.agent_runtime.goal_verification_task import (
                compensable_verification,
            )

            job["state"] = "needs_work"
            if not compensable_verification(run, result["business_receipts"]):
                raise XiaoxBindingError("goal_verification_invalid_gap", "原读取缺口与核验检查点不一致")
    else:
        return None
    runtime["read_continuation"] = {
        "generation": runtime["generation"],
        "origins": sorted({r["tool_id"] for r in proof["gaps"] if not r.get("local_limit")}),
        "preserve": [r["call_id"] for r in proof["retained"] if r["verified"]],
    }
    run.add_event("runtime.read.continued", data={
        **runtime["read_continuation"], "turn_id": attempt["turn_id"], "stop": stop,
    })
    return "resume"


def stopped_origin(calls, tool_id, action, context):
    """Only a previously denied local admission can be rechecked, never a provider refusal."""
    local = False
    for row in calls.values():
        if row.get("tool_id") != tool_id or not (detail := read_diagnostic(row)).get("stop_origin"):
            continue
        if not detail.get("local_limit"):
            return True
        if row.get("action") == action:
            if not context:
                return True
            local = True
    if not local:
        return False
    from app.application.agent_orchestrator.tool_executor import tool_rate_window
    from app.utils.resilience.rate_limiter import RateLimitBackendError, get_rate_limiter

    tenant, endpoint, limit, seconds = tool_rate_window(context, tool_id, action)
    try:
        limiter = get_rate_limiter(endpoint, limit, seconds)
        return limiter.get_remaining(f"{endpoint}:{tenant}") <= 0
    except RateLimitBackendError:
        return True


def closed_request(runtime, name, args, *, last_slot, message="", context=None):
    """Reject only redundant requests. No new query, catalog lookup or result is served."""
    calls = runtime.get("calls") or {}
    if not calls or name not in {"execute_action", "execute_read", "capability_describe"}:
        return False
    tool, action = args.get("tool_id"), args.get("action")
    if not isinstance(tool, str) or not isinstance(action, str):
        return False
    if any(row.get("read_only") is not True for row in calls.values()):
        return False
    if isinstance(args.get("call_id"), str) and args["call_id"] in calls:
        return False  # Let the identity checks resolve a receipt or a conflict.
    if tool in (runtime.get("read_continuation") or {}).get("origins", ()) or stopped_origin(
        calls, tool, action, context
    ):
        return True
    params = args.get("params")
    if name == "capability_describe":
        return last_slot and any(
            row.get("tool_id") == tool and row.get("action") == action
            and "query" in (row.get("params") or {}) and read_diagnostic(row).get("reason")
            for row in calls.values()
        )
    if not isinstance(params, dict) or not isinstance(params.get("query"), str):
        return False
    return _closed_query(calls, tool, action, params, args.get("goal_node_id") or "",
                         message, last_slot, preflight=True)


def _scope(arguments):
    return {k: v for k, v in arguments.items() if k not in {"query", "max_results"}}


def free_query(spec, params):
    """Persist only a restrictive hint from the host's validated read contract."""
    if not isinstance(params.get("query"), str) or not host_read_eligible(spec):
        return False
    schema = (spec.input_schema.get("properties") or {}).get("query")
    return (isinstance(schema, dict) and schema.get("type") == "string"
            and not schema.keys() & {"enum", "const", "format", "pattern"})


def exhausted_query(binding, spec, params, node=""):
    if not free_query(spec, params):
        return False
    runtime = binding.run.metadata["xiaox_runtime"]
    cap = (binding.run.metadata.get("runtime_interactive_budget") or {}).get("tool_calls")
    headroom = execution_headroom(runtime)
    tight = ((type(cap) is int and runtime.get("tool_invocation_count", 0) + 1 >= cap)
             or headroom and headroom["execution_calls_left"] <= 2)
    return _closed_query(runtime.get("calls") or {}, spec.tool_id, spec.action, params, node,
                         binding.run.message or "", tight, preflight=False)


def _closed_query(calls, tool, action, params, node, message, tight, *, preflight):
    """Do not feed a known route refusal into the run-wide idle counter."""
    attempts = 0
    for row in reversed(calls.values()):
        if row.get("read_only") is not True:
            break
        previous = row.get("params")
        if (row.get("tool_id") != tool or row.get("action") != action
                or (row.get("goal_node_id") or "") != node or not isinstance(previous, dict)
                or "query" not in previous or _scope(previous) != _scope(params)):
            continue
        if preflight and not tight and row.get("free_query") is not True:
            break  # Legacy rows still pass through the live schema gate.
        detail = read_diagnostic(row)
        if not detail or not detail["reason"]:
            break
        if detail.get("local_limit"):
            continue  # stopped_origin checks the host window before this query comparison.
        if detail["stop_origin"] or detail["reason"] in {
            "evidence_limit", "unknown_response", "invalid_response", "mixed", "timeout", "unavailable",
        }:
            return True
        if params["query"] in message and not (tight and preflight):
            return False
        attempts += 1
        if tight or attempts >= 2:
            return True
    return False


def _routes(bridge, current, rows):
    from app.application.agent_runtime.verification_budget import verification_reserve
    from app.application.capability_catalog import capability_search_score
    from app.domain.task_lifecycle.budget import budget_exceeded_payload

    tried = {(r["tool_id"], r["action"]) for r in rows}
    closed = (current.metadata.get("read_continuation") or {}).get("origins", ())
    text = str(current.run.message or "")[:200]
    report = current.run.metadata.get("runtime_goal_verification") or {}
    goals = (report.get("review") or {}).get("goals", [])
    missing = [g["source"] for g in goals if g.get("kind") == "read" and g.get("status") == "unmet"]
    query = " ".join(missing)[:200] or text
    if not query.strip() or current.run.metadata.get("runtime_hierarchy"):
        return []  # Preserve native ready-node selection and plan revision.
    choices = []
    _, reserve = verification_reserve(current.metadata)
    for spec in bridge.visible_actions(current, query.split(), candidate_limit=24, inline_only=True):
        if (spec.tool_id in closed or (spec.tool_id, spec.action) in tried or not host_read_eligible(spec)
                or stopped_origin(current.run.metadata["xiaox_runtime"]["calls"], spec.tool_id, spec.action, current.context)):
            continue
        if budget_exceeded_payload(current.run, additional_cost_units=spec.cost_units + reserve):
            continue
        identity = f"{spec.tool_id}.{spec.action}"
        if capability_search_score(query, identity, spec.description or "", domain=spec.owner_mod_id or "") <= 0:
            continue
        choices.append(spec)
        if len(choices) >= 4:
            break
    contracts = [bridge._contract_for_run(current, spec) for spec in choices]
    bridge._remember_contracts(current, [(spec, spec.schema_digest) for spec in choices])
    return [{k: c[k] for k in ("tool_id", "action", "description", "schema_digest", "input_schema")}
            for c in contracts]


def recovery_view(bridge, binding, rows=None):
    snapshot = read_rows(binding.run.metadata["xiaox_runtime"])
    if rows is not None and rows != snapshot:
        return {}
    diagnostics = read_diagnostics(snapshot)
    if not diagnostics and (snapshot or not binding.metadata.get("calls")):
        return {}
    result = {"alternatives": []}
    try:
        current = bridge.store.check_current(binding.run_id, generation=binding.generation)
        if snapshot != read_rows(current.run.metadata["xiaox_runtime"]):
            return {}
        runtime = current.metadata
        budget = execution_headroom(runtime)
        cap = (current.run.metadata.get("runtime_interactive_budget") or {}).get("tool_calls")
        if (runtime.get("waiting_input") or runtime.get("tool_call_limit")
                or isinstance(cap, int) and runtime.get("tool_invocation_count", 0) >= cap
                or budget and budget["execution_calls_left"] <= 1):
            result["stop"] = "insufficient_headroom"
        elif not diagnostics:
            return {"alternatives": [], "stop": "evidence_mismatch"}
        else:
            result["alternatives"] = _routes(bridge, current, snapshot)
    except XiaoxBindingError as exc:
        return {"alternatives": [], "stop": exc.code}
    if not diagnostics:
        return result
    result.update(gaps=diagnostics["gaps"][-8:], retained=diagnostics["retained"][-8:])
    if result["alternatives"]:
        result["next_step"] = ("选择与原目标匹配的不同授权只读契约，用 execute_action 直接执行并核对结果。"
                               "限流、拒绝的来源本轮停止，禁止更换身份或借代理绕行。已有有效回执不重做。")
    else:
        result["next_step"] = ("复用原有证据并继续其他独立步骤。无合法来源时保留缺口，"
                               "不得绕过限制、要求无依据的本人操作或声称完成。")
    return result


def selection(spec):
    """Only an explicit, bounded owner choice. No free text, identities or secrets."""
    from app.application.workflow.clarification_inputs import (
        clarification_field,
        input_field_schema,
    )

    if not host_read_eligible(spec):
        return None
    for key in spec.input_schema.get("required") or []:
        if not isinstance(key, str) or not key.isidentifier() or len(key) > 40:
            continue
        schema = input_field_schema(spec.input_schema, key)
        if schema.get("x-user-selection") is not True or "default" in schema:
            continue
        options = clarification_field(key, schema, key).get("options", [])
        if 2 <= len(options) <= 8 and all(v.isidentifier() and len(v) <= 24 for v in options):
            return key, options
    return None


def known_value(run, key, options):
    from app.domain.task_lifecycle.agent_runtime_contract import goal_answers

    request = run.metadata["runtime_goal_contract"]["request"]
    for item in reversed([request, *goal_answers(run)]):
        data = item.get("input_data")
        if isinstance(data, dict) and key in data and data[key] not in (None, ""):
            return data[key]
        text = item.get("answer") or item.get("text") or ""
        matched = [v for v in options if v in text]
        if matched:
            return text.strip() if text.strip() in options else False
    return None


def selection_guard(bridge, binding, spec, params):
    """Before dispatch, bind an owner-only slot to the real contract, never to model prose."""
    from app.application.agent_orchestrator.tool_spec import validate_tool_call
    from app.infrastructure.xiaox.tools import tool_refusal

    choice = selection(spec)
    if not choice:
        return None
    key, options = choice
    value = known_value(binding.run, key, options)
    if value in options and params.get(key) == value:
        return None
    # A missing parameter alone is insufficient. Every offered choice must be
    # executable under the original gate with all other parameters unchanged.
    rest = {k: v for k, v in params.items() if k != key}
    for option in options:
        proposed = {**rest, key: option}
        if not validate_tool_call(spec.tool_id, spec.action, proposed, resolved_spec=spec, require_exact_input=True).ok:
            return tool_refusal("schema_validation_failed", "先核对其他必填参数。")
        bridge._check_gate(binding, spec, proposed)
    proof = {"tool_id": spec.tool_id, "action": spec.action, "field": key, "params": rest,
             "schema_digest": spec.schema_digest, "goal_digest": binding.run.metadata["runtime_goal_digest"]}
    bridge.store.update(binding.run_id, lambda run, meta: meta.update(required_selection=proof),
                        generation=binding.generation, skip_unchanged=True)
    if value is not None:
        return tool_refusal("existing_user_input", "原单已有相关资料，请核对并使用原始选择。", field=key)
    return tool_refusal("user_selection_required", "此契约要求本人选择。先完成独立工作，再用 request_input 核对。",
                        field=key)


def check_selection(bridge, binding, proof, *, task=None, input_data=None):
    from app.application.agent_orchestrator.tool_spec import validate_tool_call

    spec = bridge.authorized_action_spec(binding, proof)
    choice = selection(spec)
    if (not choice or choice[0] != proof["field"] or spec.schema_digest != proof["schema_digest"]
            or proof["goal_digest"] != binding.run.metadata["runtime_goal_digest"]):
        raise XiaoxBindingError("goal_changed", "原选择或契约已改变，需重新核对")
    key, options = choice
    if task is None:
        return options
    value = input_data[key] if isinstance(input_data, dict) and key in input_data else task.strip()
    params = {**proof["params"], key: value}
    if value not in options or not validate_tool_call(
        spec.tool_id, spec.action, params, resolved_spec=spec, require_exact_input=True
    ).ok:
        raise XiaoxBindingError("invalid_arguments", "尚未收到该字段的有效选择")
    bridge.authorized_action_spec(binding, {**proof, "params": params})
    bridge._check_gate(binding, spec, params)
    return {**(input_data if isinstance(input_data, dict) else {}), key: value}


def input_request(bridge, binding, question):
    from app.domain.task_lifecycle.runtime_read_failures import progress_message
    from app.domain.task_lifecycle.runtime_receipts import receipt_read_complete
    from app.infrastructure.xiaox.tools import tool_refusal

    rows = read_rows(binding.run.metadata["xiaox_runtime"])
    if not rows and binding.metadata.get("calls"):
        raise XiaoxBindingError("evidence_mismatch", "原任务回执标识无法核对")
    view = recovery_view(bridge, binding, rows)
    proof = binding.metadata.get("required_selection")
    # Independent clarification during an approval stays under the native hold.
    # A user answer cannot settle that approval or an uncertain effect.
    if not proof and not view and all(
        (row.get("state") == "completed" and receipt_read_complete(row, peers=rows))
        or (row.get("read_only") is False and (row.get("receipt") or {}).get("pending_approval") is True
            and not (row.get("receipt") or {}).get("reconciliation_required"))
        for row in rows
    ):
        return {"question": question}
    refusal = tool_refusal("user_dependency_unproven", "尚不能证明必须本人介入。继续独立步骤或报告具体阻塞。",
                           read_recovery=view)
    if not proof or view.get("stop") or binding.run.metadata.get("runtime_hierarchy"):
        return refusal
    if not view and any(row.get("read_only") is not True or not receipt_read_complete(row, peers=rows) for row in rows):
        return refusal
    options = check_selection(bridge, binding, proof)
    key = proof["field"]
    if known_value(binding.run, key, options) is not None:
        return refusal
    # A bounded allowlist is exhaustive. A ranked shortlist is not.
    allowed = binding.metadata.get("allowed_actions")
    attempted = {f"{r['tool_id']}.{r['action']}" for r in rows}
    action = f"{proof['tool_id']}.{proof['action']}"
    if not allowed or action not in allowed or set(allowed) - attempted - {action}:
        return refusal
    for row in rows:
        call = (row["receipt"].get("tool_calls") or [{}])[0]
        out = call.get("output") or {}
        for source in (row.get("params"), out.get("data"), out.get("structured_content")):
            if isinstance(source, dict) and key in source and source[key] not in (None, ""):
                return refusal
    progress = progress_message(view) if view else (f"已保留 {len(rows)} 份读取回执。" if rows else "")
    return {"question": progress + f"剩余读取需本人选择 {key}，请只回复其中一项（{'、'.join(options)}）。"
                        "确认后将按原单重新核验权限、继续读取并核对结果。",
            "selection": proof}

"""Owner consent for a new, finite AgentRun plan and its exact business steps."""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt
from sqlalchemy.exc import SQLAlchemyError

from app.application.agent_orchestrator.approval_grant import (
    ApprovalGrantError,
    _approval_digest,
    _secret,
    execution_scope_claims,
)
from app.application.agent_orchestrator.tool_permission import actor_tool_denial
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec, validate_tool_call
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.domain.autonomy.autonomy_guard import get_autonomy_guard

_AUDIENCE = "xcagi-owner-business-plan"
_ISSUER = "xcagi-agent-runtime"
_DURATION = 300
_MAX_STEPS = 8


def owner_binding(context: dict[str, Any]) -> str:
    from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
    from app.infrastructure.auth.agent_mod_scope import _bound_actor

    user = _bound_actor(context)
    actor = context["_actor_authorization"]
    tenant = str(context.get("tenant_id") or "")
    market = actor.get("market_authorization") or {}
    if (
        not tenant
        or user.role in {"admin", "superadmin"}
        or not context.get("conversation_id")
        or type(context.get("_conversation_revision")) is not int
        or context["_conversation_revision"] < 0
        or actor.get("execution_tenant_id") != actor.get("tenant_id")
        or market.get("is_admin")
        or market.get("impersonating_owner_id") is not None
        or enterprise_intelligence_scope(user) != (f"tenant:{tenant}", True)
    ):
        raise ApprovalGrantError("此任务需要当前企业主账号在原会话明确授权")
    return _approval_digest(
        [actor, tenant, context["conversation_id"], context.get("_conversation_revision")]
    )


def _permitted(tool: str, action: str, params: dict, context: dict) -> bool:
    return (
        get_autonomy_guard().permits_owner_preauthorization(tool, action)
        and validate_tool_call(tool, action, params).ok
        and actor_tool_denial(tool, action, context, params) is None
    )


def _contract(context: dict, tool: str, action: str) -> dict:
    spec = get_tool_action_spec(tool, action)
    if spec is None or spec.cost_units < 0:
        raise ApprovalGrantError("无法核定此次操作的费用")
    return {**execution_scope_claims(context, tool, action), "cost_units": spec.cost_units}


def draft_plan(rows: list[dict], context: dict) -> dict:
    binding = owner_binding(context)
    if not 1 <= len(rows) <= _MAX_STEPS:
        raise ApprovalGrantError("请为本次任务选择一至八个步骤")
    steps = []
    for index, row in enumerate(rows, 1):
        tool, action, params = row["tool_id"], row["action"], row["params"]
        if not _permitted(tool, action, params, context):
            raise ApprovalGrantError("动作或参数不在当前可预授权的范围")
        steps.append(
            {
                "node_id": f"n{index}",
                "tool_id": tool,
                "action": action,
                "params": params,
                "contract": _contract(context, tool, action),
            }
        )
    now = int(time.time())
    claims = {
        "iss": _ISSUER,
        "aud": _AUDIENCE,
        "typ": "preview",
        "iat": now,
        "exp": now + _DURATION,
        "jti": uuid.uuid4().hex,
        "sub": binding,
        "steps": steps,
    }
    from app.db.models.agent_approval import AgentOwnerApprovalScope
    from app.db.session import get_host_db

    with get_host_db() as db:
        db.add(
            AgentOwnerApprovalScope(
                scope_id=claims["jti"],
                owner_id=str(context["actor_id"]),
                tenant_id=str(context["tenant_id"]),
                binding=binding,
                steps_sha256=_approval_digest(steps),
                state="preview",
                expires_at=claims["exp"],
                consumed=0,
            )
        )
    budget = sum(step["contract"]["cost_units"] for step in steps)
    return {
        "preview": _encode(claims),
        "expires_at": claims["exp"],
        "steps": rows,
        "max_cost_units": budget,
        "scope_id": claims["jti"],
    }


def _encode(claims: dict) -> str:
    return jwt.encode(claims, _secret(), algorithm="HS256")


def _decode(token: str, kind: str) -> dict:
    try:
        data = jwt.decode(
            token,
            _secret(),
            algorithms=["HS256"],
            audience=_AUDIENCE,
            issuer=_ISSUER,
            options={"require": ["exp", "iat", "jti", "sub", "typ"]},
        )
    except jwt.PyJWTError as exc:
        raise ApprovalGrantError("授权已过期或无效") from exc
    if data.get("typ") != kind:
        raise ApprovalGrantError("授权用途不符")
    return data


def confirmed_plan(token: str, context: dict) -> tuple[PlanGraph, dict]:
    claims = _decode(token, "preview")
    if owner_binding(context) != claims["sub"]:
        raise ApprovalGrantError("授权身份或会话已变化")
    nodes = []
    for step in claims["steps"]:
        tool, action, params = step["tool_id"], step["action"], step["params"]
        if not _permitted(tool, action, params, context) or (
            step["contract"] != _contract(context, tool, action)
        ):
            raise ApprovalGrantError("授权动作、权限或工具契约已变化")
        nodes.append(
            WorkflowNode(
                step["node_id"],
                tool,
                action,
                params=params,
                risk="medium",
                idempotent=True,
                depends_on=[nodes[-1].node_id] if nodes else [],
            )
        )
    from app.db.models.agent_approval import AgentOwnerApprovalScope as Scope
    from app.db.session import get_host_db

    with get_host_db() as db:
        active = (
            db.query(Scope)
            .filter(
                Scope.scope_id == claims["jti"],
                Scope.binding == claims["sub"],
                Scope.steps_sha256 == _approval_digest(claims["steps"]),
                Scope.expires_at > int(time.time()),
                Scope.state.in_(("preview", "active")),
            )
            .update({Scope.state: "active"}, synchronize_session=False)
        )
        if active != 1:
            raise ApprovalGrantError("此授权已撤销或过期")
    budget = sum(step["contract"]["cost_units"] for step in claims["steps"])
    return PlanGraph(
        f"owner_{claims['jti']}",
        "所有者限定业务任务",
        nodes=nodes,
        metadata={"ai_cost_budget_units": budget},
    ), claims


def bind_new_run(claims: dict, run) -> None:
    run.metadata["_owner_plan_grant"] = _encode(
        {**claims, "typ": "execution", "run_id": run.run_id}
    )
    run.add_event(
        "owner_scope.confirmed",
        "企业所有者已确认本次业务步骤",
        {
            "grant_id": claims["jti"],
            "owner_id": run.user_id,
            "expires_at": claims["exp"],
            "step_count": len(claims["steps"]),
        },
    )


def authorized_step(run, step, context: dict, *, consume: bool = False) -> dict | None:
    token = run.metadata.get("_owner_plan_grant")
    if not token or step.risk != "medium" or not step.idempotent or step.attempt_count:
        return None
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    try:
        claims = _decode(token, "execution")
        if (
            claims["run_id"] != run.run_id
            or run.plan_id != f"owner_{claims['jti']}"
            or run.user_id != str(context.get("actor_id"))
            or claims["sub"] != owner_binding(context)
            or not _permitted(step.tool_id, step.action, step.params, context)
            or step.output
            or step.repair_history
        ):
            return None
        frozen = next((item for item in claims["steps"] if item["node_id"] == step.node_id), None)
        expected = {
            "node_id": step.node_id,
            "tool_id": step.tool_id,
            "action": step.action,
            "params": step.params,
            "contract": _contract(context, step.tool_id, step.action),
        }
        if (
            _approval_digest(frozen) != _approval_digest(expected)
            or step.step_id != f"step_{_approval_digest([run.run_id, step.node_id])[:32]}"
        ):
            return None
        identity = _approval_digest([claims["jti"], run.run_id, step.step_id])
        from app.application.agent_orchestrator.run_lifecycle import continuation_conversation_error
        from app.application.agent_orchestrator.run_model_support import utc_now_iso
        from app.db.models.agent_approval import AgentApprovalConsumption
        from app.db.models.agent_approval import AgentOwnerApprovalScope as Scope
        from app.db.models.tenant import Tenant
        from app.db.models.user import Session as UserSession
        from app.db.models.user import User
        from app.db.session import get_host_db
        from app.utils.time import utc_now_naive

        if continuation_conversation_error(run, context):
            return None
        with get_host_db() as db:
            # Fence revocation or an ownership/session change in the same write that
            # consumes the step. The normal executor also revalidates its actor.
            actor = context["_actor_authorization"]
            current_owner = (
                db.query(User.id)
                .join(Tenant, Tenant.owner_user_id == User.id)
                .join(UserSession, UserSession.user_id == User.id)
                .filter(
                    User.id == int(actor["user_id"]),
                    User.is_active.is_(True),
                    User.tier == "enterprise",
                    User.role.notin_(("admin", "superadmin")),
                    User.tenant_id == Tenant.id,
                    Tenant.id == int(context["tenant_id"]),
                    Tenant.is_active.is_(True),
                    UserSession.id == actor["session_row_id"],
                    UserSession.expires_at > utc_now_naive(),
                    UserSession.impersonating_market_user_id.is_(None),
                    UserSession.market_is_admin.is_not(True),
                )
                .exists()
            )
            live = db.query(Scope).filter(
                current_owner,
                Scope.scope_id == claims["jti"],
                Scope.binding == claims["sub"],
                Scope.expires_at > int(time.time()),
                Scope.state == "active",
                Scope.steps_sha256 == _approval_digest(claims["steps"]),
                Scope.run_id.is_(None) | (Scope.run_id == run.run_id),
                Scope.consumed < len(claims["steps"]),
            )
            if consume:
                if (
                    live.update(
                        {Scope.consumed: Scope.consumed + 1, Scope.run_id: run.run_id},
                        synchronize_session=False,
                    )
                    != 1
                ):
                    return None
                db.add(
                    AgentApprovalConsumption(
                        jti=identity,
                        run_id=run.run_id,
                        step_id=step.step_id,
                        consumed_at=utc_now_iso(),
                    )
                )
            elif not live.first() or db.get(AgentApprovalConsumption, identity) is not None:
                return None
        return {
            "decision": "owner_preauthorized",
            "risk": step.risk,
            "grant_id": claims["jti"],
            "reason": "此步骤符合企业所有者已确认的任务、参数、权限和期限",
        }
    except (PermissionError, SQLAlchemyError, *RECOVERABLE_ERRORS):
        return None


def revoke_scope(scope_id: str, user_id: str, tenant_id: str) -> None:
    from app.db.models.agent_approval import AgentOwnerApprovalScope as Scope
    from app.db.session import get_host_db

    with get_host_db() as db:
        count = (
            db.query(Scope)
            .filter_by(scope_id=scope_id, owner_id=user_id, tenant_id=tenant_id)
            .update({Scope.state: "revoked"}, synchronize_session=False)
        )
        if count != 1:
            raise ApprovalGrantError("找不到此账号的任务授权")

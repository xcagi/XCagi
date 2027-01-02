"""SDK for read-only signed calculation modules. No source tenant DB is used."""

import inspect
import json
from pathlib import Path

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.application.agent_tool_composition import _calculate
from app.application.agent_tool_contracts import ToolLifecycleError
from app.mod_sdk.runtime_frontend import authorized_install
from app.utils.path_io.json_records import canonical_digest

API_VERSION = 1
_TYPES = {"number": float, "integer": int, "number[]": list[float], "integer[]": list[int]}


def register(app, mid, backend_path):
    manifest = json.loads((Path(backend_path).resolve().parents[1] / "manifest.json").read_bytes())
    unit = manifest["calculation"]
    fields = unit["inputs"]

    def calculate(request, **values):
        install, current, owner = authorized_install(request, mid, active=True)
        if (
            not owner.startswith("tenant:")
            or install.get("owner_scope") != owner
            or install.get("runtime_status") != "running"
            or current != manifest
        ):
            raise HTTPException(403, "请核对当前企业的模块安装和版本")
        query = request.query_params
        if set(query) != set(fields) or any(
            len(query.getlist(k)) != 1 for k, t in fields.items() if not t.endswith("[]")
        ):
            raise HTTPException(422, "输入与商品契约不一致")
        try:
            output = _calculate(unit["steps"], values)
        except ToolLifecycleError as exc:
            raise HTTPException(422, exc.message) from exc
        return JSONResponse(
            {
                "success": True,
                "data": {
                    "output": output,
                    "version": current["version"],
                    "package_sha256": install["package_sha256"],
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    param = inspect.Parameter
    calculate.__signature__ = inspect.Signature(
        [
            param("request", param.POSITIONAL_OR_KEYWORD, annotation=Request),
            *(
                param(key, param.KEYWORD_ONLY, annotation=_TYPES[kind], default=Query(...))
                for key, kind in fields.items()
            ),
        ]
    )
    app.get(f"/api/mod/{mid}/calculate")(calculate)


def verify_calculation(step, call, output, context):
    """Recompute from verified installed bytes and the original inputs, never from output steps."""
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.application.tools.mod_tool_registry import _request, authorize
    from app.domain.task_lifecycle.verification_receipt_shape import _report

    mid = step.tool_id.removeprefix("mod__")
    source = "signed_calculation"
    if actor_tool_denial(step.tool_id, step.action, context, step.params):
        return _report("inconclusive", "result_read_permission_unavailable", source)
    request = _request(context)
    _, digest, _ = authorize(request, mid)
    install, manifest, owner = authorized_install(request, mid, active=True)
    unit = manifest.get("calculation") or {}
    contract = call.metadata.get("verification_contract") or {}
    if (
        owner != f"tenant:{context.get('tenant_id')}"
        or install.get("owner_scope") != owner
        or install["package_sha256"] != digest
        or mid != "calc-" + canonical_digest(unit)[:24]
        or contract.get("tool_version") != manifest["version"]
        or contract.get("read_only") is not True
        or manifest.get("dependencies") != {"host:reviewed-calculation": f"=={API_VERSION}"}
        or manifest.get("required_entitlement_mod_ids") != [mid]
        or set(step.params) != set(unit.get("inputs", {}))
    ):
        return _report("failed", "result_scope_mismatch", source)
    try:
        from pydantic import TypeAdapter

        values = {
            k: TypeAdapter(_TYPES[t]).validate_python(step.params[k], strict=True)
            for k, t in unit["inputs"].items()
        }
        value = _calculate(unit["steps"], values)
    except (ToolLifecycleError, ValueError):
        return _report("failed", "result_evidence_mismatch", source)
    expected = {
        "success": True,
        "data": {"output": value, "version": manifest["version"], "package_sha256": digest},
    }
    if canonical_digest(output) != canonical_digest(expected):
        return _report("failed", "result_readback_mismatch", source)
    return _report(
        "verified",
        "result_verified",
        source,
        package_sha256=digest,
        input_sha256=canonical_digest(step.params),
        result_sha256=canonical_digest(value),
    )

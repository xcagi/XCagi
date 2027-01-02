"""Fresh server sessions and real SQLite registry. No model or external transport."""

import json
import sqlite3
import time
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import agent_tool_lifecycle as service
from app.fastapi_routes.agent_tool_lifecycle import router
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.agent_tool_lifecycle_support import Suite


def test_reviewed_composition(tmp_path, monkeypatch):
    db = tmp_path / "registry.sqlite"
    service.reset_for_tests(str(db))
    holder = {"tenant": 1}
    app = FastAPI()

    @app.middleware("http")
    async def bind(request, call_next):
        with tenant_scope(holder["tenant"]):
            request.state.tenant_id = holder["tenant"]
            return await call_next(request)

    app.include_router(router)
    suite = Suite(TestClient(app), holder)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda request: suite.sessions.get(request.headers.get("X-Session-ID")),
    )

    def call(path, body=None, who=None, status=200, tenant=1):
        code, r = suite.call(
            "GET" if body is None else "POST",
            "/api/agent-tools" + path,
            body=body,
            tenant=tenant,
            role="employee" if who else "admin",
            actor=who or "reviewer",
        )
        assert code == status, r
        return r.get("data") if status < 300 else r["error"]["code"]

    role = "packing"
    for who in (role, "other"):
        call("/employees", {"principal_id": who, "role": "employee"}, status=201)
    fields = ["units", "per_case", "loose"]
    schema = {
        "type": "object",
        "properties": {k: {"type": "integer"} for k in fields},
        "required": fields,
        "additionalProperties": False,
    }

    def publish():
        tool = call(
            "",
            {
                "tool_key": "packing_" + uuid4().hex,
                "name": "模拟装箱",
                "description": "核对整箱和散件合计",
                "input_schema": schema,
            },
            status=201,
        )
        path = "/" + tool["id"]
        return (
            path,
            tool["current_version_id"],
            call(path + "/publish", {"scope": "employee", "employee_id": role})["grant_id"],
        )

    try:
        path, v, grant = publish()
        args = dict(zip(fields, [4, 8, 2], strict=True))
        body = {"arguments": args}
        steps = [["mul", "units", "per_case"], ["add", "@0", "loose"]]
        trial = {**body, "version_id": v, "steps": steps}
        assert call(path + "/invoke", body, role)["error_code"] == "tool_execution_unbound"
        assert (
            call(path + "/trial", {**trial, "steps": [["unknown", "units", "loose"]]}, role, 422)
            == "invalid_composition"
        )
        source = call(path + "/trial", trial, role)
        assert source["output"] == 34 and source["execution_status"] == "trial_completed"
        preview = path + "/trial/" + source["call_id"]
        call(preview, who=role, status=403)
        proof = call(preview)
        assert proof["arguments"] == args and proof["output"] == 34 and proof["employee_id"] == role
        print("ORIGIN", json.dumps(proof))
        approve = {
            "receipt_sha256": proof["receipt_sha256"],
            "source_call_id": source["call_id"],
            "version_id": v,
            "steps": steps,
            "expected": 34,
        }
        review = path + "/reviewed-composition/approve"
        assert call("/reuse", body, role, 409) == "no_unique_binding"
        call(review, approve, role, 403)
        call(review, {**approve, "receipt_sha256": "stale"}, status=409)
        call(review, {**approve, "expected": 35}, status=409)
        call(review, {**approve, "source_call_id": "missing"}, status=409)
        call(review, {**approve, "steps": steps[:1]}, status=409)
        call(review, approve)
        assert call("/discovery", who=role)["tools"][0]["executable"]
        assert not call("/discovery", who="other")["tools"]
        call(path + "/invoke", body, "other", 403)
        call(path + "/invoke", body, role, 404, tenant=2)
        seen = set()
        for i in range(1, 7):
            service.reset_for_tests(str(db))
            fresh = {"arguments": dict(zip(fields, [i, 9, i + 1], strict=True))}
            start = time.perf_counter_ns()
            result = call("/reuse", fresh, role)
            elapsed = time.perf_counter_ns() - start
            assert result["output"] == 10 * i + 1 and result["source_call_id"] == source["call_id"]
            assert result["validated"] == fresh["arguments"] and result["call_id"] not in seen
            seen.add(result["call_id"])
            with sqlite3.connect(db) as conn:
                (saved,) = conn.execute(
                    "SELECT result_json FROM calls WHERE id=? AND employee_id=? AND status='completed'",
                    (result["call_id"], role),
                ).fetchone()
            assert json.loads(saved) == result and 0 < result["elapsed_ns"] < elapsed
            print("REUSE", json.dumps({"http_ns": elapsed, "receipt": result}))
        assert call(path + "/invoke", fresh, role)["output"] == 61
        other, version, _ = publish()
        second = call(other + "/trial", {**trial, "version_id": version}, role)
        call(
            other + "/reviewed-composition/approve",
            {
                **approve,
                "receipt_sha256": call(other + "/trial/" + second["call_id"])["receipt_sha256"],
                "version_id": version,
                "source_call_id": second["call_id"],
            },
        )
        assert call("/reuse", body, role, 409) == "no_unique_binding"
        call("/permissions/" + grant + "/revoke", {})
        call(path + "/invoke", body, role, 403)
        call(review, approve, status=403)
        call(
            "/permissions",
            {
                "tool_id": path[1:],
                "subject_type": "employee",
                "subject_id": role,
                "effect": "grant",
            },
            status=201,
        )
        call(review, approve, status=409)
        assert call(path + "/invoke", body, role)["error_code"] == "tool_execution_unbound"
        # A distinct contract exercises aggregation and comparison, not just binary arithmetic.
        schema["properties"] = {
            "items": {"type": "array", "items": {"type": "integer"}},
            "capacity": {"type": "integer"},
        }
        schema["required"] = ["items", "capacity"]
        table, tv, _ = publish()
        plan = [["aggregate", "items", "sum"], ["le", "@0", "capacity"]]
        receipt = call(
            table + "/trial",
            {"version_id": tv, "steps": plan, "arguments": {"items": [2, 4], "capacity": 7}},
            role,
        )
        assert receipt["output"] is True
        call(
            table + "/reviewed-composition/approve",
            {
                "source_call_id": receipt["call_id"],
                "receipt_sha256": call(table + "/trial/" + receipt["call_id"])["receipt_sha256"],
                "steps": plan,
                "version_id": tv,
                "expected": True,
            },
        )
        changed = {"arguments": {"items": [6, 4, 2], "capacity": 8}}
        aggregated = call("/reuse", changed, role)
        assert aggregated["output"] is False
        print("AGGREGATED", json.dumps(aggregated))
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE calls SET status='invalid' WHERE id=?", (receipt["call_id"],))
        assert call("/reuse", changed, role, 409) == "no_unique_binding"
    finally:
        service.reset_for_tests()

"""Private review projections of replayable, explicitly approved employee work."""

from __future__ import annotations

import json
from contextlib import closing
from statistics import median

from app.application import agent_tool_composition as composition
from app.application import agent_tool_lifecycle as tools
from app.utils.path_io.json_records import canonical_digest


def _unit(schema, steps):
    """Slice backwards from the output. Never copy field names, defaults or descriptions."""
    needed = {len(steps) - 1}
    for i in reversed(range(len(steps))):
        if i in needed:
            op, a, b = steps[i]
            for key in [a] if op == "aggregate" else [a, b]:
                if key.startswith("@"):
                    if key not in {f"@{j}" for j in range(i)}:
                        raise ValueError("ambiguous input")
                    needed.add(int(key[1:]))
    refs = {}
    inputs = {}
    plan = []

    def project(key):
        if key in refs:
            return refs[key]
        name = f"value_{len(inputs) + 1}"
        prop = schema["properties"][key]
        kind = prop["type"]
        if kind == "array":
            kind = prop["items"]["type"] + "[]"
        if kind not in ("number", "integer", "number[]", "integer[]"):
            raise ValueError("non-numeric contract")
        inputs[name] = kind
        refs[key] = name
        return name

    for i in sorted(needed):
        op, a, b = steps[i]
        plan.append([op, project(a), b.strip() if op == "aggregate" else project(b)])
        refs[f"@{i}"] = f"@{len(plan) - 1}"
    output = "boolean" if plan[-1][0] in {"eq", "ne", "lt", "le", "gt", "ge"} else "number"
    return {"inputs": inputs, "steps": plan, "output": output}, {
        k: v for k, v in refs.items() if not k.startswith("@")
    }


def _candidate(conn, employee, row):
    version = tools._version_row(conn, row["id"], row["current_version_id"])
    tools._assert_invoke(conn, employee, row, version)
    grant = composition._grant(conn, employee, row, version)
    binding = composition._binding(conn, employee, row, version, grant)
    if not binding or binding != composition._source(
        conn, employee, row, version, grant, binding["source_call_id"]
    ):
        return None
    schema = json.loads(version["schema_json"])
    unit, mapping = _unit(schema, binding["steps"])
    baseline = conn.execute(
        "SELECT args_json FROM calls WHERE id=? AND tenant_id=?",
        (binding["source_call_id"], employee.tenant_id),
    ).fetchone()
    first = json.loads(baseline[0])

    def identity(values):
        # 1, 1.0 and signed zero are the same business input. Input ranges are exact in float.
        return {
            key: canonical_digest(
                [float(v) or 0.0 for v in (value if isinstance(value, list) else [value])]
            )
            for key, value in values.items()
        }

    original = identity({alias: first[name] for name, alias in mapping.items()})
    samples = {}
    variants = {name: set() for name in unit["inputs"]}
    effects = set()
    # Bound replay work. Older or superseded authorizations cannot qualify a new one.
    rows = conn.execute(
        """SELECT id, args_json, result_json FROM calls
        WHERE tenant_id=? AND employee_id=? AND tool_id=? AND version_id=?
        AND status='completed' AND finished_at IS NOT NULL ORDER BY rowid DESC LIMIT 64""",
        (employee.tenant_id, employee.employee_id, row["id"], version["id"]),
    )
    for call in rows:
        saved = json.loads(call["result_json"])
        if not isinstance(saved, dict):
            return None
        if saved.get("grant_id") != grant:
            continue
        args = tools.apply_arguments(schema, json.loads(call["args_json"]))
        values = {alias: args[name] for name, alias in mapping.items()}
        outcome = composition._calculate(unit["steps"], values)
        if (
            saved.get("success") is not True
            or saved.get("execution_status") != "completed"
            or saved.get("call_id") != call["id"]
            or saved.get("tool_id") != row["id"]
            or any(saved.get(k) != v for k, v in binding.items())
            or canonical_digest(args) != canonical_digest(saved.get("validated"))
            or canonical_digest(outcome) != canonical_digest(saved.get("output"))
            or type(saved.get("elapsed_ns")) is not int
            or saved["elapsed_ns"] <= 0
        ):
            return None
        distinct = identity(values)
        if distinct == original:
            continue
        for key, value in distinct.items():
            variants[key].add(value)
        effects.add(outcome)
        samples.setdefault(
            canonical_digest(distinct), (canonical_digest(saved), saved["elapsed_ns"])
        )
    if len(samples) < 3 or len(effects) < 2 or any(len(v) < 2 for v in variants.values()):
        return None
    proof = {
        "binding": binding,
        "samples": samples,
        "tenant": employee.tenant_id,
        "tool": row["id"],
        "unit": unit,
    }
    proposal = _manifest(unit)
    proof["proposal"] = proposal
    return {
        "review_sha256": canonical_digest(proof),
        "tool_id": row["id"],
        "module_id": proposal["id"],
        "contract": unit,
        "proposal": proposal,
        "distinct_replays": len(samples),
        "distinct_results": len(effects),
        "median_service_ns": median(v[1] for v in samples.values()),
        "cost": {
            "meter": "服务端执行至写回前的墙钟时间",
            "model_calls_per_calculation": 0,
            "maintenance_cost": None,
            "unit_cost": None,
        },
        "effect": "换参后复算与原执行回执一致，未计客户成效或收入。",
        "price_basis": "按单企业授权、复算覆盖、实测执行开销与维护成本复核。未核算人工支持和货币成本，禁止自动报价。",
        "price": None,
        "listing": False,
    }


def product_candidates(actor):
    """Only the originating enterprise administrator may review this projection."""
    tools._require_admin(actor)
    with closing(tools._connect()) as conn:
        conn.execute("BEGIN")
        result = []
        for row in composition.approved_rows(conn,actor.tenant_id):
            try:
                item = _review_row(conn, actor, row)
            except (
                tools.ToolLifecycleError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                IndexError,
            ):
                # Stale or malformed evidence cannot qualify a product.
                continue
            if item:
                result.append(item)
        return result


def _review_row(conn, actor, row):
    employee = tools.Actor(actor.actor_id, "employee", row["employee_id"], actor.tenant_id)
    return _candidate(conn, employee, row)


def _manifest(unit):
    mid = "calc-" + canonical_digest(unit)[:24]
    expressions = {k: k for k in unit["inputs"]}
    for i, (op, left, right) in enumerate(unit["steps"]):
        expressions[f"@{i}"] = (
            f"{right}({expressions[left]})"
            if op == "aggregate"
            else f"{op}({expressions[left]}, {expressions[right]})"
        )
    formula = expressions[f"@{len(unit['steps']) - 1}"]
    if len(formula) > 256:
        formula = json.dumps(unit["steps"], separators=(",", ":"))
    action = {
        "method": "GET",
        "path": "calculate",
        "risk": "low",
        "read_only": True,
        "description": "按输入顺序计算 " + formula,
    }
    return {
        "id": mid,
        "name": "只读数值计算 · " + " → ".join(s[0] for s in unit["steps"]),
        "description": "输出 " + formula + "。仅处理本次输入，不读取企业数据库。",
        "artifact": "mod",
        "mod_category": "base",
        "scope": "account",
        "public_listing": False,
        "required_entitlement_mod_ids": [mid],
        "dependencies": {"host:reviewed-calculation": "==1"},
        "backend": {"entry": "blueprints"},
        "calculation": unit,
        "ai_tools": {
            "mod__" + mid: {"permission": "session", "actions": {"query_calculation": action}}
        },
        "terms": {
            "license": "候选条款：单一企业永久买断，企业内不限成员及设备，永久免费更新。",
            "price": None,
            "trial": "仅限获授权企业以样本离线试用，不自动转付费。",
            "support": "复核公式与可复现计算错误，定制、人工服务及模型消费另计。仅处理有限数值，数组上限512项，不支持财务精度承诺。",
            "failure": "无权限拒绝调用。参数、除零或范围错误返回422，修正输入后重试。版本异常按签名收据回滚。",
        },
    }


def _selection(conn, actor, tool_id, body):
    if set(body) == {"review_sha256", "version"} and isinstance(body["review_sha256"], str):
        item = _review_row(conn, actor, tools._tool_row(conn, actor, tool_id))
        if item and item["review_sha256"] == body["review_sha256"]:
            import re

            version = body["version"]
            if not isinstance(version, str) or not re.fullmatch(
                r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", version
            ):
                raise tools.ToolLifecycleError("invalid_version", "请指定明确的模块版本", 400)
            manifest = {**item["proposal"], "version": version}
            return manifest, {**body, "manifest_sha256": canonical_digest(manifest)}
    raise tools.ToolLifecycleError("stale_review", "没有符合当前授权及复算证据的候选", 409)


def prepare_candidate(actor, tool_id, body):
    """Approve a private staging build only. This grants no purchase or listing."""
    tools._require_admin(actor)
    with closing(tools._connect()) as conn, tools._tx(conn):
        manifest, detail = _selection(conn, actor, tool_id, body)
        tools._audit(conn, actor, "product_candidate_prepared", tool_id, detail)
    return manifest


def build_candidate(actor, tool_id, body, *, out_dir, private_key):
    """Trusted packaging worker only. Never accept a key or path from HTTP."""
    import tempfile
    from pathlib import Path

    from scripts.build_mod import build_xcemp

    tools._require_admin(actor)
    with closing(tools._connect()) as conn, tools._tx(conn):
        manifest, detail = _selection(conn, actor, tool_id, body)
        record = conn.execute(
            """SELECT detail_json FROM events WHERE tenant_id=? AND tool_id=?
            AND actor_id=? AND actor_role='admin' AND kind='product_candidate_prepared'
            ORDER BY id DESC LIMIT 1""",
            (actor.tenant_id, tool_id, actor.actor_id),
        ).fetchone()
        if not record or json.loads(record[0]) != detail:
            raise tools.ToolLifecycleError("preparation_required", "需要复核指定版本和证据", 409)
        with tempfile.TemporaryDirectory() as stage:
            root = Path(stage)
            (root / "manifest.json").write_text(
                json.dumps(manifest, sort_keys=True, ensure_ascii=False), encoding="utf8"
            )
            (root / "backend").mkdir()
            (root / "backend/blueprints.py").write_text(
                "from app.mod_sdk.reviewed_calculation import register\n\n"
                "def register_fastapi_routes(app, mod_id):\n    register(app, mod_id, __file__)\n",
                encoding="utf8",
            )
            return build_xcemp(root, out_dir, sign=True, private_key=private_key)

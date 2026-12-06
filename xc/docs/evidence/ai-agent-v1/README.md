# AI Agent V1 证据目录

> **状态（2026-06-05）**：Phase 1-4 留证已闭环。Phase 1（写链路 demo）+ Phase 2（7 场景 demo）+ Phase 4（Mod 商店 + ERP 端到端）均已落盘；Phase 3（RAG + 工作流新节点）代码就绪并随 V0 V1 一并验证。

## 文件说明

| 文件 | 来源 | 说明 |
|------|------|------|
| `create-order-auto-*.json` | `run_demo_create_order.py --strategy auto` | 自动批准 + 完整执行 |
| `create-order-interactive-*.json` | `run_demo_create_order.py --strategy interactive` | 挂起审批 + 不执行 |
| `create-order-reject-*.json` | `run_demo_create_order.py --strategy reject` | 自动拒绝 + 不执行 |
| `scenario-N-*.json` | `run_demo_v1.py --scenario N` | 7 场景 V1 demo（N=1..7） |
| `e2e-modstore-*-auto.json` | `run_e2e_modstore.py --strategy auto` | Mod 商店端到端：mock 全部跑通 |
| `e2e-modstore-*-interactive.json` | `run_e2e_modstore.py --strategy interactive` | Mod 商店端到端：挂起审批 |
| `e2e-modstore-*-reject.json` | `run_e2e_modstore.py --strategy reject` | Mod 商店端到端：自动拒绝 |
| `e2e-modstore-*-live-real-order.json` | Mod 商店端到端 live | 真实 Mod 订单 `MOD17806547526741` ¥9.90 走通（详见 [`mod-pilot-blockers.md`](../../mod-pilot-blockers.md)） |
| `e2e-erp-*-auto.json` | `run_e2e_erp.py --strategy auto` | ERP 端到端：客户下单 → 审单 → 发货 → 通知 → Excel |
| `e2e-erp-*-interactive.json` | `run_e2e_erp.py --strategy interactive` | ERP 端到端：挂起审批 |

## 字段说明（与 V0 兼容 + 扩展）

```json
{
  "generated_at": "2026-06-05T12:00:00Z",
  "input_message": "...",
  "execution_mode": "live|mock",
  "approval_strategy": "auto|interactive|reject|null",
  "plan_id": "v1-...",
  "intent": "create_order_for_unit",
  "risk_level": "medium",
  "nodes": [...],
  "gated_decision": {
    "risk_decision": {...},
    "node_decisions": [...],
    "approval_request_ids": [...],
    "all_approved": true,
    "pending_approval": false,
    "any_rejected": false
  },
  "success": true,
  "message": "工作流执行完成",
  "node_results_summary": [...]
}
```

## 历史回执与当前验证

上表列出生成这些历史 JSON 的脚本。原脚本及参数可按固定提交查阅。[V1 脚本归档](https://github.com/xcagi/XCagi/tree/92c2463bf6c166f98c0e086737d68c9f8701d89b/xc/scripts/ai_agent_v1)

从本仓的 `xc/` 目录校验历史回执结构，或运行现行工作流与销售业务回归。

```bash
bash scripts/ai_agent_v1/v1-checklist.sh --verify
python -m pytest tests/langgraph_absorption/test_langgraph_runtime_contract.py
python -m pytest tests/test_application/test_sales_closed_loop_restart.py
```

工作流专项运行当前宿主执行器，覆盖等待、失败、检查点恢复及重放。销售专项使用隔离业务库核对订单、库存及重启后的交付。

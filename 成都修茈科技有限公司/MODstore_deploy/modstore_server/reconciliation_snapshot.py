# mypy: disable-error-code="union-attr"
"""Period aggregation and skill payloads for reconciliation APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from modstore_server.models import AuthorEarning, Transaction
from modstore_server.reconciliation_payments import payment_totals


def compute_period_snapshot(
    session: Any,
    period_start: datetime,
    period_end: datetime,
) -> dict[str, Any]:
    """Aggregate payment, wallet, earning and host data without writes."""
    from modstore_server import reconciliation as facade

    host = facade._fetch_fhd_host_snapshot(period_start, period_end)
    payments = payment_totals(session, period_start, period_end, host)
    wallet_txns = (
        session.query(Transaction)
        .filter(
            Transaction.txn_type.in_({"alipay_wallet", "alipay_recharge", "wallet"}),
            Transaction.created_at >= period_start,
            Transaction.created_at < period_end,
            Transaction.status == "completed",
        )
        .all()
    )
    wallet_top_ups = sum(
        float(transaction.amount or 0)
        for transaction in wallet_txns
        if (transaction.amount or 0) > 0
    )
    earnings = (
        session.query(AuthorEarning)
        .filter(
            AuthorEarning.created_at >= period_start,
            AuthorEarning.created_at < period_end,
        )
        .all()
    )
    author_payable = sum(float(earning.net or 0) for earning in earnings)
    platform_revenue = sum(
        float(earning.gross or 0) - float(earning.net or 0) for earning in earnings
    )
    return {
        **payments,
        "platform_revenue": round(platform_revenue, 2),
        "author_payable": round(author_payable, 2),
        "wallet_top_ups": round(wallet_top_ups, 2),
        "alipay_income": payments["total_gmv"],
    }


def build_skill_payload(
    snap: dict[str, Any],
    *,
    alipay_statement_total_cny: Optional[float],
    previous: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Build the payment-reconcile skill contract and Markdown summary."""
    total_orders = int(snap["total_orders"])
    local_book_total = round(float(snap["alipay_income"]) + float(snap["wallet_top_ups"]), 2)
    diff_amount = 0.0
    diff_count = 0
    matched = total_orders
    status = "ok"
    if alipay_statement_total_cny is not None:
        diff_amount = round(local_book_total - float(alipay_statement_total_cny), 2)
        if abs(diff_amount) > 0.01:
            status = "warning"
            diff_count = 1
            matched = max(total_orders - 1, 0)

    history: Optional[dict[str, Any]] = None
    if previous:
        previous_gmv = float(previous.get("total_gmv") or 0)
        current_gmv = float(snap["total_gmv"])
        delta = round(current_gmv - previous_gmv, 2)
        history = {
            "previous_report_id": previous.get("id"),
            "previous_period_end": previous.get("period_end"),
            "total_gmv_delta_cny": delta,
            "total_gmv_delta_pct": (
                round(100.0 * delta / previous_gmv, 2) if previous_gmv > 0 else None
            ),
        }

    fhd = snap.get("fhd_host_orders") if isinstance(snap.get("fhd_host_orders"), dict) else {}
    modstore = (
        snap.get("modstore_payment_orders")
        if isinstance(snap.get("modstore_payment_orders"), dict)
        else {}
    )
    lines = [
        "## 支付对账预览（只读）",
        "",
        f"- 区间订单数（已支付，含 FHD 宿主）: {total_orders}",
        f"- MODstore payment_orders: {modstore.get('total_orders', '—')} 笔 / {modstore.get('total_gmv', '—')} CNY",
    ]
    if fhd.get("included"):
        lines.append(
            f"- FHD 宿主（PG/JSON）: {fhd.get('total_orders', 0)} 笔 / "
            f"{float(fhd.get('total_gmv') or 0):.2f} CNY"
        )
    else:
        lines.append(f"- FHD 宿主: 未并入（{fhd.get('reason', 'n/a')}）")
    lines.extend(
        [
            f"- 合并 GMV: {snap['total_gmv']:.2f} CNY",
            f"- 钱包充值（Transaction 汇总）: {snap['wallet_top_ups']:.2f} CNY",
            f"- 本地账面收入粗算（GMV+钱包充值）: {local_book_total:.2f} CNY",
            f"- 平台收益 / 作者应付: {snap['platform_revenue']:.2f} / {snap['author_payable']:.2f} CNY",
        ]
    )
    if alipay_statement_total_cny is not None:
        lines.extend(
            [
                f"- RPA 传入支付宝账单汇总: {alipay_statement_total_cny:.2f} CNY",
                f"- 差额（本地粗算 − 账单）: {diff_amount:.2f} CNY",
            ]
        )
    else:
        lines.append("- 未提供 `alipay_statement_total_cny`：未与支付宝侧总额对碰。")
    if history:
        percent = history.get("total_gmv_delta_pct")
        lines.extend(
            [
                "",
                "### 相对上一段已确认报告",
                f"- 上一报告 ID: {history.get('previous_report_id')}",
                f"- GMV 变动: {history.get('total_gmv_delta_cny')} CNY"
                + (f" ({percent}%)" if percent is not None else ""),
            ]
        )
    lines.extend(
        [
            "",
            "### 趋势与归因（LLM）",
            "> 由 `payment-billing-reconciler` 动态阶段基于差异明细生成；本接口仅预留章节。",
        ]
    )
    return {
        "status": status,
        "total_orders": total_orders,
        "matched": matched,
        "diff_count": diff_count,
        "diff_amount_cny": diff_amount,
        "report_md": "\n".join(lines),
        "platform_snapshot": snap,
        "local_book_total_cny": local_book_total,
        "history_vs_previous_period": history,
        "llm_narrative": None,
        "doc_archive_hint": "提交 `doc-knowledge-curator`：将定稿 `report_md` 归档至 MODstore docs/runbooks/ 或内部知识库（勿含密钥）。",
    }

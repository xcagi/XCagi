"""HTTP and delivery entry points for the installed BI workspace."""

import csv
from datetime import date
from io import StringIO
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.mod_sdk.bi_sales import sales_workspace
from app.mod_sdk.mods_bus import import_mod_backend_py

MOD_ID = "xcagi-bi"
PaymentState = Literal["unpaid", "partial", "paid", "refunded"]
STATE_LABELS = {"unpaid": "未收款", "partial": "部分收款", "paid": "已收款", "refunded": "已退款"}


def _analysis():
    return import_mod_backend_py(str(Path(__file__).resolve().parents[1]), MOD_ID, "analysis")


def report_scope(
    start_date: date, end_date: date, currency: Annotated[str, Query(pattern=r"^[A-Z]{3}$")] = "CNY"
):
    if not 0 <= (end_date - start_date).days < 366:
        raise HTTPException(422, "请选择先后顺序正确且不超过 366 天的日期范围")
    return start_date, end_date, currency


ReportScope = Annotated[tuple[date, date, str], Depends(report_scope)]


def report_csv(report):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "开始日期",
            "结束日期",
            "币种",
            "维度",
            "分组",
            "确认订单数",
            "订单金额",
            "订单当前累计已收",
        ]
    )
    scope = (report["start_date"], report["end_date"], report["currency"])

    def write_row(dimension, label, row):
        writer.writerow(
            (*scope, dimension, label, row["order_count"], row["order_amount"], row["paid_amount"])
        )

    write_row("期间合计", "全部", report["kpis"])
    for row in report["trend"]:
        write_row("确认日", row["date"], row)
    for row in report["breakdown"]:
        write_row("当前收款状态", STATE_LABELS[row["payment_state"]], row)
    return output.getvalue().encode("utf-8-sig")


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("BI 扩展包标识不匹配")
    service = _analysis()
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}")

    @router.get("/report")
    def report(request: Request, response: Response, scope: ReportScope):
        with sales_workspace(request) as (db, tenant, codes):
            data = service.sales_report(db, tenant, *scope)
            response.headers["Cache-Control"] = "no-store"
            return dict(
                data,
                can_drilldown="tool.sales.query" in codes,
                can_export="tool.reports.export" in codes,
            )

    @router.get("/orders")
    def orders(
        request: Request,
        response: Response,
        scope: ReportScope,
        payment_state: PaymentState | None = None,
        page: int = Query(1, ge=1, le=10**7),
        page_size: int = Query(25, ge=1, le=100),
    ):
        with sales_workspace(request, "tool.sales.query") as (db, tenant, _):
            response.headers["Cache-Control"] = "no-store"
            return service.sales_orders(
                db, tenant, *scope, payment_state=payment_state, page=page, page_size=page_size
            )

    @router.get("/export")
    def export(request: Request, scope: ReportScope):
        with sales_workspace(request, "tool.reports.export") as (db, tenant, _):
            data = service.sales_report(db, tenant, *scope)
        start, end, currency = scope
        return Response(
            report_csv(data),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="sales-{start}-{end}-{currency}.csv"',
                "Cache-Control": "no-store",
            },
        )

    app.include_router(router)


def verify_delivery(request: Request):
    today = date.today()
    with sales_workspace(request) as (db, tenant, _):
        report = _analysis().sales_report(db, tenant, today, today, "CNY")
    observations = {
        "sales_kpis_readable": "order_amount" in report["kpis"],
        "daily_total_reconciled": report["trend"][0]["order_count"]
        == report["kpis"]["order_count"],
    }
    return {"passed": all(observations.values()), "observations": observations}


def mod_init():
    """BI uses the host business store and needs no local initialization."""

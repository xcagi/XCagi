"""销售合同 Excel 填充与预览。

Phase 3B 从 ``legacy-layer.sales_contract_excel_generate`` 吸收。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import Workbook


def fill_sales_contract_excel_template(
    template_path: Path, template_data: dict[str, Any], output_path: Path
) -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "送货单"
    ws.cell(row=2, column=2, value=str(template_data.get("customer_name") or ""))
    ws.cell(row=3, column=9, value=str(template_data.get("contract_date") or ""))
    products = template_data.get("products") or []
    first = products[0] if isinstance(products, list) and products else {}
    ws.cell(row=5, column=1, value=str(first.get("model_number") or ""))
    ws.cell(row=5, column=2, value=str(first.get("name") or ""))
    ws.cell(row=5, column=3, value=str(first.get("specification") or ""))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)


def read_excel_sales_contract_preview(original: bytes) -> dict[str, Any]:
    """Project the first table of an admitted contract DOCX into the preview contract."""
    from docx import Document
    from docx.table import _Cell

    from app.infrastructure.document_parsing.archive_safety import inspect_office_archive

    inspect_office_archive(original)
    document = Document(BytesIO(original))
    if not document.tables or not document.tables[0].rows:
        raise ValueError("合同原件没有可预览的表格")
    table = document.tables[0]
    rows = iter(table.rows)

    def row_text(row):
        cells = row._tr.tc_lst
        if (
            row.grid_cols_before
            or row.grid_cols_after
            or any(cell.grid_span != 1 or cell.vMerge is not None for cell in cells)
        ):
            raise ValueError("合同表格存在合并或缺省单元格，无法核验列对应关系")
        return [_Cell(cell, table).text for cell in cells]

    headers = [value.strip() for value in row_text(next(rows))]
    if not headers or not all(headers) or len(set(headers)) != len(headers):
        raise ValueError("合同表头为空或重复，无法按列核验样例")
    samples = []
    for row in rows:
        values = row_text(row)
        if any(values):
            samples.append(dict(zip(headers, values, strict=True)))
            break
    return {"success": True, "headers": headers, "sample_rows": samples}


__all__ = [
    "fill_sales_contract_excel_template",
    "read_excel_sales_contract_preview",
]

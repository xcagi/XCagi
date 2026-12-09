"""Deterministic, side-effect-free manufacturing industry business calculations.

These functions are planning/evidence checks only. Stock, BOM, approvals and work
orders remain owned by the existing ERP. A result is not a reservation, production
authorization, quality release, regulatory opinion or committed business record.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

_MAX = Decimal("1000000000")
_QTY = Decimal("0.0001")
_MONEY = Decimal("0.01")
_CODE = re.compile(r"[A-Z0-9][A-Z0-9_.]{0,31}")


def _decimal(value: Any, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("numeric value required")
    if len(str(value)) > 40:
        raise ValueError("numeric value too long")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid numeric value") from exc
    if not result.is_finite() or result < 0 or result > _MAX:
        raise ValueError("quantity or cost outside supported range")
    if positive and result == 0:
        raise ValueError("positive value required")
    if result and result.adjusted() < -4:
        raise ValueError("quantity precision exceeds four decimal places")
    if result != result.quantize(_QTY):
        raise ValueError("quantity precision exceeds four decimal places")
    return result


def _integer(value: Any, *, positive: bool = False) -> int:
    number = _decimal(value, positive=positive)
    if number != number.to_integral_value():
        raise ValueError("whole number required")
    return int(number)


def _text(value: Any, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError("nonempty text required")
    return value.strip()


def _date(value: Any) -> date:
    if type(value) is date:
        return value
    try:
        result = date.fromisoformat(_text(value, limit=10))
    except ValueError as exc:
        raise ValueError("ISO date required") from exc
    if result.isoformat() != value:
        raise ValueError("ISO date required")
    return result


def _rows(rows: Sequence[Mapping[str, Any]], *, limit: int = 1000):
    if not isinstance(rows, (list, tuple)) or not 0 < len(rows) <= limit:
        raise ValueError("nonempty bounded rows required")
    if any(not isinstance(row, Mapping) for row in rows):
        raise ValueError("row must be an object")
    return rows


def _quantity(value: Decimal) -> str:
    if value > _MAX:
        raise ValueError("calculated quantity outside supported range")
    return format(value.quantize(_QTY, rounding=ROUND_CEILING), "f")


def _money(value: Decimal) -> str:
    if value > _MAX:
        raise ValueError("calculated cost outside supported range")
    return format(value.quantize(_MONEY, rounding=ROUND_HALF_UP), "f")


def scale_material_plan(
    *, reference_output: Any, target_output: Any, lines: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Scale a user-specified, approved BOM reference quantity without writing it.

    Each line identifies a material by the ERP product ID; conflicting units
    for the same product are rejected rather than silently converted.
    """
    reference = _decimal(reference_output, positive=True)
    target = _decimal(target_output, positive=True)
    materials: dict[int, tuple[str, Decimal]] = {}
    for line in _rows(lines):
        product_id = _integer(line.get("product_id"), positive=True)
        unit = _text(line.get("unit"), limit=20)
        amount = _decimal(line.get("quantity"), positive=True)
        old_unit, old_amount = materials.get(product_id, (unit, Decimal(0)))
        if unit != old_unit:
            raise ValueError("conflicting units for the same material")
        materials[product_id] = (unit, old_amount + amount)
    return [
        {
            "product_id": product_id,
            "unit": unit,
            "required_quantity": _quantity(amount * target / reference),
        }
        for product_id, (unit, amount) in sorted(materials.items())
    ]


def lot_evidence_gaps(
    *, industry: str, evidence: Mapping[str, Any], as_of: str | date
) -> list[str]:
    """Check the presence of evidence references, never their legal validity.

    The caller must independently resolve the supplied references from an
    authorized document/quality authority before any release or stock write.
    """
    required = {
        "chemical": ("batch_no", "formula_revision_id", "sds_document_id", "warehouse_review_id"),
        "food": ("batch_no", "formula_revision_id", "ingredient_trace_id", "quality_record_id"),
        "medical": ("batch_no", "quality_record_id", "release_review_id", "trace_record_id"),
    }
    if industry not in required or not isinstance(evidence, Mapping):
        raise ValueError("unsupported industry or evidence")
    today = _date(as_of)
    gaps = [
        field
        for field in required[industry]
        if not isinstance(evidence.get(field), str) or not evidence[field].strip()
    ]
    if industry in {"food", "medical"}:
        if not evidence.get("expire_date"):
            gaps.append("expire_date")
        elif _date(evidence["expire_date"]) < today:
            gaps.append("expired")
    return gaps


def plan_expiry_candidates(
    *, product_id: int, warehouse_id: int, quantity: Any, unit: str,
    as_of: str | date, lots: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Earliest-expiry-first quantity proposal from an inventory snapshot.

    Missing lot/expiry, expired or zero-available stock are excluded. An
    expiry candidate is not quality-released stock and cannot be posted.
    """
    pid = _integer(product_id, positive=True)
    wid = _integer(warehouse_id, positive=True)
    remaining = _decimal(quantity, positive=True)
    requested = remaining
    expected_unit = _text(unit, limit=20)
    today = _date(as_of)
    if not isinstance(lots, (list, tuple)) or len(lots) > 1000:
        raise ValueError("bounded inventory rows required")
    candidates: list[tuple[date, str, int, Decimal]] = []
    identities: set[int] = set()
    for lot in lots:
        if not isinstance(lot, Mapping):
            raise ValueError("inventory row must be an object")
        if lot.get("product_id") != pid or lot.get("warehouse_id") != wid:
            raise ValueError("mixed product or warehouse snapshot")
        ledger_id = _integer(lot.get("id"), positive=True)
        if ledger_id in identities:
            raise ValueError("duplicate inventory ledger identity")
        identities.add(ledger_id)
        available = _decimal(lot.get("available_quantity") or 0)
        if not available or not lot.get("batch_no") or not lot.get("expire_date"):
            continue
        expiry = _date(lot["expire_date"])
        if expiry < today:
            continue
        if lot.get("unit") != expected_unit:
            raise ValueError("inventory unit mismatch")
        candidates.append((expiry, _text(lot["batch_no"], limit=50), ledger_id, available))
    proposal = []
    for expiry, batch_no, ledger_id, available in sorted(candidates):
        used = min(remaining, available)
        proposal.append(
            {
                "ledger_id": ledger_id,
                "batch_no": batch_no,
                "expire_date": expiry.isoformat(),
                "quantity": _quantity(used),
            }
        )
        remaining -= used
        if not remaining:
            break
    return {
        "requested_quantity": _quantity(requested),
        "candidate_quantity": _quantity(requested - remaining),
        "shortfall": _quantity(remaining),
        "unit": expected_unit,
        "candidates": proposal,
        "quality_release_verified": False,
        "reservation_created": False,
    }


def _variant_code(value: Any) -> str:
    code = _text(value, limit=32).upper()
    if not _CODE.fullmatch(code):
        raise ValueError("variant code must use letters, digits, underscore or dot")
    return code


def textile_variant_plan(
    *, style: str, variants: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Build unambiguous style/color/size SKU quantities, not product inserts."""
    style_code = _variant_code(style)
    seen: set[tuple[str, str]] = set()
    result = []
    for row in _rows(variants):
        color = _variant_code(row.get("color"))
        size = _variant_code(row.get("size"))
        identity = (color, size)
        if identity in seen:
            raise ValueError("duplicate color/size combination")
        seen.add(identity)
        quantity = _integer(row.get("quantity"), positive=True)
        result.append(
            {
                "style": style_code,
                "color": color,
                "size": size,
                "sku": "-".join((style_code, color, size)),
                "quantity": quantity,
            }
        )
    return result


def print_production_estimate(
    *, quantity: Any, pieces_per_sheet: Any, waste_sheets: Any,
    paper_cost_per_sheet: Any, press_cost_per_sheet: Any, finishing_cost_per_piece: Any,
    setup_cost: Any, setup_minutes: Any, sheets_per_hour: Any, markup_percent: Any = 0,
) -> dict[str, Any]:
    """Calculate a quote and press-time estimate from actual job inputs.

    Does not approve a design proof, create a quotation, reserve a machine,
    or schedule a production order.
    """
    pieces = _integer(quantity, positive=True)
    per_sheet = _integer(pieces_per_sheet, positive=True)
    sheets = (pieces + per_sheet - 1) // per_sheet + _integer(waste_sheets)
    material_cost = Decimal(sheets) * _decimal(paper_cost_per_sheet)
    press_cost = Decimal(sheets) * _decimal(press_cost_per_sheet)
    finishing_cost = Decimal(pieces) * _decimal(finishing_cost_per_piece)
    cost = material_cost + press_cost + finishing_cost + _decimal(setup_cost)
    markup = _decimal(markup_percent)
    if markup > 1000:
        raise ValueError("markup exceeds supported range")
    minutes = _decimal(setup_minutes) + Decimal(sheets * 60) / _decimal(
        sheets_per_hour, positive=True
    )
    return {
        "sheets": sheets,
        "material_cost": _money(material_cost),
        "press_cost": _money(press_cost),
        "finishing_cost": _money(finishing_cost),
        "estimated_cost": _money(cost),
        "estimated_quote": _money(cost * (1 + markup / 100)),
        "estimated_press_minutes": int(minutes.to_integral_value(rounding=ROUND_CEILING)),
        "machine_reserved": False,
    }


def review_print_delivery_cost(*, delivery, source_ref, planned_cost, actual_cost, cost_evidence_ref, revision=None):
    """Review costs against a recorded, fully handled delivery; never post costs."""
    if _text(source_ref, limit=200) != delivery["source_ref"]:
        raise ValueError("印刷生产单号与原交接不符")
    if revision is not None and (type(revision) is not int or revision != delivery["revision"]):
        raise ValueError("交接版本已变化，请重新核对原单")
    if _decimal(delivery["outstanding"]) or delivery["unresolved_receipts"]:
        raise ValueError("尚有未交数量或未处置差异，不能进行完结成本复核")
    planned, actual = _decimal(planned_cost), _decimal(actual_cost)
    if planned != planned.quantize(_MONEY) or actual != actual.quantize(_MONEY):
        raise ValueError("成本金额最多两位小数")
    return {
        "handover_code": delivery["code"], "source_ref": delivery["source_ref"],
        "revision": delivery["revision"], "unit": delivery["unit"],
        "recorded_accepted": delivery["accepted"], "recorded_rejected": delivery["rejected"],
        "cost_evidence_ref": _text(cost_evidence_ref, limit=200),
        "planned_cost": _money(planned), "actual_cost": _money(actual),
        "cost_variance": _money(actual - planned),
        "cost_evidence_verified": False, "financial_posted": False,
    }


def furniture_material_estimate(
    *, parts: Sequence[Mapping[str, Any]], allowance_percent: Any = 0
) -> dict[str, Any]:
    """Net panel area/edge-band estimate; not a cut-optimization or load design."""
    allowance = _decimal(allowance_percent)
    if allowance > 100:
        raise ValueError("allowance exceeds 100 percent")
    seen: set[str] = set()
    area = Decimal(0)
    edge = Decimal(0)
    result = []
    for part in _rows(parts):
        code = _text(part.get("part_code"), limit=64)
        if code in seen:
            raise ValueError("duplicate part code")
        seen.add(code)
        length = _decimal(part.get("length_mm"), positive=True)
        width = _decimal(part.get("width_mm"), positive=True)
        count = _integer(part.get("quantity"), positive=True)
        length_edges = _integer(part.get("length_edges", 0))
        width_edges = _integer(part.get("width_edges", 0))
        if length_edges > 2 or width_edges > 2:
            raise ValueError("each dimension has at most two panel edges")
        part_area = length * width * count / Decimal(1000000)
        part_edge = (length * length_edges + width * width_edges) * count / 1000
        area += part_area
        edge += part_edge
        result.append({"part_code": code, "quantity": count,
                       "net_area_m2": _quantity(part_area), "edge_length_m": _quantity(part_edge)})
    return {
        "parts": result,
        "net_area_m2": _quantity(area),
        "estimated_area_m2": _quantity(area * (1 + allowance / 100)),
        "edge_length_m": _quantity(edge),
        "cut_layout_verified": False,
    }

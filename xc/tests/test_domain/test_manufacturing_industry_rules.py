from datetime import date

import pytest

from app.domain.app_pure.manufacturing_industry_rules import (
    furniture_material_estimate,
    lot_evidence_gaps,
    plan_expiry_candidates,
    print_production_estimate,
    review_print_delivery_cost,
    scale_material_plan,
    textile_variant_plan,
)


def test_formula_plan_uses_reference_output_and_aggregates_same_material():
    lines = [
        {"product_id": 8, "unit": "kg", "quantity": "2.5"},
        {"product_id": 8, "unit": "kg", "quantity": "0.5"},
        {"product_id": 2, "unit": "kg", "quantity": "1"},
    ]
    assert scale_material_plan(reference_output=10, target_output=25, lines=lines) == [
        {"product_id": 2, "unit": "kg", "required_quantity": "2.5000"},
        {"product_id": 8, "unit": "kg", "required_quantity": "7.5000"},
    ]
    lines[1]["unit"] = "g"
    with pytest.raises(ValueError, match="conflicting units"):
        scale_material_plan(reference_output=10, target_output=25, lines=lines)


@pytest.mark.parametrize("invalid", [0, -1, True, "NaN", "Infinity", "0.00001", "1e10000"])
def test_formula_rejects_invalid_output(invalid):
    with pytest.raises(ValueError):
        scale_material_plan(
            reference_output=10, target_output=invalid,
            lines=[{"product_id": 1, "unit": "kg", "quantity": 2}],
        )


@pytest.mark.parametrize(
    ("industry", "evidence", "expected"),
    [
        ("chemical", {"batch_no": "A", "formula_revision_id": "R1"}, [
            "sds_document_id", "warehouse_review_id",
        ]),
        ("food", {"batch_no": "F", "formula_revision_id": "R", "ingredient_trace_id": "I",
                  "quality_record_id": "Q", "expire_date": "2026-12-07"}, ["expired"]),
        ("medical", {"batch_no": "M", "quality_record_id": "Q", "expire_date": "2026-12-09"},
         ["release_review_id", "trace_record_id"]),
    ],
)
def test_industry_evidence_requirements_are_distinct(industry, evidence, expected):
    assert lot_evidence_gaps(industry=industry, evidence=evidence, as_of="2026-12-08") == expected


def _lot(ledger_id, expiry, available, batch=None):
    return {"id": ledger_id, "product_id": 3, "warehouse_id": 8, "unit": "kg",
            "batch_no": batch or f"B{ledger_id}", "expire_date": expiry,
            "available_quantity": available}


def test_fefo_candidates_exclude_expired_unknown_and_zero_stock():
    lots = [
        _lot(1, "2026-12-20", 7), _lot(2, "2026-12-09", 3),
        _lot(3, "2026-12-07", 50), _lot(4, None, 50),
        _lot(5, "2026-12-08", 0),
    ]
    result = plan_expiry_candidates(product_id=3, warehouse_id=8, quantity=12,
                                    unit="kg", as_of=date(2026, 12, 8), lots=lots)
    assert [row["ledger_id"] for row in result["candidates"]] == [2, 1]
    assert result["candidate_quantity"] == "10.0000"
    assert result["shortfall"] == "2.0000"
    assert result["reservation_created"] is False
    assert result["quality_release_verified"] is False


def test_fefo_duplicate_identity_and_mixed_warehouse_fail_closed():
    lot = _lot(1, "2026-12-20", 7)
    args = dict(product_id=3, warehouse_id=8, quantity=2, unit="kg", as_of="2026-12-08")
    with pytest.raises(ValueError, match="duplicate"):
        plan_expiry_candidates(**args, lots=[lot, lot])
    with pytest.raises(ValueError, match="mixed"):
        plan_expiry_candidates(**args, lots=[{**lot, "warehouse_id": 9}])
    with pytest.raises(ValueError, match="unit mismatch"):
        plan_expiry_candidates(**args, lots=[{**lot, "unit": "g"}])


def test_textile_color_size_plan_and_normalized_duplicate_rejection():
    variants = [{"color": "red", "size": "M", "quantity": 12},
                {"color": "RED", "size": "L", "quantity": 8}]
    assert [row["sku"] for row in textile_variant_plan(style="A01", variants=variants)] == [
        "A01-RED-M", "A01-RED-L",
    ]
    with pytest.raises(ValueError, match="duplicate"):
        textile_variant_plan(style="A01", variants=variants + [
            {"color": "RED", "size": "m", "quantity": 1}
        ])


def test_print_quote_includes_sheet_roundup_waste_finishing_setup_and_time():
    args = dict(quantity=101, pieces_per_sheet=4, waste_sheets=2,
                paper_cost_per_sheet="1.5", press_cost_per_sheet="0.5",
                finishing_cost_per_piece="0.1", setup_cost=10,
                setup_minutes=12, sheets_per_hour=120, markup_percent=20)
    result = print_production_estimate(**args)
    assert result["sheets"] == 28
    assert result["estimated_cost"] == "76.10"
    assert result["estimated_quote"] == "91.32"
    assert result["estimated_press_minutes"] == 26
    assert result["machine_reserved"] is False
    with pytest.raises(ValueError):
        print_production_estimate(**{**args, "pieces_per_sheet": 0})


def test_furniture_dimensions_area_edge_and_allowance():
    parts = [{"part_code": "A", "length_mm": 1000, "width_mm": 500, "quantity": 2,
              "length_edges": 2, "width_edges": 1}]
    result = furniture_material_estimate(parts=parts, allowance_percent=10)
    assert result["net_area_m2"] == "1.0000"
    assert result["estimated_area_m2"] == "1.1000"
    assert result["edge_length_m"] == "5.0000"
    assert result["cut_layout_verified"] is False
    with pytest.raises(ValueError):
        furniture_material_estimate(parts=[{**parts[0], "length_edges": 3}])



def test_print_delivery_cost_review_is_not_financial_posting():
    delivery = dict(code="H1", source_ref="P1", revision=3, unit="册",
                    accepted="90", rejected="10", outstanding="0", unresolved_receipts=0)
    args = dict(source_ref="P1", planned_cost="100.00", actual_cost="110.25", cost_evidence_ref="C1")
    result = review_print_delivery_cost(delivery=delivery, **args)
    assert result["cost_variance"] == "10.25"
    assert result["revision"] == 3
    assert result["recorded_accepted"] == "90"
    assert result["cost_evidence_verified"] is result["financial_posted"] is False
    assert review_print_delivery_cost(delivery=delivery, **{**args, "actual_cost": "90"})["cost_variance"] == "-10.00"
    for changes in ({"source_ref": "wrong"}, {"revision": 2}, {"revision": True},
                    {"actual_cost": "-1"}, {"actual_cost": "1.001"}, {"cost_evidence_ref": " "}):
        with pytest.raises(ValueError):
            review_print_delivery_cost(delivery=delivery, **{**args, **changes})
    for changes in ({"outstanding": "1"}, {"unresolved_receipts": 1}):
        with pytest.raises(ValueError):
            review_print_delivery_cost(delivery={**delivery, **changes}, **args)

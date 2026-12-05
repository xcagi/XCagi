"""app/domain/services/conversation/chinese_number 单测。"""

from __future__ import annotations

import pytest

from app.domain.conversation.services.chinese_number import (
    cn_to_number,
    extract_number_from_text,
    parse_quantity_with_unit,
)


class TestCnToNumber:
    def test_single_digits(self) -> None:
        assert cn_to_number("五") == 5
        assert cn_to_number("零") == 0

    @pytest.mark.parametrize(
        ("text", "number"),
        [
            ("十", 10),
            ("一十", 10),
            ("十一", 11),
            ("十九", 19),
            ("二十", 20),
            ("两十", 20),
            ("二十八", 28),
            ("九十", 90),
            ("九十九", 99),
        ],
    )
    def test_tens_across_quantity_entry_points(self, text: str, number: int) -> None:
        assert cn_to_number(text) == number
        assert extract_number_from_text(f"来{text}桶") == number
        assert parse_quantity_with_unit(f"共{text} 箱", "箱") == number

    @pytest.mark.parametrize("text", ["十十", "一百二十", "九十九十"])
    def test_rejects_the_whole_unsupported_numeral(self, text: str) -> None:
        assert cn_to_number(text) is None
        assert extract_number_from_text(f"来{text}桶") is None
        assert parse_quantity_with_unit(f"来{text}桶") is None

    def test_invalid_returns_none(self) -> None:
        assert cn_to_number("") is None
        assert cn_to_number("一百") is None


class TestExtractNumber:
    def test_arabic_first(self) -> None:
        assert extract_number_from_text("来3桶") == 3

    @pytest.mark.parametrize("text", ["万科来五桶", "百货店要五桶"])
    def test_place_units_in_names_do_not_hide_a_quantity(self, text: str) -> None:
        assert extract_number_from_text(text) == 5

    def test_chinese_fallback(self) -> None:
        assert extract_number_from_text("来五桶") == 5


class TestParseQuantityWithUnit:
    def test_arabic_with_unit(self) -> None:
        assert parse_quantity_with_unit("共10桶", unit="桶") == 10

    def test_chinese_with_unit(self) -> None:
        assert parse_quantity_with_unit("要五桶", unit="桶") == 5

    def test_no_match(self) -> None:
        assert parse_quantity_with_unit("随便说说", unit="桶") is None

"""Tests for app.http.route_inventory."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


from app.http.route_inventory import (
    hide_trailing_slash_openapi_duplicates,
)


class TestHideTrailingSlashOpenapiDuplicates:
    def test_no_routes_returns_zero(self):
        app = MagicMock()
        app.routes = []
        result = hide_trailing_slash_openapi_duplicates(app)
        assert result == 0

    def test_non_api_routes_skipped(self):
        app = MagicMock()
        app.routes = [MagicMock()]
        # Not an APIRoute instance, should be skipped
        with patch(
            "app.utils.openapi_path.normalize_path_template",
            side_effect=lambda x: x.rstrip("/"),
        ):
            result = hide_trailing_slash_openapi_duplicates(app)
            assert result == 0

"""Remote catalog loading, page composition and package lookup."""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from tests.fixtures.mod_store_routes import catalog_rows, load_store_routes, store_client

store_routes = load_store_routes(market_session=False)


def run_sync(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class TestRemoteRows:
    """Cover all branches of _remote_rows."""

    def test_empty_iter_returns_empty_list(self):
        """No packages from catalog → empty list."""

        async def _empty_iter():
            if False:
                yield {}

        with patch.object(store_routes, "iter_catalog_packages", _empty_iter):
            with patch.object(store_routes, "_installed_by_id", return_value={}):
                result = run_sync(store_routes._remote_rows())
        assert result == []

    def test_row_with_empty_mid_skipped(self):
        """Branch: mid is empty → continue."""

        async def _iter():
            yield {"id": ""}
            yield {"id": "  "}
            yield {"id": "real-mod"}

        with patch.object(store_routes, "iter_catalog_packages", _iter):
            with patch.object(store_routes, "_installed_by_id", return_value={}):
                result = run_sync(store_routes._remote_rows())
        assert len(result) == 1
        assert result[0]["id"] == "real-mod"

    def test_hidden_infra_mod_without_public_listing_skipped(self):
        """Branch: is_infrastructure_mod_hidden_from_store=True and no public_listing → skip."""

        async def _iter():
            yield {"id": "hidden-mod", "public_listing": False}
            yield {"id": "visible-mod", "public_listing": True}

        old = sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(
            side_effect=lambda mid: mid == "hidden-mod"
        )
        try:
            with patch.object(store_routes, "iter_catalog_packages", _iter):
                with patch.object(store_routes, "_installed_by_id", return_value={}):
                    result = run_sync(store_routes._remote_rows())
        finally:
            sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store = old
        ids = [r["id"] for r in result]
        assert "hidden-mod" not in ids
        assert "visible-mod" in ids

    def test_hidden_infra_mod_with_public_listing_included(self):
        """Branch: hidden but public_listing=True → included."""

        async def _iter():
            yield {"id": "hidden-listed", "public_listing": True}

        old = sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=True)
        try:
            with patch.object(store_routes, "iter_catalog_packages", _iter):
                with patch.object(store_routes, "_installed_by_id", return_value={}):
                    result = run_sync(store_routes._remote_rows())
        finally:
            sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store = old
        assert len(result) == 1
        assert result[0]["id"] == "hidden-listed"

    def test_http_exception_caught_returns_empty(self):
        """Branch: HTTPException from iter → caught, return empty."""

        async def _iter():
            raise HTTPException(status_code=503, detail="catalog down")
            yield {}  # never reached

        with patch.object(store_routes, "iter_catalog_packages", _iter):
            with patch.object(store_routes, "_installed_by_id", return_value={}):
                result = run_sync(store_routes._remote_rows())
        assert result == []


class TestMapMarketCatalogPageHintBranch:
    """Cover the hint truthy branch at line 258->260."""

    def test_hint_truthy_sets_store_collection(self):
        """When collection_hint is truthy, info['store_collection'] = hint."""
        sys.modules["app.application.mod_store_catalog_app"].is_public_catalog_row = MagicMock(
            return_value=True
        )
        sys.modules["app.application.mod_store_catalog_app"].market_item_to_package_row = MagicMock(
            return_value={"id": "p1", "commerce": {"collection": "from_commerce"}}
        )
        sys.modules["app.mod_sdk.host_foundation"].catalog_store_collection = MagicMock(
            return_value=""
        )
        with patch.object(store_routes, "_installed_by_id", return_value={}):
            items, total = run_sync(
                store_routes._map_market_catalog_page(
                    {"items": [{"id": "p1"}], "total": 1},
                    collection_hint="hint_value",
                )
            )
        assert len(items) == 1
        assert items[0]["store_collection"] == "hint_value"

    def test_hint_empty_falls_back_to_commerce_collection(self):
        """When collection_hint is empty, use commerce collection."""
        sys.modules["app.application.mod_store_catalog_app"].is_public_catalog_row = MagicMock(
            return_value=True
        )
        sys.modules["app.application.mod_store_catalog_app"].market_item_to_package_row = MagicMock(
            return_value={"id": "p1", "commerce": {"collection": "commerce_coll"}}
        )
        sys.modules["app.mod_sdk.host_foundation"].catalog_store_collection = MagicMock(
            return_value=""
        )
        with patch.object(store_routes, "_installed_by_id", return_value={}):
            items, total = run_sync(
                store_routes._map_market_catalog_page(
                    {"items": [{"id": "p1"}], "total": 1},
                    collection_hint="",
                )
            )
        assert len(items) == 1
        assert items[0]["store_collection"] == "commerce_coll"


class TestCombinedRows:
    """Cover the full _combined_rows flow."""

    def test_merges_remote_and_installed(self):
        """Remote rows + installed-only rows are merged."""
        remote_rows = [{"id": "r1", "source": "remote"}, {"id": "r2", "source": "remote"}]
        installed_map = {
            "r1": {"id": "r1", "source": "local", "is_installed": True},
            "i1": {"id": "i1", "source": "local", "is_installed": True},
        }
        with (
            patch.object(store_routes, "_installed_by_id", return_value=installed_map),
            patch.object(store_routes, "_remote_rows", AsyncMock(return_value=remote_rows)),
            patch.object(store_routes, "_inject_host_foundation_row") as mock_inject,
            patch("app.mod_sdk.host_foundation.inject_aux_employee_pack_rows") as mock_aux,
        ):
            available, installed_visible = run_sync(store_routes._combined_rows())
        # r1 already in remote (seen), i1 is new
        ids = [r["id"] for r in available]
        assert "r1" in ids
        assert "r2" in ids
        assert "i1" in ids
        # installed_visible includes all installed (none hidden by default stub)
        installed_ids = [r["id"] for r in installed_visible]
        assert "r1" in installed_ids
        assert "i1" in installed_ids
        mock_inject.assert_called_once()
        mock_aux.assert_called_once()

    def test_hidden_installed_mod_excluded_from_installed_visible(self):
        """Hidden infra mod excluded from installed_visible list."""
        remote_rows = []
        installed_map = {
            "hidden-1": {"id": "hidden-1", "source": "local", "is_installed": True},
            "visible-1": {"id": "visible-1", "source": "local", "is_installed": True},
        }
        old = sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(
            side_effect=lambda mid: mid == "hidden-1"
        )
        try:
            with (
                patch.object(store_routes, "_installed_by_id", return_value=installed_map),
                patch.object(store_routes, "_remote_rows", AsyncMock(return_value=remote_rows)),
                patch.object(store_routes, "_inject_host_foundation_row"),
                patch("app.mod_sdk.host_foundation.inject_aux_employee_pack_rows"),
            ):
                available, installed_visible = run_sync(store_routes._combined_rows())
        finally:
            sys.modules["app.mod_sdk.host_foundation"].is_infrastructure_mod_hidden_from_store = old
        # hidden-1 not added to available (already not in seen, but hidden)
        avail_ids = [r["id"] for r in available]
        assert "hidden-1" not in avail_ids
        assert "visible-1" in avail_ids
        # hidden-1 excluded from installed_visible
        vis_ids = [r["id"] for r in installed_visible]
        assert "hidden-1" not in vis_ids
        assert "visible-1" in vis_ids


class TestModStoreDetailsFallback:
    """Cover the fallback branches in mod_store_details."""

    def test_empty_versions_list_falls_through_to_local(self):
        """Branch: versions list is empty → falls through to combined_rows."""
        rows = [
            {
                "id": "local-mod",
                "name": "Local",
                "version": "1.0",
                "author": "A",
                "description": "D",
                "source": "local",
                "catalog_base_url": "",
            }
        ]
        with (
            patch.object(
                store_routes,
                "catalog_get_json",
                AsyncMock(return_value={"versions": []}),
            ),
            catalog_rows(available=rows),
        ):
            with store_client() as client:
                resp = client.get("/mod/local-mod/details")
        assert resp.status_code == 200
        assert resp.json()["data"]["source"] == "local"

    def test_versions_not_list_falls_through_to_local(self):
        """Branch: versions is not a list → falls through."""
        rows = [
            {
                "id": "local-mod",
                "name": "Local",
                "version": "1.0",
                "author": "A",
                "description": "D",
                "source": "local",
                "catalog_base_url": "",
            }
        ]
        with (
            patch.object(
                store_routes,
                "catalog_get_json",
                AsyncMock(return_value={"versions": "not-a-list"}),
            ),
            catalog_rows(available=rows),
        ):
            with store_client() as client:
                resp = client.get("/mod/local-mod/details")
        assert resp.status_code == 200
        assert resp.json()["data"]["id"] == "local-mod"

    def test_for_loop_finds_matching_row(self):
        """Branch: 561->560 — for loop finds matching row in combined_rows."""
        rows = [
            {
                "id": "found-mod",
                "name": "Found",
                "version": "2.0",
                "author": "B",
                "description": "Found desc",
                "source": "local",
                "catalog_base_url": "https://x.com",
            }
        ]
        with (
            patch.object(
                store_routes,
                "catalog_get_json",
                AsyncMock(side_effect=HTTPException(status_code=404, detail="not found")),
            ),
            catalog_rows(available=rows),
        ):
            with store_client() as client:
                resp = client.get("/mod/found-mod/details")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["id"] == "found-mod"
        assert data["name"] == "Found"
        assert data["source"] == "local"

    def test_for_loop_no_match_raises_404(self):
        """Branch: for loop finds no match → 404."""
        rows = [
            {
                "id": "other-mod",
                "name": "Other",
                "version": "1.0",
                "author": "",
                "description": "",
                "source": "local",
                "catalog_base_url": "",
            }
        ]
        with (
            patch.object(
                store_routes,
                "catalog_get_json",
                AsyncMock(side_effect=HTTPException(status_code=404, detail="not found")),
            ),
            catalog_rows(available=rows),
        ):
            with store_client() as client:
                resp = client.get("/mod/missing-mod/details")
        assert resp.status_code == 404


class TestRemoteToModInfoEdgeCases:
    """Cover additional edge cases in _remote_to_mod_info."""

    def test_pkg_id_fallback_when_no_id(self):
        """Branch: id missing → uses pkg_id."""
        info = store_routes._remote_to_mod_info({"pkg_id": "from-pkg"}, set())
        assert info["id"] == "from-pkg"
        assert info["pkg_id"] == "from-pkg"

    def test_publisher_fallback_for_author(self):
        """Branch: author missing → uses publisher."""
        info = store_routes._remote_to_mod_info({"id": "m1", "publisher": "PubCo"}, set())
        assert info["author"] == "PubCo"

    def test_commerce_seller_fallback_for_author(self):
        """Branch: author and publisher missing → uses commerce.seller."""
        info = store_routes._remote_to_mod_info({"id": "m1", "commerce": {"seller": "SellerInc"}}, set())
        assert info["author"] == "SellerInc"

    def test_download_count_fallback_to_total_downloads(self):
        """Branch: download_count missing → uses total_downloads."""
        info = store_routes._remote_to_mod_info({"id": "m1", "total_downloads": 999}, set())
        assert info["download_count"] == 999

    def test_total_downloads_fallback_to_download_count(self):
        """Branch: total_downloads missing → uses download_count."""
        info = store_routes._remote_to_mod_info({"id": "m1", "download_count": 42}, set())
        assert info["total_downloads"] == 42

    def test_created_at_fallback_to_updated_at(self):
        """Branch: created_at missing → uses updated_at."""
        info = store_routes._remote_to_mod_info({"id": "m1", "updated_at": "2025-01-01"}, set())
        assert info["created_at"] == "2025-01-01"

    def test_license_passed_through(self):
        """Branch: license field passed through."""
        info = store_routes._remote_to_mod_info({"id": "m1", "license": "MIT"}, set())
        assert info["license"] == "MIT"

    def test_sha256_passed_through(self):
        """Branch: sha256 field passed through."""
        info = store_routes._remote_to_mod_info({"id": "m1", "sha256": "abc123"}, set())
        assert info["sha256"] == "abc123"

    def test_artifact_defaults_to_mod(self):
        """Branch: artifact missing → defaults to 'mod'."""
        info = store_routes._remote_to_mod_info({"id": "m1"}, set())
        assert info["artifact"] == "mod"

    def test_public_listing_false_by_default(self):
        """Branch: public_listing missing → False."""
        info = store_routes._remote_to_mod_info({"id": "m1"}, set())
        assert info["public_listing"] is False

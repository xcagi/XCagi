"""Host foundation and edition bootstrapping and their on-disk results."""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

from tests.fixtures.mod_store_routes import load_store_routes, store_client

store_routes = load_store_routes(market_session=True)


def run_sync(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class TestInjectHostFoundationRow:
    _HF_ID = "xcagi-host-foundation-employee"

    def _call(self, available, installed_ids=None):
        store_routes._inject_host_foundation_row(available, installed_ids or set())

    def test_already_present_early_return(self):
        """Branch: HF row already in available → early return, no insert."""
        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=False)
        try:
            available = [{"id": self._HF_ID, "name": "Host Foundation"}]
            original_len = len(available)
            self._call(available)
            assert len(available) == original_len
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden

    def test_not_present_inserts_at_front(self):
        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=False)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=False
        )
        try:
            available = [{"id": "other-mod"}]
            self._call(available)
            assert available[0]["id"] == self._HF_ID
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed

    def test_infrastructure_mod_hidden_without_public_listing_popped(self):
        """Branch: hidden infra mod without public_listing gets removed."""

        def _is_hidden(mid):
            return mid == "infra-hidden"

        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(side_effect=_is_hidden)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=False
        )
        try:
            available = [{"id": "infra-hidden", "public_listing": False}]
            self._call(available)
            ids = [r["id"] for r in available]
            assert "infra-hidden" not in ids
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed

    def test_infrastructure_mod_with_public_listing_stays(self):
        """Branch: hidden infra mod WITH public_listing stays."""

        def _is_hidden(mid):
            return mid == "infra-listed"

        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(side_effect=_is_hidden)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=False
        )
        try:
            available = [{"id": "infra-listed", "public_listing": True}]
            self._call(available)
            ids = [r["id"] for r in available]
            assert "infra-listed" in ids
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed


class TestInstallHostFoundationRoute:
    def test_success(self):
        with patch.object(
            store_routes,
            "_install_host_foundation_internal",
            AsyncMock(
                return_value=store_routes.ModStoreInstallResult(
                    success=True, message="就绪", data={"ready": True}
                )
            ),
        ):
            with store_client() as client:
                resp = client.post("/install-host-foundation")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_recoverable_error_returns_failure(self):
        with patch.object(
            store_routes,
            "_install_host_foundation_internal",
            AsyncMock(side_effect=OSError("disk error")),
        ):
            with store_client() as client:
                resp = client.post("/install-host-foundation")
        assert resp.status_code == 200
        assert resp.json()["success"] is False
        assert "装包失败" in resp.json()["message"]


class TestBootstrapEditionPackRoute:
    def _set_resolve_edition(self, value="generic"):
        sys.modules["app.mod_sdk.edition_policy"].resolve_edition = MagicMock(return_value=value)

    def _set_assert_allowed(self, exc=None):
        if exc:
            sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
                side_effect=exc
            )
        else:
            sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
                return_value=None
            )

    def _set_bootstrap(self, data):
        sys.modules["app.mod_sdk.edition_bootstrap"].bootstrap_edition_pack = AsyncMock(
            return_value=data
        )

    def test_invalid_edition_returns_400(self):
        self._set_resolve_edition("generic")
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=INVALID")
        assert resp.status_code == 400

    def test_ready_true(self):
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap({"ready": True, "installed_count": 3, "expected_count": 3})
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert "装齐" in resp.json()["message"]

    def test_not_ready_with_failed_catalog_ids(self):
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 1,
                "expected_count": 3,
                "catalog": [
                    {"mod_id": "missing-a", "status": "catalog_failed"},
                    {"mod_id": "missing-b", "status": "missing"},
                    "not-a-dict",  # branch: skip non-dict rows
                ],
                "seed": [
                    {"mod_id": "seed-x", "status": "error"},
                    {"mod_id": "missing-a", "status": "error"},  # dup: not re-added
                ],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert "1/3" in body["message"]
        # at least one failed id appears in the message
        assert "missing-a" in body["message"] or "missing-b" in body["message"]

    def test_permission_error_raises_400(self):
        self._set_resolve_edition("generic")
        self._set_assert_allowed(exc=PermissionError("not allowed"))
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        assert resp.status_code == 400

    def test_not_ready_no_failed_ids_no_hint(self):
        """Branch: no failed_ids → hint is empty → msg has no trailing colon+hint."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 2,
                "catalog": [],
                "seed": [],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=minimal")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert "0/2" in body["message"]

    def test_seed_non_dict_rows_skipped(self):
        """Branch: seed list contains non-dict entries → no AttributeError."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 1,
                "catalog": [],
                "seed": ["not-a-dict", None],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        assert resp.status_code == 200


class TestEnsureHostFoundationEmployeeOnDisk:
    """Cover all branches of _ensure_host_foundation_employee_on_disk."""

    def test_dest_already_exists_returns_early(self):
        """Branch: dest is dir → return (True, 'employee pack present')."""
        with (
            patch("app.infrastructure.mods.employee_registry.get_employee_registry") as mock_reg,
            patch(
                "app.infrastructure.mods.employee_registry.employees_root", return_value="/tmp/emp"
            ),
            patch("os.path.isdir", return_value=True),
        ):
            mock_reg.return_value.mods_root = "/tmp/mods"
            result = run_sync(store_routes._ensure_host_foundation_employee_on_disk())
        assert result == (True, "employee pack present")

    def test_src_missing_returns_false(self):
        """Branch: src not a dir → return (False, '内置员工包目录缺失')."""
        with (
            patch("app.infrastructure.mods.employee_registry.get_employee_registry") as mock_reg,
            patch(
                "app.infrastructure.mods.employee_registry.employees_root", return_value="/tmp/emp"
            ),
            patch("os.path.isdir", side_effect=lambda p: False),
        ):
            mock_reg.return_value.mods_root = "/tmp/mods"
            result = run_sync(store_routes._ensure_host_foundation_employee_on_disk())
        assert result[0] is False
        assert "内置员工包目录缺失" in result[1]

    def test_copytree_success(self):
        """Branch: src exists, copytree succeeds → (True, 'employee pack seeded')."""
        with (
            patch("app.infrastructure.mods.employee_registry.get_employee_registry") as mock_reg,
            patch(
                "app.infrastructure.mods.employee_registry.employees_root", return_value="/tmp/emp"
            ),
            patch(
                "os.path.isdir",
                side_effect=lambda p: p == "/tmp/mods/_employees/xcagi-host-foundation-employee",
            ),
            patch("os.makedirs"),
            patch("shutil.copytree") as mock_copy,
        ):
            mock_reg.return_value.mods_root = "/tmp/mods"
            result = run_sync(store_routes._ensure_host_foundation_employee_on_disk())
        assert result == (True, "employee pack seeded")
        mock_copy.assert_called_once()


class TestInstallHostFoundationInternal:
    """Cover all branches of _install_host_foundation_internal."""

    def test_ensure_fails_returns_failure(self):
        """Branch: _ensure_host_foundation_employee_on_disk fails → return failure."""
        with patch.object(
            store_routes,
            "_ensure_host_foundation_employee_on_disk",
            AsyncMock(return_value=(False, "seed missing")),
        ):
            result = run_sync(store_routes._install_host_foundation_internal(edition=None))
        assert result.success is False
        assert result.message == "seed missing"

    def test_edition_normalized_to_generic_when_invalid(self):
        """Branch: edition not in valid set → 'generic'."""
        with (
            patch.object(
                store_routes,
                "_ensure_host_foundation_employee_on_disk",
                AsyncMock(return_value=(True, "ok")),
            ),
            patch("app.mod_sdk.edition_policy.resolve_edition", return_value=""),
            patch("app.mod_sdk.host_foundation.materialize_host_foundation_bridges") as mock_mat,
        ):
            mock_mat.return_value = {"ready": True, "installed_count": 1, "expected_count": 1}
            result = run_sync(store_routes._install_host_foundation_internal(edition="INVALID"))
        assert result.success is True

    def test_materialize_raises_recoverable_error(self):
        """Branch: materialize_host_foundation_bridges raises RECOVERABLE_ERRORS."""
        with (
            patch.object(
                store_routes,
                "_ensure_host_foundation_employee_on_disk",
                AsyncMock(return_value=(True, "ok")),
            ),
            patch("app.mod_sdk.host_foundation.materialize_host_foundation_bridges") as mock_mat,
        ):
            mock_mat.side_effect = ConnectionError("bridge fail")
            result = run_sync(store_routes._install_host_foundation_internal(edition="generic"))
        assert result.success is False
        assert "展开宿主 bridge 失败" in result.message
        assert result.data["edition"] == "generic"
        assert result.data["ready"] is False

    def test_data_ready_true_returns_success(self):
        """Branch: data.get('ready') is True → success=True."""
        with (
            patch.object(
                store_routes,
                "_ensure_host_foundation_employee_on_disk",
                AsyncMock(return_value=(True, "ok")),
            ),
            patch("app.mod_sdk.host_foundation.materialize_host_foundation_bridges") as mock_mat,
        ):
            mock_mat.return_value = {
                "ready": True,
                "installed_count": 5,
                "expected_count": 5,
            }
            result = run_sync(store_routes._install_host_foundation_internal(edition="full"))
        assert result.success is True
        assert "已就绪" in result.message
        assert "5/5" in result.message

    def test_data_ready_false_returns_failure_with_missing(self):
        """Branch: data.get('ready') is False → success=False with missing_mod_ids."""
        with (
            patch.object(
                store_routes,
                "_ensure_host_foundation_employee_on_disk",
                AsyncMock(return_value=(True, "ok")),
            ),
            patch("app.mod_sdk.host_foundation.materialize_host_foundation_bridges") as mock_mat,
        ):
            mock_mat.return_value = {
                "ready": False,
                "installed_count": 2,
                "expected_count": 5,
                "missing_mod_ids": ["mod-a", "mod-b", "mod-c"],
            }
            result = run_sync(store_routes._install_host_foundation_internal(edition="minimal"))
        assert result.success is False
        assert "2/5" in result.message
        assert "mod-a" in result.message


class TestBootstrapEditionPackLoopBranches:
    """Cover the loop branches in mod_store_bootstrap_edition_pack."""

    def _set_resolve_edition(self, value="generic"):
        sys.modules["app.mod_sdk.edition_policy"].resolve_edition = MagicMock(return_value=value)

    def _set_assert_allowed(self, exc=None):
        if exc:
            sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
                side_effect=exc
            )
        else:
            sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
                return_value=None
            )

    def _set_bootstrap(self, data):
        sys.modules["app.mod_sdk.edition_bootstrap"].bootstrap_edition_pack = AsyncMock(
            return_value=data
        )

    def test_catalog_row_status_not_failed_skipped(self):
        """Branch 836->833: catalog row status not in ('catalog_failed','missing') → skip."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 1,
                "expected_count": 3,
                "catalog": [
                    {"mod_id": "ok-mod", "status": "installed"},
                    {"mod_id": "fail-mod", "status": "catalog_failed"},
                ],
                "seed": [],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        body = resp.json()
        assert body["success"] is False
        assert "fail-mod" in body["message"]
        assert "ok-mod" not in body["message"]

    def test_catalog_non_dict_row_skipped(self):
        """Branch 838->833: catalog row is not dict → continue."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 1,
                "catalog": ["not-a-dict", None, 42],
                "seed": [],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        assert resp.status_code == 200

    def test_seed_row_status_not_failed_skipped(self):
        """Branch 843->840: seed row status not in ('missing','error') → skip."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 2,
                "catalog": [],
                "seed": [
                    {"mod_id": "ok-seed", "status": "installed"},
                    {"mod_id": "err-seed", "status": "error"},
                ],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        body = resp.json()
        assert "err-seed" in body["message"]
        assert "ok-seed" not in body["message"]

    def test_seed_mod_id_already_in_failed_ids_not_re_added(self):
        """Branch 845: seed mid already in failed_ids → not re-added."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 2,
                "catalog": [
                    {"mod_id": "dup-mod", "status": "missing"},
                ],
                "seed": [
                    {"mod_id": "dup-mod", "status": "error"},
                    {"mod_id": "new-mod", "status": "missing"},
                ],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        body = resp.json()
        # dup-mod should appear only once in the hint (first 8)
        msg = body["message"]
        assert msg.count("dup-mod") == 1
        assert "new-mod" in msg

    def test_seed_empty_mod_id_skipped(self):
        """Branch: seed row with empty mod_id → not added."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {
                "ready": False,
                "installed_count": 0,
                "expected_count": 1,
                "catalog": [],
                "seed": [
                    {"mod_id": "", "status": "error"},
                    {"mod_id": "   ", "status": "missing"},
                ],
            }
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        body = resp.json()
        assert body["success"] is False
        # No failed ids in message hint
        assert "：" not in body["message"] or body["message"].endswith("）")

    def test_ready_true_no_loop(self):
        """Branch: ready=True → skip loop entirely."""
        self._set_resolve_edition("generic")
        self._set_assert_allowed()
        self._set_bootstrap(
            {"ready": True, "installed_count": 3, "expected_count": 3, "catalog": [], "seed": []}
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=generic")
        body = resp.json()
        assert body["success"] is True
        assert "装齐" in body["message"]


class TestInstallHostFoundationRouteDeep:
    """Cover deeper branches of install-host-foundation route."""

    def test_edition_query_param_forwarded(self):
        """Edition query param is forwarded to _install_host_foundation_internal."""
        with patch.object(
            store_routes,
            "_install_host_foundation_internal",
            AsyncMock(
                return_value=store_routes.ModStoreInstallResult(
                    success=True, message="ok", data={"ready": True}
                )
            ),
        ) as mock_internal:
            with store_client() as client:
                resp = client.post("/install-host-foundation?edition=full")
        assert resp.status_code == 200
        mock_internal.assert_called_once_with("full")

    def test_none_edition_forwarded(self):
        """No edition query param → None forwarded."""
        with patch.object(
            store_routes,
            "_install_host_foundation_internal",
            AsyncMock(
                return_value=store_routes.ModStoreInstallResult(success=False, message="fail", data=None)
            ),
        ) as mock_internal:
            with store_client() as client:
                resp = client.post("/install-host-foundation")
        assert resp.status_code == 200
        assert resp.json()["success"] is False
        mock_internal.assert_called_once_with(None)


class TestBootstrapEditionPackEditionResolution:
    """Cover edition resolution branches."""

    def test_edition_from_resolve_edition_when_not_provided(self):
        """Branch: edition=None → uses resolve_edition()."""
        sys.modules["app.mod_sdk.edition_policy"].resolve_edition = MagicMock(
            return_value="minimal"
        )
        sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
            return_value=None
        )
        sys.modules["app.mod_sdk.edition_bootstrap"].bootstrap_edition_pack = AsyncMock(
            return_value={"ready": True, "installed_count": 1, "expected_count": 1}
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_edition_whitespace_stripped(self):
        """Branch: edition has whitespace → stripped and lowered."""
        sys.modules["app.mod_sdk.edition_policy"].resolve_edition = MagicMock(
            return_value="generic"
        )
        sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
            return_value=None
        )
        sys.modules["app.mod_sdk.edition_bootstrap"].bootstrap_edition_pack = AsyncMock(
            return_value={"ready": True, "installed_count": 1, "expected_count": 1}
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=  GENERIC  ")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_permission_error_detail_forwarded(self):
        """Branch: PermissionError → 400 with detail."""
        sys.modules["app.mod_sdk.edition_policy"].resolve_edition = MagicMock(
            return_value="generic"
        )
        sys.modules["app.mod_sdk.product_skus"].assert_bootstrap_edition_allowed = MagicMock(
            side_effect=PermissionError("edition not allowed for this SKU")
        )
        with store_client() as client:
            resp = client.post("/bootstrap-edition-pack?edition=full")
        assert resp.status_code == 400
        assert "edition not allowed" in resp.json()["detail"]


class TestInjectHostFoundationRowDeep:
    """Cover additional branches in _inject_host_foundation_row."""

    _HF_ID = "xcagi-host-foundation-employee"

    def test_installed_from_installed_ids(self):
        """Branch: HF pack in installed_ids → installed=True."""
        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=False)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=False
        )
        try:
            available = [{"id": "other"}]
            store_routes._inject_host_foundation_row(available, {self._HF_ID})
            assert available[0]["id"] == self._HF_ID
            assert available[0]["is_installed"] is True
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed

    def test_installed_from_is_host_foundation_pack_installed(self):
        """Branch: is_host_foundation_pack_installed()=True → installed=True."""
        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=False)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=True
        )
        try:
            available = []
            store_routes._inject_host_foundation_row(available, set())
            assert available[0]["id"] == self._HF_ID
            assert available[0]["is_installed"] is True
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed

    def test_hf_pack_not_removed_from_list(self):
        """Branch: HF pack itself is not removed during cleanup loop."""
        old_hidden = sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store
        old_installed = sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed
        sys.modules[
            "app.mod_sdk.host_foundation"
        ].is_infrastructure_mod_hidden_from_store = MagicMock(return_value=True)
        sys.modules["app.mod_sdk.host_foundation"].is_host_foundation_pack_installed = MagicMock(
            return_value=False
        )
        try:
            available = [{"id": self._HF_ID, "public_listing": False}]
            store_routes._inject_host_foundation_row(available, set())
            # HF pack should still be present (not removed even though hidden)
            ids = [r["id"] for r in available]
            assert self._HF_ID in ids
        finally:
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_infrastructure_mod_hidden_from_store = old_hidden
            sys.modules[
                "app.mod_sdk.host_foundation"
            ].is_host_foundation_pack_installed = old_installed

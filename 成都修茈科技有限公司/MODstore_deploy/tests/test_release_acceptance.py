"""release_acceptance 双平台验收判定测试。

覆盖：
- 平台名归一（win32/darwin → win/mac）
- accepted：双平台各有 installed 且无失败
- rejected：任一设备最新状态 failed / rolled_back / revoked
- pending：平台回执不齐 / 无回执
- 同一 installation_id 取最新状态（失败后重装成功 → 不计失败）
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from modstore_server.release_acceptance import (
    judge_release_acceptance,
    normalize_platform,
)


@dataclass
class _Receipt:
    installation_id: str
    platform: str
    status: str
    error: str = ""
    reported_at: datetime | None = None
    target_version: str = "1.0.0.2"
    installed_version: str = "1.0.0.2"
    target_build_sha: str = "b" * 40
    installed_build_sha: str = "b" * 40


def _receipt(
    installation: str,
    platform: str,
    status: str,
    *,
    minutes_ago: int = 5,
    error: str = "",
) -> _Receipt:
    return _Receipt(
        installation_id=installation,
        platform=platform,
        status=status,
        error=error,
        reported_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )


class TestNormalizePlatform:
    def test_aliases(self) -> None:
        assert normalize_platform("win32") == "win"
        assert normalize_platform("darwin") == "mac"
        assert normalize_platform("Windows") == "win"
        assert normalize_platform("macOS") == "mac"

    def test_unknown_passthrough(self) -> None:
        assert normalize_platform("linux") == "linux"
        assert normalize_platform("") == ""


class TestJudge:
    def test_no_receipts_pending(self) -> None:
        result = judge_release_acceptance([], version="1.0.0.2")
        assert result["verdict"] == "pending"
        assert result["reported_devices"] == 0

    def test_dual_platform_installed_accepted(self) -> None:
        rows = [
            _receipt("dev-win", "win32", "installed"),
            _receipt("dev-mac", "darwin", "installed"),
        ]
        result = judge_release_acceptance(rows, version="1.0.0.2")
        assert result["verdict"] == "accepted"
        assert result["per_platform"]["win"]["installed"] == 1
        assert result["per_platform"]["mac"]["installed"] == 1
        assert result["missing_platforms"] == []

    def test_single_platform_pending(self) -> None:
        """只有 Windows 回执健康、macOS 未回传 → 不平级不验收。"""
        rows = [_receipt("dev-win", "win32", "installed")]
        result = judge_release_acceptance(rows, version="1.0.0.2")
        assert result["verdict"] == "pending"
        assert result["missing_platforms"] == ["mac"]

    def test_any_failure_rejected(self) -> None:
        rows = [
            _receipt("dev-win", "win32", "installed"),
            _receipt("dev-mac", "darwin", "installed"),
            _receipt("dev-mac2", "darwin", "failed", error="launch crash"),
        ]
        result = judge_release_acceptance(rows, version="1.0.0.2")
        assert result["verdict"] == "rejected"
        assert result["failures"][0]["error"] == "launch crash"

    def test_rolled_back_rejected(self) -> None:
        rows = [
            _receipt("dev-win", "win32", "installed"),
            _receipt("dev-mac", "darwin", "installed"),
            _receipt("dev-win2", "win32", "rolled_back"),
        ]
        assert judge_release_acceptance(rows, version="1.0.0.2")["verdict"] == "rejected"

    def test_latest_status_wins(self) -> None:
        """同一设备先失败后安装成功：最新状态 installed → 不再计失败。"""
        rows = [
            _receipt("dev-win", "win32", "installed"),
            _receipt("dev-mac", "darwin", "installed"),
            _receipt("dev-mac", "darwin", "failed", minutes_ago=30, error="old crash"),
        ]
        result = judge_release_acceptance(rows, version="1.0.0.2")
        assert result["verdict"] == "accepted"
        assert result["failures"] == []

    def test_reinstall_failure_after_success_rejected(self) -> None:
        """同一设备先成功后失败（更新回滚）：最新状态 failed → rejected。"""
        rows = [
            _receipt("dev-win", "win32", "installed"),
            _receipt("dev-mac", "darwin", "installed"),
            _receipt("dev-win", "win32", "failed", minutes_ago=1, error="post-update crash"),
        ]
        result = judge_release_acceptance(rows, version="1.0.0.2")
        assert result["verdict"] == "rejected"


class TestAcceptanceEndpoint:
    def test_acceptance_endpoint_requires_admin_and_judges(self, client) -> None:
        from modstore_server.models import get_session_factory
        from modstore_server.update_installation_api import (
            UpdateInstallationReceiptBody,
            get_release_acceptance,
            record_update_installation_receipt,
        )

        sf = get_session_factory()
        with sf() as db:
            from modstore_server.models import User

            suffix = uuid.uuid4().hex[:12]
            admin = User(
                username=f"accept_admin_{suffix}",
                email=f"accept_admin_{suffix}@pytest.local",
                password_hash="x",
                is_admin=True,
            )
            plain = User(
                username=f"accept_user_{suffix}",
                email=f"accept_user_{suffix}@pytest.local",
                password_hash="x",
                is_admin=False,
            )
            db.add_all([admin, plain])
            db.commit()
            db.refresh(admin)
            db.refresh(plain)

            version = f"9.9.{uuid.uuid4().int % 9000 + 1000}"
            for platform in ("win32", "darwin"):
                body = UpdateInstallationReceiptBody(
                    installation_id=str(uuid.uuid4()),
                    idempotency_key=f"accept-{uuid.uuid4().hex}",
                    platform=platform,
                    target_version=version,
                    installed_version=version,
                    installed_build_sha="b" * 40,
                    status="installed",
                    reported_at=datetime.now(UTC) - timedelta(minutes=1),
                )
                record_update_installation_receipt(body, db, plain)

            verdict = get_release_acceptance(
                version=version, channel="stable", build_sha="", db=db, user=admin
            )
            assert verdict["verdict"] == "accepted"
            assert verdict["version"] == version

            from fastapi import HTTPException

            with pytest.raises(HTTPException) as excinfo:
                get_release_acceptance(
                    version=version, channel="stable", build_sha="", db=db, user=plain
                )
            assert excinfo.value.status_code == 403

    def test_acceptance_pat_scope_and_admin_boundaries(self, client) -> None:
        import json

        from modstore_server.auth_service import create_access_token, generate_pat
        from modstore_server.models import DeveloperToken, User, get_session_factory

        sf = get_session_factory()
        suffix = uuid.uuid4().hex[:12]
        tokens = {}
        with sf() as db:
            admin = User(
                username=f"pat_admin_{suffix}", email=f"pat_admin_{suffix}@pytest.local",
                password_hash="x", is_admin=True,
            )
            member = User(
                username=f"pat_user_{suffix}", email=f"pat_user_{suffix}@pytest.local",
                password_hash="x", is_admin=False,
            )
            db.add_all([admin, member])
            db.commit()
            db.refresh(admin)
            db.refresh(member)
            for label, uid, scopes, revoked in (
                ("member_reader", member.id, ["release:acceptance:read"], False),
                ("mixed", admin.id, ["release:acceptance:read", "release:acceptance"], False),
                ("reader", admin.id, ["release:acceptance:read"], False),
                ("ok", admin.id, ["release:acceptance"], False),
                ("wrong_scope", admin.id, ["catalog:read"], False),
                ("non_admin", member.id, ["release:acceptance"], False),
                ("revoked", admin.id, ["release:acceptance"], True),
            ):
                raw, prefix, digest = generate_pat()
                db.add(DeveloperToken(
                    user_id=uid, name=label, token_prefix=prefix, token_hash=digest,
                    scopes_json=json.dumps(scopes),
                    revoked_at=datetime.now(UTC) if revoked else None,
                ))
                tokens[label] = raw
            admin_id = admin.id
            db.commit()

        def h(key: str) -> dict[str, str]:
            return {"Authorization": f"Bearer {tokens[key]}"}

        url = "/api/update-installations/receipts/acceptance"
        body = {"issue_number": 99999999, "release_version": "1.0.2.7", "verdict": "pending"}
        reader = h("reader")
        read = client.get(url, params={"version": "1.0.2.7", "build_sha": "a"*40}, headers=reader)
        assert read.status_code == 200 and set(read.json()) == {"version", "build_sha", "verdict", "per_platform"}
        params = {"version": "1.0.2.7", "build_sha": "a"*40}
        for label in ("mixed", "member_reader"):
            assert client.get(url, params=params, headers=h(label)).status_code == 403
        assert client.get(url+"?version=2", params={**params, "build_sha": ["a"*40, "b"*40]}, headers=reader).status_code == 403
        assert client.get(url, params={"version": "1.0.2.7"}, headers=reader).status_code == 403
        assert client.post("/api/work-orders/acceptance", json=body, headers=reader).status_code == 403
        assert client.get("/api/update-installations/receipts", headers=reader).status_code == 403
        ok_get = client.get(url, params={"version": "1.0.2.7", "channel": "stable"}, headers=h("ok"))
        assert ok_get.status_code == 200, ok_get.text
        ok_post = client.post("/api/work-orders/acceptance", json=body, headers=h("ok"))
        assert ok_post.status_code == 200 and ok_post.json().get("ok") is False, ok_post.text
        for key in ("wrong_scope", "non_admin"):
            assert client.get(url, params={"version": "1.0.2.7"}, headers=h(key)).status_code == 403
            assert client.post("/api/work-orders/acceptance", json=body, headers=h(key)).status_code == 403
        assert client.get(url, params={"version": "1.0.2.7"}, headers=h("revoked")).status_code == 401
        assert client.get("/api/update-installations/receipts", headers=h("ok")).status_code == 403
        jwt_h = {"Authorization": f"Bearer {create_access_token(admin_id, 'pat_admin', is_admin=True)}"}
        assert client.get(url, params={"version": "1.0.2.7"}, headers=jwt_h).status_code == 200

    def test_acceptance_filters_by_released_build(self, client) -> None:
        """不同构建的回执不参与同一次发布的验收判定。"""
        from modstore_server.models import User, get_session_factory
        from modstore_server.update_installation_api import (
            UpdateInstallationReceiptBody,
            get_release_acceptance,
            record_update_installation_receipt,
        )

        sf = get_session_factory()
        with sf() as db:
            suffix = uuid.uuid4().hex[:12]
            admin = User(
                username=f"accbuild_admin_{suffix}",
                email=f"accbuild_admin_{suffix}@pytest.local",
                password_hash="x",
                is_admin=True,
            )
            plain = User(
                username=f"accbuild_user_{suffix}",
                email=f"accbuild_user_{suffix}@pytest.local",
                password_hash="x",
                is_admin=False,
            )
            db.add_all([admin, plain])
            db.commit()
            db.refresh(admin)
            db.refresh(plain)

            version = f"9.8.{uuid.uuid4().int % 9000 + 1000}"
            released_sha = "1" * 40
            other_sha = "2" * 40

            def _report(platform: str, build_sha: str, status: str) -> None:
                body = UpdateInstallationReceiptBody(
                    installation_id=str(uuid.uuid4()),
                    idempotency_key=f"accbuild-{uuid.uuid4().hex}",
                    platform=platform,
                    target_version=version,
                    target_build_sha=build_sha,
                    installed_version=version,
                    installed_build_sha=build_sha,
                    status=status,
                    reported_at=datetime.now(UTC) - timedelta(minutes=1),
                )
                record_update_installation_receipt(body, db, plain)

            # 发布构建：win/mac 均健康；另一构建：mac 失败
            _report("win32", released_sha, "installed")
            _report("darwin", released_sha, "installed")
            _report("darwin", other_sha, "failed")

            accepted = get_release_acceptance(
                version=version,
                channel="stable",
                build_sha=released_sha,
                db=db,
                user=admin,
            )
            assert accepted["verdict"] == "accepted", "其它构建的失败不得污染发布构建"

            only_other = get_release_acceptance(
                version=version,
                channel="stable",
                build_sha=other_sha,
                db=db,
                user=admin,
            )
            assert only_other["verdict"] == "rejected"


@pytest.mark.parametrize("count", [1999, 2000, 3000])
@pytest.mark.parametrize("failure_status", ["failed", "rolled_back", "revoked"])
def test_acceptance_keeps_old_device_failure_beyond_global_limit(client, count, failure_status):
    from modstore_server.db.delivery_commerce import UpdateInstallationReceipt
    from modstore_server.models import User, get_session_factory
    from modstore_server.update_installation_api import get_release_acceptance

    with get_session_factory()() as db:
        suffix = uuid.uuid4().hex
        admin = User(
            username=f"acc_{suffix[:12]}",
            email=f"acc_{suffix}@pytest.local",
            password_hash="x",
            is_admin=True,
        )
        db.add(admin)
        db.flush()
        version = f"test-{suffix}"
        sha = "a" * 40
        timestamp = datetime(2026, 1, 1)

        def receipt(
            device, platform, status, offset, *, build=sha, channel="stable", target=version
        ):
            return UpdateInstallationReceipt(
                user_id=admin.id,
                installation_id=f"{suffix}-{device}",
                idempotency_key=uuid.uuid4().hex,
                channel=channel,
                platform=platform,
                target_version=target,
                target_build_sha=build,
                installed_version=target if status == "installed" else "",
                installed_build_sha=build if status == "installed" else "",
                status=status,
                reported_at=timestamp + timedelta(seconds=offset),
            )

        db.add(receipt("old", "win32", failure_status, 0))
        db.add_all(
            receipt("win" if i % 2 else "mac", "win32" if i % 2 else "darwin", "installed", i + 1)
            for i in range(count)
        )
        # These later receipts do not belong to the requested release.
        db.add_all(
            [
                receipt("old", "win32", "installed", count + 1, build="b" * 40),
                receipt("old", "win32", "installed", count + 2, channel="staging"),
                receipt("old", "win32", "installed", count + 3, target=version + "-other"),
            ]
        )
        db.commit()

        def verdict():
            return get_release_acceptance(
                version=version, channel="stable", build_sha=sha.upper(), db=db, user=admin
            )

        rejected = verdict()
        assert rejected["verdict"] == "rejected"
        assert rejected["reported_devices"] == 3
        assert rejected["build_sha"] == sha
        assert rejected["failures"][0]["installation_id"] == f"{suffix}-old"
        assert rejected["failures"][0]["status"] == failure_status

        # Equal timestamps: a higher receipt ID wins deterministically.
        db.add(receipt("old", "win32", "installed", 0))
        db.commit()
        assert verdict()["verdict"] == "accepted"
        assert verdict()["reported_devices"] == 3
        db.add(receipt("old", "win32", failure_status, 0))
        db.commit()
        assert verdict()["verdict"] == "rejected"


@pytest.mark.parametrize("actual", ["", "1.0.0.1", "1.0.0.3"])
def test_wrong_actual_version_rejected_on_write_and_historical_read(actual):
    from fastapi import HTTPException

    from modstore_server.update_installation_api import (
        UpdateInstallationReceiptBody,
        record_update_installation_receipt,
    )

    body = UpdateInstallationReceiptBody(
        installation_id=str(uuid.uuid4()),
        idempotency_key=uuid.uuid4().hex,
        platform="darwin",
        target_version="1.0.0.2",
        installed_version=actual,
        target_build_sha="b" * 40,
        installed_build_sha="b" * 40,
        status="installed",
    )
    # Invalid identity must be rejected before any write or duplicate lookup.
    with pytest.raises(HTTPException) as excinfo:
        record_update_installation_receipt(body, db=None, user=None)
    assert excinfo.value.status_code == 422

    mac = _receipt("dev-mac", "darwin", "installed")
    mac.installed_version = actual
    rows = [
        _receipt("dev-win", "win32", "installed"),
        _receipt("dev-mac", "darwin", "failed", minutes_ago=30),
        mac,
    ]
    verdict = judge_release_acceptance(rows, version="1.0.0.2")
    assert verdict["verdict"] == "rejected"
    assert verdict["per_platform"]["mac"]["installed"] == 0
    assert verdict["failures"][0]["status"] == "invalid_installation_receipt"
    mac.installed_version = "1.0.0.2"
    assert judge_release_acceptance(rows, version="1.0.0.2")["verdict"] == "accepted"


@pytest.mark.parametrize("actual_sha", ["", "c" * 40, "x" * 40])
def test_historical_invalid_actual_sha_is_not_accepted(actual_sha):
    mac = _receipt("dev-mac", "darwin", "installed")
    mac.installed_build_sha = actual_sha
    assert (
        judge_release_acceptance(
            [_receipt("dev-win", "win32", "installed"), mac], version="1.0.0.2"
        )["verdict"]
        == "rejected"
    )

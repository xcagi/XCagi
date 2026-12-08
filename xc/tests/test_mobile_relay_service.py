from __future__ import annotations

from contextlib import contextmanager
import json

import pytest

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.domain.shared_services import mobile_relay_service as relay
from app.utils.operational_errors import BOUNDARY_ERRORS


def test_mobile_relay_account_auth_binding(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'relay-account.db'}")
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def test_db():
        db = session_factory()
        try:
            yield db
            db.commit()
        except BOUNDARY_ERRORS:
            db.rollback()
            raise
        finally:
            db.close()

    monkeypatch.setattr(relay, "get_db", test_db)
    service = relay.MobileRelayService()

    registered = service.register_desktop(
        label="账号绑定电脑",
        device_id="mac-account-1",
        relay_base_url="https://relay.example.test/api",
        capabilities={"codex": True, "host": "192.168.1.9", "port": 42422},
    )
    wrong_code = service.bind_mobile_by_account(
        user_id=9,
        username="account-user",
        relay_id=registered["relay_id"],
        pairing_code="000000",
    )
    assert wrong_code is None
    assert (
        service.bind_mobile_by_account(user_id=9, username="account-user", pairing_code="000000")
        is None
    )
    bound = service.bind_mobile_by_account(
        user_id=9,
        username="account-user",
        pairing_code=registered["pairing_code"],
    )
    assert bound is not None
    assert bound["status"] == "paired"
    assert bound["relay_id"] == registered["relay_id"]
    assert bound["local_base_url"] == "http://192.168.1.9:42422"

    repeated_code = service.bind_mobile_by_account(
        user_id=9,
        username="account-user",
        pairing_code=registered["pairing_code"],
    )
    assert repeated_code is not None
    assert repeated_code["relay_id"] == registered["relay_id"]

    hijack = service.bind_mobile_by_account(
        user_id=10,
        username="other-user",
        pairing_code=registered["pairing_code"],
    )
    assert hijack is None

    assert (
        service.renew_desktop_pairing(relay_id=registered["relay_id"], desktop_token="wrong-token")
        is None
    )
    renewed = service.renew_desktop_pairing(
        relay_id=registered["relay_id"], desktop_token=registered["desktop_token"]
    )
    assert renewed is not None
    assert renewed["relay_id"] == registered["relay_id"]
    assert renewed["pairing_code"] != registered["pairing_code"]
    assert (
        service.bind_mobile_by_account(
            user_id=9, username="account-user", pairing_code=registered["pairing_code"]
        )
        is None
    )
    assert (
        service.bind_mobile_by_account(
            user_id=9, username="account-user", pairing_code=renewed["pairing_code"]
        )
        is not None
    )
    assert (
        service.bind_mobile_by_account(
            user_id=10, username="other-user", pairing_code=renewed["pairing_code"]
        )
        is None
    )

    expired = service.register_desktop(label="过期设备码", device_id="expired-mac", ttl_seconds=60)
    assert expired["relay_base_url"] == relay._public_base_url("")
    with monkeypatch.context() as future:
        future.setattr(
            "app.domain.shared_services.mobile_relay_pairing._utc_now",
            lambda: "9999-01-01T00:00:00+00:00",
        )
        assert (
            service.bind_mobile_by_account(
                user_id=9, username="account-user", pairing_code=expired["pairing_code"]
            )
            is None
        )

    # Expired rows retain their history but release the finite numeric code space.
    with test_db() as db:
        db.execute(
            text("UPDATE mobile_relay_desktops SET expires_at = '2000-01-01' WHERE relay_id = :id"),
            {"id": expired["relay_id"]},
        )
    monkeypatch.setattr(
        "app.domain.shared_services.mobile_relay_pairing.secrets.randbelow",
        lambda _limit: int(expired["pairing_code"]) - 100000,
    )
    recycled = service.register_desktop(label="回收设备码", device_id="new-mac")
    assert recycled["pairing_code"] == expired["pairing_code"]


def test_relay_service_can_accept_a_composition_root_url():
    service = relay.MobileRelayService(default_public_base_url="https://relay-config.test/api")
    assert service._pairing.ports.public_base_url == "https://relay-config.test/api"


def test_completion_push_static_helper_covers_statuses_and_body_sources(monkeypatch):
    """直接覆盖完成推送的状态/正文分支,避免新增旁路拖低全量 branch ratchet。"""
    import app.domain.shared_services.mobile_push as mobile_push

    calls: list[tuple] = []
    monkeypatch.setattr(
        mobile_push,
        "notify_user",
        lambda uid, title, body, data=None: (
            calls.append((uid, title, body, data)) or {"outbox": True}
        ),
    )

    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": "7",
            "kind": "cursor.invoke",
            "status": "failed",
            "task_id": "task-failed",
            "result_json": '{"error_message": "依赖安装失败"}',
        }
    )
    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": 8,
            "kind": "trae.invoke",
            "status": "blocked",
            "task_id": "task-blocked",
            "result": {"answer": "需要你确认分支"},
        }
    )
    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": 9,
            "kind": "codex.invoke",
            "status": "completed",
            "task_id": "task-fallback",
            "result_json": "not-json",
        }
    )

    assert [c[0] for c in calls] == [7, 8, 9]
    assert "任务失败" in calls[0][1]
    # 结果已是端到端密文，云端推送不再携带任何业务正文。
    assert calls[0][2] == "cursor 已结束本次任务，打开对话查看详情。"
    assert "任务受阻" in calls[1][1]
    assert calls[1][2] == "trae 已结束本次任务，打开对话查看详情。"
    assert calls[2][2] == "codex 已结束本次任务，打开对话查看详情。"
    assert calls[2][3]["task_status"] == "completed"


def test_completion_push_static_helper_skips_invalid_uid_and_unknown_status(monkeypatch):
    import app.domain.shared_services.mobile_push as mobile_push

    calls: list[tuple] = []
    monkeypatch.setattr(
        mobile_push,
        "notify_user",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"outbox": True},
    )

    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": "not-int",
            "kind": "codex.invoke",
            "status": "completed",
            "result": {"summary": "不会发送"},
        }
    )
    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": 7,
            "kind": "codex.invoke",
            "status": "mystery",
            "result": {"summary": "不会发送"},
        }
    )

    assert calls == []


def test_completion_push_static_helper_swallows_push_exception(monkeypatch):
    import app.domain.shared_services.mobile_push as mobile_push

    def boom(*_args, **_kwargs):
        raise ConnectionError("push down")

    monkeypatch.setattr(mobile_push, "notify_user", boom)

    relay.MobileRelayService._notify_task_creator(
        {
            "created_by_user_id": 7,
            "kind": "claude.invoke",
            "status": "completed",
            "task_id": "task-push-down",
            "result": {"output": "已完成"},
        }
    )



def test_relay_registration_port_contract_and_legacy_projection(monkeypatch, tmp_path):
    from app.application.mobile_relay_ports import RelayInvalidPort

    engine = create_engine(f"sqlite:///{tmp_path / 'relay-port.db'}")
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def test_db():
        with session_factory.begin() as db:
            yield db

    monkeypatch.setattr(relay, "get_db", test_db)
    service = relay.MobileRelayService()
    good = service.register_desktop(
        label="good", device_id="good", capabilities={"host": "192.0.2.5", "port": "5000"},
    )
    for invalid in ("bad", {"port": 5000}, [], True, -1, 65536, 1.5):
        with pytest.raises(RelayInvalidPort):
            service.register_desktop(
                label="invalid", device_id="invalid",
                capabilities={"host": "192.0.2.5", "port": invalid},
            )
    with test_db() as db:
        assert db.execute(text("SELECT count(*) FROM mobile_relay_desktops")).scalar_one() == 1
        assert json.loads(db.execute(text(
            "SELECT capabilities_json FROM mobile_relay_desktops"
        )).scalar_one())["port"] == 5000

    old = service.register_desktop(label="legacy", device_id="legacy")
    with test_db() as db:
        db.execute(text(
            "UPDATE mobile_relay_desktops SET capabilities_json = :caps WHERE relay_id = :id"
        ), {"caps": json.dumps({"host": "192.0.2.6", "port": "bad", "codex": True}),
            "id": old["relay_id"]})
    for registered in (good, old):
        bound = service.bind_mobile_by_account(
            user_id=7, username="owner", pairing_code=registered["pairing_code"],
            presence_scope="admin:tenant-a",
        )
        assert bound is not None
        assert bound["relay_id"] == registered["relay_id"]
    devices = {d["relay_id"]: d for d in service.list_presence_desktops(
        user_id=7, presence_scope="admin:tenant-a",
    )}
    assert devices[good["relay_id"]]["local_base_url"] == "http://192.0.2.5:5000"
    assert devices[old["relay_id"]]["local_base_url"] == ""
    assert devices[old["relay_id"]]["capabilities"] == {"codex": True}
    assert devices[old["relay_id"]]["relay_base_url"]
    assert not service.list_presence_desktops(user_id=7, presence_scope="admin:tenant-b")
    assert not service.list_presence_desktops(user_id=8, presence_scope="admin:tenant-a")
    with test_db() as db:
        raw = db.execute(text(
            "SELECT capabilities_json FROM mobile_relay_desktops WHERE relay_id = :id"
        ), {"id": old["relay_id"]}).scalar_one()
        assert json.loads(raw)["port"] == "bad"

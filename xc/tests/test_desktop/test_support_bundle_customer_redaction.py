"""Current, rotated and customer logs are redacted in a support bundle."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.desktop_runtime import support_bundle
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_customer_logs_in_zip_do_not_contain_secrets(tmp_path, monkeypatch):
    dirs = {
        "root": tmp_path,
        "data": tmp_path / "data",
        "mods": tmp_path / "mods",
        "models": tmp_path / "models",
        "backups": tmp_path / "backups",
        "logs": tmp_path / "logs",
    }
    dirs["logs"].mkdir()
    dirs["backups"].mkdir()
    monkeypatch.setattr(support_bundle, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(support_bundle, "ensure_desktop_dirs", lambda *_args, **_kwargs: dirs)
    monkeypatch.setattr(support_bundle, "export_config", lambda *_args, **_kwargs: {})
    secret_log = "\n".join(
        [
            "api_key=sk-live-customer-secret",
            "Authorization: Bearer customer-bearer-token",
            "password=customer-password-secret",
            "postgresql://demo:customer-db-password@db.internal:5432/app",
            "aws_key=" + ("AK" + chr(73) + "A" + "IOSFODNN7EXAMPLE"),
            '{"client_secret":"customer-json-secret","access_token":"customer-access-token"}',
        ]
    ).encode()
    log_names = ("electron-backend.log", "electron-backend.old.log", "electron-backend.log.1")
    for name in log_names:
        (dirs["logs"] / name).write_bytes(secret_log)

    blob = support_bundle.build_support_bundle_zip(customer_logs=[("client.log", secret_log)])
    archive = zipfile.ZipFile(io.BytesIO(blob))
    packed = "\n".join(
        archive.read(name).decode("utf-8", errors="replace") for name in archive.namelist()
    )
    for secret in (
        "sk-live-customer-secret",
        "customer-bearer-token",
        "customer-password-secret",
        "customer-db-password",
        "AK" + chr(73) + "A" + "IOSFODNN7EXAMPLE",
        "customer-json-secret",
        "customer-access-token",
    ):
        assert secret not in packed
    readme = archive.read("README.txt").decode()
    assert "customer-logs/client.log" in archive.namelist()
    for name in log_names:
        assert f"logs/{name}" in archive.namelist()
    assert "已脱敏" in readme
    assert "postgresql://" not in packed


@pytest.mark.parametrize("source", ["updater", "customer"])
def test_support_bundle_jsonl_preserves_records(tmp_path, monkeypatch, trusted_actor, source):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    rows = [
        {"sequence": 1, "password": "example", "message": 'note "A"'},
        {"sequence": 2, "token": 'example"part\\part\n示例', "message": "normal\\path"},
        {"sequence": 3, "details": {"client_secret": "", "public": True}},
        {"sequence": 4, "database_url": 'postgresql://example.invalid/"archive"'},
        {"sequence": 5, "message": "complete"},
    ]
    original = "".join(json.dumps(row) + "\n" for row in rows).encode()
    if source == "updater":
        from app.fastapi_routes.desktop_runtime import router

        logs = support_bundle.ensure_desktop_dirs(tmp_path)["logs"]
        (logs / "updater-events.jsonl").write_bytes(original)
        app = FastAPI()
        app.include_router(router)
        actor = trusted_actor()
        with TestClient(app) as client:
            response = client.get("/api/desktop/support-bundle", headers=actor.headers)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        bundle = response.content
        entry = "logs/updater-events.jsonl"
    else:
        bundle = support_bundle.build_support_bundle_zip(customer_logs=[("reader.jsonl", original)])
        entry = "customer-logs/reader.jsonl"

    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        exported = archive.read(entry)
    assert [json.loads(line) for line in exported.splitlines()] == [
        {**rows[0], "password": "<redacted>"},
        {**rows[1], "token": "<redacted>"},
        {**rows[2], "details": {"client_secret": "<redacted>", "public": True}},
        {**rows[3], "database_url": "<redacted>"},
        rows[4],
    ]

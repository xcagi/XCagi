"""Read the customer logs back out of a desktop support archive."""

import io
import json
import random
import string
import zipfile

import pytest

from app.desktop_runtime import support_bundle


def test_six_customer_logs_fit_and_keep_complete_records(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    rng = random.Random(1484367460)
    logs = []
    for index in range(6):
        lines = [
            json.dumps(
                {"label": "验证", "reading": "".join(rng.choices(string.ascii_letters, k=120))},
                ensure_ascii=False,
            )
            for _ in range(500)
        ]
        logs.append((f"device-{index}.jsonl", ("\n".join(lines) + "\n").encode()))

    blob = support_bundle.build_support_bundle_zip(data_dir=tmp_path, customer_logs=logs)
    assert len(blob) <= support_bundle.SUPPORT_BUNDLE_MAX_BYTES
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        truncated = {
            entry["name"]: entry["includedBytes"] for entry in manifest["truncatedCustomerLogs"]
        }
        assert len(truncated) == len(logs)
        for name, original in logs:
            path = f"customer-logs/{name}"
            kept = archive.read(path)
            assert 0 < len(kept) == truncated[path] < len(original)
            assert original.startswith(kept)
            assert kept.endswith(b"\n")
            assert all(json.loads(line)["label"] == "验证" for line in kept.splitlines())


def test_small_customer_log_remains_intact(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    body = "记录完成\n".encode()
    blob = support_bundle.build_support_bundle_zip(
        data_dir=tmp_path, customer_logs=[("client.log", body)]
    )
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert archive.read("customer-logs/client.log") == body
        assert "truncatedCustomerLogs" not in json.loads(archive.read("manifest.json"))


def test_large_json_lines_still_start_at_the_original_first_record(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    first = b'{"event":"first"}\n'
    line = '{"event":"样例"}\n'.encode()
    original = first + line * 20_000
    blob = support_bundle.build_support_bundle_zip(
        data_dir=tmp_path, customer_logs=[("events.jsonl", original)]
    )
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        kept = archive.read("customer-logs/events.jsonl")
        assert kept.startswith(first) and kept.endswith(line)
        assert original.startswith(kept)
        assert json.loads(archive.read("manifest.json"))["truncatedCustomerLogs"] == [
            {"name": "customer-logs/events.jsonl", "includedBytes": len(kept)}
        ]


def test_manifest_alone_cannot_return_an_oversized_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setattr(support_bundle, "SUPPORT_BUNDLE_MAX_BYTES", 100)
    with pytest.raises(RuntimeError, match="诊断包"):
        support_bundle.build_support_bundle_zip(data_dir=tmp_path)

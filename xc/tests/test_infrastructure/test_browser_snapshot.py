"""Privacy parsing tests use real YAML nodes, independently of the browser driver."""

import pytest
import yaml

from app.infrastructure.browser.snapshot import redact_snapshot


def test_editable_values_are_removed_but_role_and_locator_labels_survive():
    snapshot = """- 'textbox "API: token"': "credential: [one]\\nsecond line"
- textbox "Notes": |
    line one secret
    line two secret
- combobox "Account":
  - option "secret account" [selected]
- paragraph: "credential: [one] second line"
- text: 00123
- button "Continue"
"""
    result = redact_snapshot(snapshot, ["credential: [one]\nsecond line", "00123"])
    assert (
        "credential" not in result
        and "line one secret" not in result
        and "secret account" not in result
    )
    assert "00123" not in result
    tree = yaml.safe_load(result)
    assert tree[0] == {'textbox "API: token"': "[redacted]"}
    assert tree[1] == {'textbox "Notes"': "[redacted]"}
    assert tree[2] == {'combobox "Account"': "[redacted]"}
    assert tree[-1] == 'button "Continue"'


def test_contenteditable_fragments_and_echoed_values_are_redacted_without_replacing_tokens_twice():
    snapshot = """- generic "Rich notes":
  - paragraph: "private fragment"
  - text: "another fragment"
- button "Save"
"""
    result = redact_snapshot(
        snapshot,
        ["private fragmentanother fragment", "private fragment", "another fragment", "redacted"],
    )
    assert "private fragment" not in result and "another fragment" not in result
    assert result.count("[redacted]") == 2 and 'button "Save"' in result


def test_editable_role_branches_are_masked_even_without_a_stable_collected_value():
    result = redact_snapshot('- textbox "Token": changed-after-inspection\n- paragraph: public', [])
    assert "changed-after-inspection" not in result
    assert "public" in result and 'textbox "Token"' in result


@pytest.mark.parametrize(
    "snapshot,values",
    [
        ("- [malformed", []),
        ("- &cycle [*cycle]", []),
        ("- text: " + "x" * 120_000, []),
        ("- paragraph: public", ["x"] * 2_001),
        ("- paragraph: public", ["x" * 131_073]),
        ("- paragraph: public", [None]),
    ],
)
def test_uninspectable_or_oversized_snapshot_fails_closed(snapshot, values):
    with pytest.raises(ValueError, match="browser_snapshot_privacy"):
        redact_snapshot(snapshot, values)


def test_yaml_tags_are_never_constructed_as_page_supplied_objects():
    result = redact_snapshot('!!python/object/apply:os.system ["synthetic text"]', [])
    assert yaml.safe_load(result) == ["synthetic text"]
    assert "!!python" not in result


def test_receipt_url_omits_redirect_tokens_but_retains_document_path():
    from app.infrastructure.browser.runtime import _receipt_url

    assert _receipt_url(
        "https://allowed.example/finish?code=synthetic-token#access_token=secret"
    ) == ("https://allowed.example/finish")


def test_observation_query_filters_redacted_lines_before_output_limit():
    from app.infrastructure.browser.snapshot import observation_snapshot

    snapshot = redact_snapshot(
        "\n".join(
            ["- text: " + "x" * 65] * 450
            + [
                '- text: "ORDER-42 Café"',
                '- text: "ORDER-42 alone"',
                '- text: "Café alone"',
                '- textbox: "synthetic-secret"',
                '- text: "synthetic-secret"',
            ]
        ),
        ["synthetic-secret"],
    )
    plain = observation_snapshot(snapshot, None, max_chars=30_000)
    assert plain["truncated"] and "ORDER-42" not in plain["snapshot"]
    assert observation_snapshot(snapshot, "  ", max_chars=30_000) == plain
    matched = observation_snapshot(snapshot, "order-42 CAFE\u0301", max_chars=30_000)
    assert matched["snapshot_match_count"] == 1
    assert "ORDER-42 Café" in matched["snapshot"]
    assert matched["snapshot_scope"] == "redacted_body_aria_snapshot"
    assert not matched["truncated"]
    secret = observation_snapshot(snapshot, "synthetic-secret", max_chars=30_000)
    assert secret["snapshot"] == "" and secret["snapshot_match_count"] == 0


def test_observation_query_counts_all_matches_with_bounded_whole_line_output():
    from app.infrastructure.browser.snapshot import observation_snapshot

    snapshot = "\n".join(["order x"] * 120)
    result = observation_snapshot(snapshot, "order", max_chars=30_000)
    assert result["snapshot_match_count"] == 120 and result["truncated"]
    assert len(result["snapshot"].splitlines()) == 100
    bounded = observation_snapshot(snapshot, "order", max_chars=10)
    assert bounded["snapshot"] == "order x" and bounded["truncated"]
    assert bounded["snapshot_match_count"] == 120


@pytest.mark.parametrize(
    "raw,values",
    [
        ('- textbox "Account": changed\n- text: 00123\n- text: "😀 Café 00123"', ["00123"]),
        ('- row "alpha beta"\n- text: "alpha"', ["alpha", "alpha beta"]),
        ('- text: "a\\t b"\n- text: "a\t b"', ["a\t b"]),
        ('- &value text\n- *value', ["text"]),
        ('!!python/object/apply:os.system ["synthetic text"]', []),
        ('- paragraph: "a\\u200bb"\n- paragraph: ab', ["a\u200bb"]),
        ('', []),
    ],
)
def test_snapshot_fast_loader_preserves_output_and_python_fallback(monkeypatch, raw, values):
    actual = redact_snapshot(raw, values)
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    assert redact_snapshot(raw, values) == actual


@pytest.mark.parametrize(
    "raw",
    [
        '- [malformed',
        '- &cycle [*cycle]',
        '- {a: one, a: two}',
        '- {[a, b]: value}',
        '- text: a\tb',
        '- text: "a\\q"',
        '- ' + '[' * 60 + '0' + ']' * 60,
        '\n'.join(['- text'] * 5001),
        '- text: ' + 'x' * 120_000,
        '- a\n---\n- b',
    ],
)
def test_snapshot_fast_loader_retains_privacy_rejections(monkeypatch, raw):
    with pytest.raises(ValueError, match="browser_snapshot_privacy"):
        redact_snapshot(raw, [])
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    with pytest.raises(ValueError, match="browser_snapshot_privacy"):
        redact_snapshot(raw, [])


def test_snapshot_uses_native_safe_loader_when_available(monkeypatch):
    native_loader = getattr(yaml, "CSafeLoader", None)
    if native_loader is None:
        pytest.skip("optional LibYAML unavailable")
    original_compose = yaml.compose
    used = []

    def capture(stream, Loader):
        used.append(Loader)
        return original_compose(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "compose", capture)
    redact_snapshot('- text: "public"', [])
    redact_snapshot('- text: "with\ttab"', [])
    assert used == [native_loader, yaml.SafeLoader]


@pytest.mark.parametrize(
    "rows",
    [
        ['row "订单 000123 供应商 ACCT-042-X 商品编号 SKU-1"', "text true", "button OK"],
        ["yes", "no", "true", "null", "on", "off", 'textbox "[redacted]"', 'button "确认"'],
        ['text "😀 Café"', 'row "quoted: detail"', "row " + "x" * 78],
    ],
)
def test_native_flat_role_emitter_matches_historical_bytes(monkeypatch, rows):
    snapshot = yaml.safe_dump(rows, allow_unicode=True)
    output = redact_snapshot(snapshot, ["ACCT-042-X", "OK"])
    monkeypatch.delattr(yaml, "CSafeDumper", raising=False)
    assert redact_snapshot(snapshot, ["ACCT-042-X", "OK"]) == output


@pytest.mark.asyncio
async def test_large_redaction_cancellation_keeps_cpu_slots_until_work_finishes(monkeypatch):
    import asyncio
    import threading
    from unittest.mock import AsyncMock, MagicMock

    from app.infrastructure.browser import snapshot as mod

    body = "- row public\n" * 1000
    page = MagicMock()
    page.frames = []
    page.locator.return_value.aria_snapshot = AsyncMock(return_value=body)
    release = threading.Event()
    running = 0
    peak = 0
    both_started = threading.Event()
    lock = threading.Lock()

    def slow(value, _):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
            if running == 2:
                both_started.set()
        try:
            assert release.wait(5)
            return "sanitized"
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(mod, "redact_snapshot", slow)
    first = [asyncio.create_task(mod.redacted_page_snapshot(page, timeout=5000)) for _ in range(2)]
    try:
        assert await asyncio.to_thread(both_started.wait, 2)
        for task in first:
            task.cancel()
        assert all(
            isinstance(v, asyncio.CancelledError)
            for v in await asyncio.gather(*first, return_exceptions=True)
        )
        with pytest.raises(TimeoutError):
            await mod.redacted_page_snapshot(page, timeout=30)
        assert peak == 2
    finally:
        release.set()
    assert await mod.redacted_page_snapshot(page, timeout=1000) == "sanitized"


@pytest.mark.parametrize("seed", range(20))
def test_factored_literal_matching_preserves_longest_leftmost_substitution(seed):
    import random
    import re

    from app.infrastructure.browser.snapshot import _literal_alternation

    rng = random.Random(seed)
    alphabet = "abc.[]()\\中文😀\t "
    values = {
        "".join(rng.choices(alphabet, k=rng.randrange(1, 25))) for _ in range(200)
    }
    values.update("a" * i for i in range(1, 40))
    values.update({"foo", "foobar", "bar", "redacted", "a\\b"})
    original = re.compile("|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)))
    candidate = re.compile(_literal_alternation(sorted(values)))
    raw = "".join(rng.choices(sorted(values), k=120)) + "".join(rng.choices(alphabet, k=1000))
    assert candidate.sub("[redacted]", raw) == original.sub("[redacted]", raw)


@pytest.mark.parametrize(
    "values",
    [
        ["a" * i for i in range(1, 201)],
        ["x" * 10_000 + str(i) for i in range(12)],
        ["x" * 16_000 + str(i) for i in range(8)],
    ],
)
def test_factored_literal_matching_handles_long_values_and_prefix_chains(values):
    import re

    from app.infrastructure.browser.snapshot import _literal_alternation

    original = re.compile("|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)))
    candidate = re.compile(_literal_alternation(sorted(values)))
    raw = "|".join(values[-3:])
    assert candidate.sub("[redacted]", raw) == original.sub("[redacted]", raw)


def test_large_snapshot_masks_values_without_masking_similar_public_identifiers():
    values = [f"ACCT-{i % 2}-{i // 2:06d}-X" for i in range(2000)]
    snapshot = "\n".join(
        f'- row "{values[i]} ACCT-{i % 2}-{i // 2:06d}-Y"' for i in range(1600)
    )
    result = redact_snapshot(snapshot, values)
    assert result.count("[redacted]") == 1600
    assert all(value not in result for value in values)
    assert all(f"ACCT-{i % 2}-{i // 2:06d}-Y" in result for i in range(1600))

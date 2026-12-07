"""Reading Codex, Cursor, Trae and MiMo usage data."""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock, patch

import app.fastapi_routes.xcmax_admin as admin_routes


class TestCollectCodexUsageFileError:
    """Cover the file read error branch."""

    def test_file_read_error_skips_file(self, tmp_path, monkeypatch):
        """Lines 2048-2049: file read raises → continue to next file."""
        archived = tmp_path / "archived_sessions"
        archived.mkdir()
        f1 = archived / "bad.jsonl"
        f1.write_text('{"type": "session_meta", "payload": {"model": "gpt-5"}}\n')
        f2 = archived / "good.jsonl"
        f2.write_text(
            '{"type": "session_meta", "payload": {"model": "gpt-5"}}\n'
            '{"type": "event_msg", "payload": {"type": "token_count", "info": '
            '{"total_token_usage": {"input_tokens": 100, "output_tokens": 50, '
            '"total_tokens": 150}}}}\n'
        )
        monkeypatch.setenv("HOME", str(tmp_path))
        # Patch os.path.expanduser to point to our tmp
        with patch("os.path.expanduser", return_value=str(archived)):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is True
        assert result["sessions_with_tokens"] >= 1

    def test_directory_not_exists(self, monkeypatch):
        """Lines 1991-1992: directory doesn't exist → available=False."""
        with patch("os.path.expanduser", return_value="/nonexistent/path/archived_sessions"):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is False
        assert "目录不存在" in result["reason"]

    def test_file_with_invalid_json_lines(self, tmp_path):
        """Lines 2007-2008: invalid JSON line → continue."""
        archived = tmp_path / "archived_sessions"
        archived.mkdir()
        f = archived / "mixed.jsonl"
        f.write_text(
            "not json at all\n"
            '{"type": "session_meta", "payload": {"model": "gpt-5"}}\n'
            "another bad line\n"
        )
        with patch("os.path.expanduser", return_value=str(archived)):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is True
        assert result["sessions_with_tokens"] == 0

    def test_file_open_error_continues(self, tmp_path):
        """Lines 2048-2049: open() raises → continue to next file."""
        archived = tmp_path / "archived_sessions"
        archived.mkdir()
        f1 = archived / "unreadable.jsonl"
        f1.write_text('{"type": "session_meta"}\n')
        f2 = archived / "good.jsonl"
        f2.write_text(
            '{"type": "session_meta", "payload": {"model": "gpt-5"}}\n'
            '{"type": "event_msg", "payload": {"type": "token_count", "info": '
            '{"total_token_usage": {"input_tokens": 100, "total_tokens": 100}}}}\n'
        )
        original_open = open

        def mock_open(path, *args, **kwargs):
            if "unreadable" in str(path):
                raise PermissionError("cannot read")
            return original_open(path, *args, **kwargs)

        with (
            patch("os.path.expanduser", return_value=str(archived)),
            patch("builtins.open", side_effect=mock_open),
        ):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is True
        assert result["sessions_with_tokens"] == 1


class TestCollectTraeUsage:
    """Cover the full _collect_trae_usage flow."""

    def test_db_not_exists(self):
        """Lines 2073-2074: state.vscdb doesn't exist → available=False."""
        with patch("os.path.exists", return_value=False):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is False
        assert "state.vscdb 不存在" in result["reason"]

    def test_success_with_turns_and_models(self, tmp_path):
        """Lines 2079-2134: successful read with turns and models."""
        db_path = tmp_path / "state.vscdb"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("ai.chat.feedback.abc.accumulatedTurns", "42"),
        )
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("ai.chat.feedback.xyz.accumulatedTurns", "10"),
        )
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.sessionRelation:globalModelMap.key", json.dumps({"chat": "gpt-5"})),
        )
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.model_list_map.key", json.dumps({"chat": ["m1", "m2"], "agent": ["m3"]})),
        )
        conn.commit()
        conn.close()

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is True
        assert result["total_chat_turns"] == 52
        assert result["available_models_count"] == 3
        assert result["estimated"] is True
        assert result["prompt_tokens"] == 52 * 10_000_000

    def test_db_read_error(self, tmp_path):
        """Lines 2110-2111: sqlite3 error → available=False.

        ``sqlite3.DatabaseError`` is not in RECOVERABLE_ERRORS, so we mock
        ``sqlite3.connect`` to raise ``OSError`` (which is recoverable) to
        exercise the except branch.
        """
        db_path = tmp_path / "state.vscdb"
        db_path.write_text("placeholder")

        class _FakeSqlite3:
            def connect(self, _path):
                raise OSError("cannot open database file")

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
            patch.dict("sys.modules", {"sqlite3": _FakeSqlite3()}),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is False
        assert "读取 state.vscdb 失败" in result["reason"]

    def test_no_turns_no_models(self, tmp_path):
        """Lines 2079-2108: empty database → all zeros."""
        db_path = tmp_path / "state.vscdb"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
        conn.commit()
        conn.close()

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is True
        assert result["total_chat_turns"] == 0
        assert result["total_tokens"] == 0

    def test_invalid_model_json_skipped(self, tmp_path):
        """Lines 2107-2108: invalid JSON in model_list_map → pass."""
        db_path = tmp_path / "state.vscdb"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.model_list_map.key", "not valid json"),
        )
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.sessionRelation:globalModelMap.key", "also not json"),
        )
        conn.commit()
        conn.close()

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is True
        assert result["current_models"] is None
        assert result["available_models_count"] == 0

    def test_model_list_not_dict_skipped(self, tmp_path):
        """Lines 2103-2104: model_list JSON is not dict → skip."""
        db_path = tmp_path / "state.vscdb"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.model_list_map.key", json.dumps(["not", "a", "dict"])),
        )
        conn.commit()
        conn.close()

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is True
        assert result["available_models_count"] == 0

    def test_models_value_not_list_skipped(self, tmp_path):
        """Lines 2105-2106: models value is not list → skip."""
        db_path = tmp_path / "state.vscdb"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
        cur.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("some.model_list_map.key", json.dumps({"chat": "not-a-list"})),
        )
        conn.commit()
        conn.close()

        with (
            patch("os.path.exists", return_value=True),
            patch("os.path.expanduser", return_value=str(db_path)),
        ):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is True
        assert result["available_models_count"] == 0

    def test_no_state_db(self, tmp_path):
        missing_path = str(tmp_path / "nonexistent" / "state.vscdb")
        with patch("os.path.expanduser", return_value=missing_path):
            result = admin_routes._collect_trae_usage()
        assert result["available"] is False
        assert "state.vscdb 不存在" in result["reason"]


class TestCollectMimoUsage:
    """Cover the _collect_mimo_usage function."""

    def test_returns_expected_structure(self):
        """Lines 2171-2187: verify structure and calculations."""
        result = admin_routes._collect_mimo_usage()
        assert result["available"] is True
        assert result["source"] == "mimo (小米 MiMo, 手动输入)"
        assert result["credits_used"] == 22_070_888_859
        assert result["credits_quota"] == 38_000_000_000
        assert result["total_tokens"] == 80_621_905
        assert result["prompt_tokens"] == 0
        assert result["completion_tokens"] == 0
        assert result["estimated"] is True
        # usage_pct = 22_070_888_859 / 38_000_000_000 * 100 ≈ 58.1
        assert result["usage_percent"] == 58.1
        assert "58.1%" in result["note"]


class TestCollectCursorUsageAdditional:
    """Cover _collect_cursor_usage branches."""

    def test_cli_not_exists(self):
        """Lines 1935-1936: CLI doesn't exist → available=False."""
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.exists", return_value=False),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "cursor-usage CLI 不存在" in result["reason"]

    def test_execution_error(self):
        """Lines 1944-1945: subprocess fails → available=False."""
        with (
            patch("shutil.which", return_value="/fake/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", side_effect=OSError("exec fail")),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "执行失败" in result["reason"]

    def test_nonzero_exit_code(self):
        """Lines 1946-1947: non-zero exit code → available=False."""
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        with (
            patch("shutil.which", return_value="/fake/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "exit=1" in result["reason"]

    def test_json_parse_error(self):
        """Lines 1950-1951: JSON parse fails → available=False."""
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "not json"
        with (
            patch("shutil.which", return_value="/fake/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "JSON 解析失败" in result["reason"]

    def test_success_with_aggregations(self):
        """Cover success path with aggregations."""
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = json.dumps(
            {
                "aggregations": [
                    {
                        "modelIntent": "gpt-4",
                        "inputTokens": 100,
                        "outputTokens": 50,
                        "cacheReadTokens": 10,
                        "cacheWriteTokens": 5,
                        "totalCents": 25,
                    },
                    {
                        "modelIntent": "claude-3",
                        "inputTokens": 200,
                        "outputTokens": 100,
                        "cacheReadTokens": 20,
                        "cacheWriteTokens": 10,
                        "totalCents": 50,
                    },
                ]
            }
        )
        with (
            patch("shutil.which", return_value="/fake/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is True
        assert result["aggregations"] == 2
        assert result["prompt_tokens"] == 300
        assert result["completion_tokens"] == 150
        assert result["cache_read_tokens"] == 30
        assert result["cache_write_tokens"] == 15
        assert result["total_tokens"] == 495
        assert result["cost_cents"] == 75
        assert "gpt-4" in result["by_model"]
        assert "claude-3" in result["by_model"]

    def test_non_dict_raw(self):
        """Lines 1952-1953: raw is not dict → aggs=[]."""
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = json.dumps(["not", "a", "dict"])
        with (
            patch("shutil.which", return_value="/fake/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is True
        assert result["aggregations"] == 0


class TestCollectCursorUsage:
    def test_cli_not_found(self):
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.exists", return_value=False),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "cursor-usage CLI" in result["reason"]

    def test_subprocess_error(self):
        with (
            patch("shutil.which", return_value="/usr/bin/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch(
                "subprocess.run",
                side_effect=PermissionError("cursor-usage is not executable"),
            ),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False

    def test_nonzero_exit(self):
        proc = MagicMock()
        proc.returncode = 1
        proc.stdout = ""
        with (
            patch("shutil.which", return_value="/usr/bin/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False
        assert "exit=1" in result["reason"]

    def test_bad_json(self):
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = "not-json"
        with (
            patch("shutil.which", return_value="/usr/bin/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is False

    def test_success_aggregates(self):
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = json.dumps(
            {
                "aggregations": [
                    {
                        "modelIntent": "claude",
                        "inputTokens": 100,
                        "outputTokens": 50,
                        "cacheReadTokens": 10,
                        "cacheWriteTokens": 5,
                        "totalCents": 20,
                    },
                ]
            }
        )
        with (
            patch("shutil.which", return_value="/usr/bin/cursor-usage"),
            patch("os.path.exists", return_value=True),
            patch("subprocess.run", return_value=proc),
        ):
            result = admin_routes._collect_cursor_usage()
        assert result["available"] is True
        assert result["prompt_tokens"] == 100
        assert result["completion_tokens"] == 50


class TestCollectCodexUsage:
    def test_no_archived_dir(self, tmp_path):
        with patch("os.path.expanduser", return_value=str(tmp_path / "nonexistent")):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is False

    def test_parses_token_events(self, tmp_path):
        archived = tmp_path / "archived_sessions"
        archived.mkdir()
        events = [
            json.dumps({"type": "session_meta", "payload": {"model": "gpt-5"}}),
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 500,
                                "cached_input_tokens": 100,
                                "output_tokens": 200,
                                "reasoning_output_tokens": 50,
                                "total_tokens": 850,
                            }
                        },
                    },
                }
            ),
        ]
        (archived / "session1.jsonl").write_text("\n".join(events))
        with patch("os.path.expanduser", return_value=str(archived)):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is True
        assert result["sessions_with_tokens"] == 1
        assert result["prompt_tokens"] == 500

    def test_malformed_jsonl_skipped(self, tmp_path):
        archived = tmp_path / "archived_sessions"
        archived.mkdir()
        (archived / "bad.jsonl").write_text("not-json\nalso-not-json\n")
        with patch("os.path.expanduser", return_value=str(archived)):
            result = admin_routes._collect_codex_usage()
        assert result["available"] is True
        assert result["sessions_with_tokens"] == 0

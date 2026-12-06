from __future__ import annotations

import sqlite3
import sys
from contextlib import closing

import pytest

from evals.run_market_wallet_cross_process_eval import run_cross_process_eval

# 该 eval 通过 subprocess.Popen 启动 uvicorn 子进程做跨进程钱包扣费/退款验证。
# 在 --cov 下 coverage.py 会通过 sitecustomize 向子进程注入 trace 钩子，
# 子进程继承 COVERAGE_PROCESS_START 后与父进程的 coverage 实例竞争同一 .coverage 文件，
# 导致子进程启动时死锁（卡在 45% 进度）。
# 该 eval 本身是集成性质（非单元测试），覆盖率收益极低，--cov 下跳过即可。
pytestmark = pytest.mark.skipif(
    sys.gettrace() is not None,
    reason="跨进程 eval 在 coverage 追踪下子进程死锁，--cov 时跳过（不带 --cov 时正常通过）",
)


def test_market_wallet_cross_process_debit_and_refund() -> None:
    result = run_cross_process_eval()

    assert result["passed"] is True, result


def test_balanced_duplicate_entries_fail_the_wallet_receipt(monkeypatch) -> None:
    from evals import run_market_wallet_cross_process_eval as wallet_eval

    original_read = wallet_eval._read_wallet_receipt

    def duplicate_entries(db_path, user_id):
        with closing(sqlite3.connect(db_path)) as db, db:
            inserted = db.execute(
                "INSERT INTO transactions (user_id, amount, txn_type, status, description, created_at) "
                "SELECT user_id, amount, txn_type, status, description, created_at FROM transactions "
                "WHERE user_id = ? AND txn_type IN ('ai_preauth', 'ai_refund') ORDER BY id",
                (user_id,),
            )
            assert inserted.rowcount == 2
        return original_read(db_path, user_id)

    monkeypatch.setattr(wallet_eval, "_read_wallet_receipt", duplicate_entries)
    result = run_cross_process_eval()
    assert result["checks"]["wallet_sql_balance"] is True
    assert result["checks"]["wallet_sql_transactions"] is False
    assert result["passed"] is False and len(result["wallet_sql_readback"]["transactions"]) == 5

"""Reconcile engineering smoke receipts across batches against one source revision."""

import json
import re
import sys
from pathlib import Path


def verify_receipts(directory: Path, sha: str, *, rounds: int = 1000) -> int:
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not 1 <= rounds <= 1000:
        raise ValueError("invalid campaign identity or size")
    round_ids: set[int] = set()
    identities: set[str] = set()
    for path in sorted(directory.rglob("*.jsonl")):
        with path.open(encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                number = row["round"]
                if (
                    row["source_sha"] != sha
                    or type(number) is not int
                    or number in round_ids
                    or not 0 <= number < rounds
                ):
                    raise ValueError(f"unexpected source or round in {path}: {number}")
                if (
                    type(row["execution_count"]) is not int
                    or row["execution_count"] != 1
                    or row["tool"] != "business_db.read"
                    or row["replay_equal"] is not True
                    or row["customer_id"] != 42
                    or row["customer_name"] != "交接客户甲"
                ):
                    raise ValueError(f"incomplete registered customer read for round {number}")
                for field in ("task_id", "parent_id", "child_id", "call_id"):
                    identity = row[field]
                    if not isinstance(identity, str) or not identity or identity in identities:
                        raise ValueError(f"absent or repeated {field} for round {number}")
                    identities.add(identity)
                if not isinstance(row["step_id"], str) or not row["step_id"]:
                    raise ValueError(f"absent tool step for round {number}")
                round_ids.add(number)
    if len(round_ids) != rounds:
        raise ValueError(f"expected {rounds} distinct rounds, found {len(round_ids)}")
    return len(round_ids)


if __name__ == "__main__":
    count = verify_receipts(Path(sys.argv[1]), sys.argv[2])
    print(f"{count} registered customer-read handoffs reconciled at {sys.argv[2]}")

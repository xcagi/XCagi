"""Reconcile engineering smoke receipts across batches against one source revision."""

import json
import re
import sys
from pathlib import Path

ROUNDS_PER_SHARD = 125


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"repeated receipt field: {key}")
        result[key] = value
    return result


def verify_receipts(
    directory: Path,
    sha: str,
    run_id: int,
    attempt: int,
    *,
    rounds: int = 1000,
    output: Path | None = None,
) -> int:
    if (
        not re.fullmatch(r"[0-9a-f]{40}", sha)
        or min(run_id, attempt) < 1
        or not 1 <= rounds <= 1000
    ):
        raise ValueError("invalid campaign identity or size")
    shard_count = (rounds + ROUNDS_PER_SHARD - 1) // ROUNDS_PER_SHARD
    latest: dict[int, tuple[int, Path]] = {}
    # GitHub retains successful shards when only a failed/dependent job is rerun.
    # Select the newest archive for each shard before reading any rows; never fill
    # a partially delivered newer shard with records from its previous attempt.
    for artifact in directory.iterdir():
        name = re.fullmatch(rf"handoff-{sha}-{run_id}-([1-9][0-9]*)-(0|[1-9][0-9]*)", artifact.name)
        if not artifact.is_dir() or not name:
            raise ValueError(f"unexpected campaign artifact: {artifact.name}")
        generation, shard = map(int, name.groups())
        if generation > attempt or not 0 <= shard < shard_count:
            raise ValueError(f"unexpected attempt or shard: {artifact.name}")
        if shard not in latest or latest[shard][0] < generation:
            latest[shard] = (generation, artifact)
    if len(latest) != shard_count:
        raise ValueError(f"expected {shard_count} shards, found {len(latest)}")
    rows = {}
    identities: set[str] = set()
    for shard, (generation, artifact) in latest.items():
        for path in sorted(artifact.glob("*.jsonl")):
            with path.open(encoding="utf-8") as source:
                for line in source:
                    row = json.loads(line, object_pairs_hook=_unique_json_object)
                    number = row["round"]
                    provenance = (row.get("run_id"), row.get("run_attempt"), row.get("shard"))
                    if (
                        row["source_sha"] != sha
                        or any(type(value) is not int for value in provenance)
                        or provenance != (run_id, generation, shard)
                        or type(number) is not int
                        or number in rows
                        or not 0 <= number < rounds
                        or number // ROUNDS_PER_SHARD != shard
                    ):
                        raise ValueError(f"unexpected provenance or round in {path}: {number}")
                    if (
                        type(row["execution_count"]) is not int
                        or row["execution_count"] != 1
                        or row["tool"] != "business_db.read"
                        or row["replay_equal"] is not True
                        or type(row["customer_id"]) is not int
                        or row["customer_id"] != 42
                        or row["customer_name"] != "交接客户甲"
                    ):
                        raise ValueError(f"incomplete registered customer read for round {number}")
                    for field in ("task_id", "parent_id", "child_id", "call_id"):
                        identity = row[field]
                        if not isinstance(identity, str) or not identity.strip() or identity in identities:
                            raise ValueError(f"absent or repeated {field} for round {number}")
                        identities.add(identity)
                    if not isinstance(row["step_id"], str) or not row["step_id"].strip():
                        raise ValueError(f"absent tool step for round {number}")
                    rows[number] = row
    if len(rows) != rounds:
        raise ValueError(f"expected {rounds} distinct rounds, found {len(rows)}")
    if output is not None:
        with output.open("x", encoding="utf-8") as verified:
            for number in range(rounds):
                verified.write(json.dumps(rows[number], ensure_ascii=False) + "\n")
    return len(rows)


if __name__ == "__main__":
    count = verify_receipts(
        Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), output=Path(sys.argv[5])
    )
    print(f"{count} registered customer-read handoffs reconciled at {sys.argv[2]}")

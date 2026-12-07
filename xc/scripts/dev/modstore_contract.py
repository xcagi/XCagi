"""Resolve the operator-selected store package used by cross-service verification."""

import argparse
import os
import subprocess
from pathlib import Path


def contract_root() -> Path:
    configured = os.environ.get("XCAGI_MODSTORE_CONTRACT_ROOT") or os.environ.get(
        "MODSTORE_DEPLOY_ROOT"
    )
    if not configured:
        raise ValueError(
            "Set XCAGI_MODSTORE_CONTRACT_ROOT or MODSTORE_DEPLOY_ROOT to the store package"
        )
    root = Path(configured).expanduser().resolve()
    if not (root / "modstore_server").is_dir():
        raise ValueError(f"Missing modstore_server in configured package: {root}")
    return root


# Historical identity only: the original engineering gate checked out these
# two trees at fe71b166845b80b6b13dd9f0fb9436925790167c. No old repository
# access is needed to compare a migrated tree in the current checkout.
STORE_RELATIVE_ROOT = Path("成都修茈科技有限公司/MODstore_deploy")
PINNED_STORE_TREES = {
    "modstore_server": "762c113c73c13ba5051d5be25ece45ed6ad577da",
    "modman": "661aba25303d1a1b964ddb7931fd2cf0ce8632de",
}


def verify_pinned_repo_contract(repo_root: Path) -> None:
    """Fail before importing store code if approved original trees are absent or changed."""
    repo_root = repo_root.resolve()
    for name, expected in PINNED_STORE_TREES.items():
        relative = (STORE_RELATIVE_ROOT / name).as_posix()
        actual = subprocess.run(
            ["git", "rev-parse", "--verify", f"HEAD:{relative}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        directory = repo_root / relative
        if (
            actual.returncode
            or actual.stdout.strip() != expected
            or not directory.is_dir()
            or directory.is_symlink()
        ):
            raise ValueError(
                f"Missing or mismatched approved MODstore contract: {relative}; "
                f"expected Git tree {expected}. Supply a reviewed local migration "
                "before enabling this gate; do not fetch the old repository."
            )
        dirty = subprocess.run(
            ["git", "diff", "--quiet", "HEAD", "--", relative],
            cwd=repo_root,
            check=False,
        )
        extra = subprocess.run(
            ["git", "ls-files", "--others", "--", relative],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        if dirty.returncode or extra.stdout:
            raise ValueError(f"MODstore contract working tree is not pristine: {relative}")
        print(f"Verified MODstore contract Git tree {expected}: {relative}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-repo", type=Path, required=True)
    verify_pinned_repo_contract(parser.parse_args().verify_repo)

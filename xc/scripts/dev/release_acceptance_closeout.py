#!/usr/bin/env python3
"""验收闭环回写：市场端安装回执判定 → GitHub 工单验收/重开。

主线最后一环：CI 通过 ≠ 客户能用。发布上线后，macOS 与 Windows
客户机的安装/运行回执在市场端聚合判定（release_acceptance），
本脚本把判定结果回写到发布 manifest 携带的原工单（linked_issues）：

- rejected（任一设备失败/回滚）→ 重开原 issue + 失败证据评论 + acceptance-failed 标签
- accepted（双平台回执健康）→ 先持久化回执，再评论 + 标签 + 真正关闭 Issue
- pending（回执未齐）→ 不动作

幂等：以 issue 标签与实际开关状态为收据；持久化失败时禁止改变 GitHub 状态。
失败重开的是原工单，不另起新单。

用法：
    python scripts/dev/release_acceptance_closeout.py \
        --repo "$GITHUB_REPOSITORY" --token "$GITHUB_TOKEN" \
        --market-base https://xiu-ci.com --market-token "$ADMIN_TOKEN" \
        --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release"))
from verify_formal_release_identity import published_pointer_errors

logger = logging.getLogger(__name__)

LABEL_FAILED = "acceptance-failed"
LABEL_ACCEPTED = "customer-accepted"

LABEL_BUSINESS_REQUIRED = "business-acceptance-required"


def _valid_digest(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value.lower()
    )


def _same_run(row, record):
    return isinstance(row, dict) and all(type(row.get(k)) is type(record[k]) and row[k] == record[k] for k in (
        "issue_number", "tenant_id", "customer_id", "task_id", "run_id", "version", "build_sha"
    ))


def _host_execution_matches(record, approval, execution):
    """Match the market's redacted AgentRun projection, never export grant tokens or tool bodies."""
    run = record.get("host_run")
    if not _same_run(run, record):
        return False
    metadata, calls = run.get("metadata"), run.get("tool_calls")
    if run.get("status") != "completed" or not isinstance(metadata, dict) or not isinstance(calls, list):
        return False
    grant = metadata.get("approval_receipt")
    if (not isinstance(grant, dict) or grant.get("approved_by") != approval["actor_id"]
            or grant.get("grant_id") != approval["grant_id"]
            or not _valid_digest(grant.get("params_sha256"))
            or grant["params_sha256"] != execution.get("params_sha256")):
        return False
    selected = [c for c in calls if isinstance(c, dict) and c.get("call_id") == execution["tool_call_id"]]
    if len(selected) != 1:
        return False
    call = selected[0]
    meta = call.get("metadata")
    verification = meta.get("verification") if isinstance(meta, dict) else None
    return (call.get("status") == "completed" and isinstance(verification, dict)
            and verification.get("accepted") is True
            and all(isinstance(grant.get(k), str) and grant[k].strip() and call.get(k) == grant[k]
                    for k in ("step_id", "tool_id", "action")))


def _duties_match(record, stages, actors, action):
    """Compare original stage bytes to independent grant and tool readbacks from the market."""
    duties = record.get("duty_receipts")
    if not isinstance(duties, dict):
        return False
    seen = set()
    previous = None
    for role, actor in zip(("approval", "execution", "independent_reconciliation"), actors, strict=True):
        stage, duty = stages[role], duties.get(role)
        if not _same_run(duty, record):
            return False
        digest = hashlib.sha256(json.dumps(stage, sort_keys=True, ensure_ascii=False,
                                           separators=(",", ":")).encode()).hexdigest()
        if (duty.get("actor_id") != actor or duty.get("duty") != role
                or duty.get("action_sha256") != action or duty.get("stage_sha256") != digest
                or duty.get("receipt_id") != stage["receipt_id"]
                or duty.get("authorization") != "granted" or duty.get("result") != "succeeded"):
            return False
        for key in ("grant_id", "tool_call_id"):
            value = duty.get(key)
            if not isinstance(value, str) or not value.strip() or (key, value.strip()) in seen:
                return False
            seen.add((key, value.strip()))
        try:
            start, event, end = (datetime.fromisoformat(duty[k].replace("Z", "+00:00"))
                                 for k in ("valid_from", "performed_at", "valid_until"))
            if (not all(x.tzinfo for x in (start, event, end)) or not start <= event < end
                    or event > datetime.now(event.tzinfo)
                    or previous is not None and event < previous):
                return False
            previous = event
        except (KeyError, AttributeError, TypeError, ValueError):
            return False
    try:
        confirmed = datetime.fromisoformat(stages["customer_confirmation"]["confirmed_at"])
        return (previous <= confirmed <= datetime.now(confirmed.tzinfo)
                and _host_execution_matches(record, duties["approval"], duties["execution"]))
    except (KeyError, TypeError, ValueError):
        return False


def _business_receipts_complete(
    issue: dict[str, Any], acceptance: dict[str, Any], version: str, build_sha: str
) -> bool:
    """Release installation receipts never substitute for business acceptance.

    This verifies the identity/completeness of a trusted market-side readback;
    raw SQL, workbook and customer signoff must be independently checked by
    the producing services, not invented by this closeout script.
    """
    receipts = acceptance.get("business_receipts")
    record = receipts.get(str(issue["number"])) if isinstance(receipts, dict) else None
    if record is None and LABEL_BUSINESS_REQUIRED not in _label_names(issue):
        return True
    if not isinstance(record, dict) or record.get("status") != "accepted":
        return False
    # The market receipt must identify the exact published release itself;
    # checking only its nested stages permits a stale top-level verdict.
    if (record.get("version") != version or record.get("build_sha") != build_sha
            or type(record.get("issue_number")) is not int or record["issue_number"] != issue["number"]):
        return False
    if any(type(record.get(k)) not in (int, str) or not str(record[k] or "").strip()
           for k in ("tenant_id", "customer_id", "task_id", "run_id")):
        return False
    if not _valid_digest(record.get("source_sha256")) or not _valid_digest(
        record.get("artifact_sha256")
    ):
        return False
    stages = record.get("stages")
    required = (
        "source", "approval", "execution", "database", "artifact",
        "independent_reconciliation", "customer_confirmation",
    )
    if not isinstance(stages, dict):
        return False
    receipt_ids = set()
    for name in required:
        stage = stages.get(name)
        if not _same_run(stage, record):
            return False
        receipt_id = stage.get("receipt_id")
        if not isinstance(receipt_id, str) or not receipt_id.strip() or receipt_id.strip() in receipt_ids:
            return False
        receipt_ids.add(receipt_id.strip())
        if stage.get("source_sha256") != record["source_sha256"]:
            return False
        expected = "accepted" if name == "customer_confirmation" else "verified"
        if stage.get("status") != expected:
            return False
    source, approval, execution, database, artifact, oracle, confirmation = map(stages.get, required)
    executor = execution.get("executed_by")
    actors = (approval.get("approved_by"), executor, oracle.get("verifier_id"))
    customer = confirmation.get("confirmed_by")
    if not all(isinstance(v, str) and v.strip() for v in (*actors, customer)):
        return False
    if len({v.strip() for v in actors}) != 3 or customer.strip() == executor.strip():
        return False
    # Check authorization and the independent readbacks against the original action.
    action = approval.get("approved_action_sha256")
    if (
        not _valid_digest(action)
        or action != execution.get("approved_action_sha256")
        or not _duties_match(record, stages, actors, action)
        or artifact.get("artifact_sha256") != record["artifact_sha256"]
        or confirmation.get("artifact_sha256") != record["artifact_sha256"]
        or not confirmation.get("confirmed_at")
        or source.get("source_kind") != "authorized_customer_original"
        or source.get("synthetic") is not False
        or database.get("inventory_committed") is not True
        or database.get("finance_committed") is not True
        or database.get("readback_verified") is not True
        or not _valid_digest(database.get("inventory_readback_sha256"))
        or not _valid_digest(database.get("finance_readback_sha256"))
        or artifact.get("format") != "xlsx"
        or artifact.get("download_hash_verified") is not True
        or not _valid_digest(oracle.get("reconciliation_sha256"))
    ):
        return False
    checks = ("original_to_database", "database_to_artifact", "inventory_and_accounting", "approval_scope")
    return all(oracle.get(k) is True for k in checks)


def _fetch_published_release(market_base: str) -> dict[str, Any]:
    """The published pointer carries linked_issues; the source catalog does not."""
    parsed = urllib.parse.urlsplit(market_base.rstrip("/"))
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return {"_error": "invalid_public_release_origin"}
    origin = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    req = urllib.request.Request(
        origin + "/download-release.json",
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            actual = urllib.parse.urlsplit(response.geturl())
            if (actual.scheme, actual.netloc) != (parsed.scheme, parsed.netloc):
                return {"_error": "public_release_redirected_to_another_origin"}
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return {"_error": "public_release_pointer_too_large"}
        value = json.loads(raw.decode("utf-8"))
        return value if isinstance(value, dict) else {"_error": "invalid_public_release_pointer"}
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {"_error": "public_release_unavailable", "_body": str(exc)[:200]}



class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward authenticated receipt or GitHub credentials to redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _http(method: str, url: str, token: str, body: dict[str, Any] | None = None) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return {"_error": "invalid_authenticated_origin"}
    req = urllib.request.Request(url, data=data, headers=_headers(token), method=method)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=30) as resp:
            raw = resp.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return {"_error": "response_too_large"}
        return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        return {"_error": exc.code}
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return {"_error": "network_error"}
    except (UnicodeError, ValueError):
        return {"_error": "invalid_json_response"}


def _fetch_acceptance(
    market_base: str, market_token: str, version: str, channel: str, build_sha: str = ""
) -> dict[str, Any]:
    query = urllib.parse.urlencode({"version": version, "channel": channel, "build_sha": build_sha})
    url = f"{market_base.rstrip('/')}/api/update-installations/receipts/acceptance?{query}"
    result = _http("GET", url, market_token)
    return result if isinstance(result, dict) else {}


def _ensure_label(repo: str, token: str, name: str, color: str, description: str) -> None:
    api = f"https://api.github.com/repos/{repo}/labels"
    result = _http("POST", api, token, {"name": name, "color": color, "description": description})
    if result.get("_error") not in (None, 422):  # 422 = already_exists
        logger.warning("ensure label %s failed: %s", name, result.get("_error"))


def _label_names(issue: dict[str, Any]) -> set[str]:
    return {
        str(label.get("name") or "")
        for label in issue.get("labels") or []
        if isinstance(label, dict)
    }


def _evidence_lines(acceptance: dict[str, Any]) -> list[str]:
    per_platform = acceptance.get("per_platform") or {}
    lines = []
    for platform in ("win", "mac"):
        stats = per_platform.get(platform) or {}
        lines.append(
            f"- {platform}: installed={int(stats.get('installed') or 0)} "
            f"failed={int(stats.get('failed') or 0)} devices={int(stats.get('devices') or 0)}"
        )
    return lines


def _reopen_issue(repo: str, token: str, issue: dict[str, Any], acceptance: dict) -> bool:
    number = int(issue["number"])
    labels = _label_names(issue)
    if str(issue.get("state")) == "open" and LABEL_FAILED in labels:
        logger.info("issue #%d already reopened for acceptance failure", number)
        return True
    api = f"https://api.github.com/repos/{repo}/issues/{number}"
    if str(issue.get("state")) != "open":
        reopened = _http("PATCH", api, token, {"state": "open"})
        if reopened.get("_error"):
            logger.error("reopen issue #%d failed: %s", number, reopened.get("_error"))
            return False
    # The repository may be public. Keep raw device identifiers and failure
    # details exclusively in the authenticated market evidence service.
    body = (
        f"【验收失败 · 自动重开】版本 `{acceptance.get('version')}` 客户机安装/运行回执异常：\n"
        + "\n".join(_evidence_lines(acceptance))
        + "\n失败明细请在受权管理端核对；公开工单只保留聚合计数。"
        + "\n\n本工单已重开，修复后沿原主线重新发布验证，不另起新单。"
    )
    commented = _http("POST", f"{api}/comments", token, {"body": body})
    if commented.get("_error"):
        logger.error("comment issue #%d failed: %s", number, commented.get("_error"))
        return False
    labeled = _http("POST", f"{api}/labels", token, {"labels": [LABEL_FAILED]})
    if labeled.get("_error"):
        logger.error("label issue #%d failed: %s", number, labeled.get("_error"))
        return False
    logger.info("issue #%d reopened with acceptance evidence", number)
    return True


def _accept_issue(repo: str, token: str, issue: dict[str, Any], acceptance: dict) -> bool:
    number = int(issue["number"])
    labels = _label_names(issue)
    if LABEL_ACCEPTED in labels and issue.get("state") == "closed":
        logger.info("issue #%d already accepted and closed", number)
        return True
    api = f"https://api.github.com/repos/{repo}/issues/{number}"
    body = (
        f"【验收通过】版本 `{acceptance.get('version')}` macOS 与 Windows "
        "客户机安装回执均健康：\n"
        + "\n".join(_evidence_lines(acceptance))
        + "\n\n工单验收关闭（回执驱动，非仅 CI 通过）。"
    )
    if LABEL_ACCEPTED not in labels:
        commented = _http("POST", f"{api}/comments", token, {"body": body})
        if commented.get("_error"):
            logger.error("comment issue #%d failed: %s", number, commented.get("_error"))
            return False
        labeled = _http("POST", f"{api}/labels", token, {"labels": [LABEL_ACCEPTED]})
        if labeled.get("_error"):
            logger.error("label issue #%d failed: %s", number, labeled.get("_error"))
            return False
    if issue.get("state") != "closed":
        closed = _http("PATCH", api, token, {"state": "closed", "state_reason": "completed"})
        if closed.get("_error") or closed.get("state") != "closed":
            logger.error("closing accepted issue #%d failed: %s", number, closed.get("_error", "unexpected_state"))
            return False
    logger.info("issue #%d marked customer-accepted and closed", number)
    return True


def _record_verdict_local(
    market_base: str,
    market_token: str,
    issue_number: int,
    version: str,
    verdict: str,
    acceptance: dict,
) -> bool:
    """Persist the verdict on the shared market host, never on an ephemeral CI runner."""
    # Persist an immutable fingerprint of the *same* business receipt used
    # for the decision. Do not copy customer names, amounts or source bytes to
    # GitHub comments or to the public-facing release ledger.
    business_receipts = acceptance.get("business_receipts")
    business = (
        business_receipts.get(str(issue_number))
        if isinstance(business_receipts, dict) else None
    )
    evidence = {
        "build_sha": acceptance.get("build_sha") or acceptance.get("git_sha"),
        "per_platform": acceptance.get("per_platform") or {},
    }
    if isinstance(business, dict):
        evidence["business_receipt_sha256"] = hashlib.sha256(
            json.dumps(
                business, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()
    payload = {
        "issue_number": int(issue_number),
        "release_version": version,
        "verdict": verdict,
        "evidence": evidence,
    }
    result = _http(
        "POST", f"{market_base.rstrip('/')}/api/work-orders/acceptance",
        market_token, payload,
    )
    if not isinstance(result, dict) or result.get("ok") is not True:
        logger.error("market verdict persistence failed for issue #%s", issue_number)
        return False
    return True

def run(args: argparse.Namespace) -> int:
    token = getattr(args, "market_token", None)
    if not isinstance(token, str) or not token.strip():
        logger.error("authenticated receipt lookup requires --market-token")
        return 2
    # Scheduled runs MUST consume the already-published pointer.  The working
    # tree catalog is only release intent and intentionally lacks linked_issues.
    if args.release_config:
        try:
            config = json.loads(Path(args.release_config).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.error("cannot read release snapshot %s: %s", args.release_config, exc)
            return 1
    else:
        config = _fetch_published_release(args.market_base)
    if not isinstance(config, dict) or config.get("_error"):
        logger.error("published release lookup failed")
        return 1

    version = str(config.get("download_version") or "").strip()
    build_sha = str(config.get("git_sha") or "").strip()
    issues = config.get("linked_issues")
    errors = published_pointer_errors(config, args.version or version, build_sha)
    if errors:
        logger.error("published release identity blocked: %s", ", ".join(errors))
        return 1
    if (
        not isinstance(issues, list)
        or any(type(n) is not int or n <= 0 for n in issues)
        or len(issues) != len(set(issues))
    ):
        logger.error("published release %s carries no unique linked_issues", version)
        return 1

    acceptance = _fetch_acceptance(
        args.market_base, token, version, args.channel, build_sha
    )
    if isinstance(acceptance, dict) and acceptance.get("_error") in (401, 403):
        logger.error("market installation receipt read denied (HTTP %s)", acceptance["_error"])
        return 1
    if not isinstance(acceptance, dict) or acceptance.get("_error"):
        logger.error("acceptance lookup failed")
        return 1
    if (
        acceptance.get("version") != version
        or str(acceptance.get("build_sha") or acceptance.get("git_sha") or "") != build_sha
    ):
        logger.error("acceptance receipt is not for this exact release")
        return 1
    verdict = str(acceptance.get("verdict") or "pending")
    logger.info("version=%s sha=%s verdict=%s linked_issues=%s",
                version, build_sha, verdict, issues)
    if verdict == "pending":
        return 0
    if verdict not in ("accepted", "rejected"):
        logger.error("unknown acceptance verdict: %s", verdict)
        return 1
    if verdict == "accepted":
        platforms = acceptance.get("per_platform")
        if not isinstance(platforms, dict):
            logger.error("accepted verdict missing per-platform evidence")
            return 1
        for platform in ("win", "mac"):
            row = platforms.get(platform)
            if (
                not isinstance(row, dict)
                or type(row.get("installed")) is not int
                or row["installed"] < 1
                or type(row.get("failed")) is not int or row["failed"] != 0
            ):
                logger.error("accepted verdict has incomplete %s evidence", platform)
                return 1

    if not issues:
        logger.info("No linked work orders; installation readback only, verdict=%s", verdict)
        return 1 if verdict == "rejected" else 0

    if args.dry_run:
        logger.info("[dry-run] installation=%s, business acceptance not evaluated", verdict)
        return int(verdict == "rejected")

    labels_ready = False

    failures = 0
    for number in issues:
        issue = _http(
            "GET", f"https://api.github.com/repos/{args.repo}/issues/{number}", args.token
        )
        if (not isinstance(issue, dict) or issue.get("_error") or type(issue.get("number")) is not int
                or issue["number"] != number or not isinstance(issue.get("labels"), list)
                or any(not isinstance(label, dict) or not label.get("name") for label in issue["labels"])):
            logger.error("fetch issue #%d failed or returned wrong identity", number)
            failures += 1
            continue
        if "pull_request" in issue:
            logger.error("linked work order #%d is a pull request, not an issue", number)
            failures += 1
            continue
        # Install receipts prove the client started, not that any customer
        # workbook, approval, stock or financial result was accepted.
        if verdict == "accepted" and not _business_receipts_complete(
            issue, acceptance, version, build_sha
        ):
            logger.error("business issue #%d lacks bound independent customer evidence", number)
            failures += 1
            continue
        # CI runner disk is ephemeral. Never report an issue closed if the
        # authoritative customer acceptance record could not be persisted.
        if not _record_verdict_local(
            args.market_base, args.market_token, number, version, verdict, acceptance
        ):
            failures += 1
            continue
        if not labels_ready:
            _ensure_label(args.repo, args.token, LABEL_FAILED, "d73a4a", "客户机验收失败，工单已自动重开")
            _ensure_label(args.repo, args.token, LABEL_ACCEPTED, "0e8a16", "双平台客户机回执健康，验收通过")
            labels_ready = True
        ok = (
            _accept_issue(args.repo, args.token, issue, acceptance)
            if verdict == "accepted"
            else _reopen_issue(args.repo, args.token, issue, acceptance)
        )
        if not ok:
            failures += 1
    return 1 if failures else 0

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token")
    parser.add_argument("--market-base", default=os.environ.get("XCAGI_MARKET_BASE_URL", ""))
    parser.add_argument("--market-token")
    parser.add_argument(
        "--release-config", default="",
        help="Explicit published pointer snapshot for offline testing; default fetches public pointer",
    )
    parser.add_argument("--version", default="")
    parser.add_argument("--channel", default="stable", choices=("stable", "staging"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.dry_run == args.apply:
        parser.error("specify exactly one of --dry-run and --apply")
    if args.version and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", args.version):
        parser.error("invalid release version")
    if args.dry_run and (args.token is not None or args.market_token is not None):
        parser.error("read-only mode uses only MARKET_ACCEPTANCE_READ_TOKEN")
    if args.apply and args.token is None:
        args.token = os.environ.get("GITHUB_TOKEN", "")
    if args.market_token is None:
        name = "MARKET_ACCEPTANCE_READ_TOKEN" if args.dry_run else "MARKET_ADMIN_TOKEN"
        args.market_token = os.environ.get(name, "")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not args.repo or not args.market_base:
        logger.error("--repo and --market-base are required")
        raise SystemExit(2)
    if args.apply and not args.token:
        logger.error("--apply requires --token")
        raise SystemExit(2)
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()

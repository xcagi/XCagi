"""Host-local operational receipts for unavailable cron registration discovery."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from app.domain.autonomy.audit_log import append_autonomy_audit, locked_action_history

logger = logging.getLogger(__name__)
ALERT_INTERVAL = timedelta(minutes=5)


def observe_discovery(job, slot: datetime, *, failed: bool, scope_routing: bool = False) -> dict:
    # An unknown registration set has no trusted tenant recipient.
    # Keep this phase in the host operator audit, separate from business runs.
    encoded = json.dumps([job.job_id, job.employee_id], ensure_ascii=False).encode()
    phase = "scope_routing" if scope_routing else "discovery"
    action_id = "employee-cron-" + phase + ":" + hashlib.sha256(encoded).hexdigest()
    try:
        with locked_action_history(action_id) as previous:
            was_open = bool(previous and previous["outcome"] == phase + "_unavailable")
            if not failed and not was_open:
                return {"audit_status": "no_open_incident"}
            now = datetime.now(UTC)
            history = previous["metadata"] if was_open else {}
            last_notice = history.get("last_notice_at")
            notify = failed and (
                not last_notice or now - datetime.fromisoformat(last_notice) >= ALERT_INTERVAL
            )
            metadata = {
                "first_seen_at": history.get("first_seen_at", now.isoformat()),
                "scheduled_for": history.get("scheduled_for", slot.astimezone(UTC).isoformat()),
                "last_seen_at": now.isoformat() if failed else history["last_seen_at"],
                "last_notice_at": now.isoformat() if notify else last_notice,
            }
            outcome = phase + ("_unavailable" if failed else "_restored")
            row = append_autonomy_audit({
                "action_id": action_id, "action": "employee_cron_scope_routing" if scope_routing else "employee_cron_scope_discovery",
                "event_type": "observation", "risk_level": "LOW", "decision": "observed",
                "source": "employee_scheduler", "outcome": outcome,
                "timestamp": now.isoformat(), "metadata": metadata,
            })
        if notify:
            logger.warning("employee cron %s unavailable job_id=%s audit_id=%s",
                           phase, job.job_id, row["id"])
        return {"audit_status": "recorded", "audit_id": row["id"], "outcome": outcome}
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        logger.warning("employee cron registration audit unavailable job_id=%s", job.job_id)
        return {"audit_status": "unknown"}

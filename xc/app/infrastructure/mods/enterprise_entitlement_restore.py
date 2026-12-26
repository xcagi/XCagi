"""Restore enterprise MOD entitlements from a persisted server session."""

import logging

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def restore_entitlements_from_session_id(session_id: str | None) -> None:
    """Recover the entitlement cache required before a protected MOD route mounts."""
    sid = (session_id or "").strip()
    if not sid:
        return
    try:
        from app.enterprise import mod_entitlements as rights

        if not rights.restore_entitlements_from_session_row(sid):
            return
        username = rights._session_username_for_entitlements(sid)
        ids = rights._augment_entitled_for_username(
            username, rights.get_cached_entitled_client_mod_ids() or set()
        )
        if ids:
            rights.apply_account_mod_ids(username, ids)
    except RECOVERABLE_ERRORS:
        logger.debug("restore entitlements from session failed", exc_info=True)

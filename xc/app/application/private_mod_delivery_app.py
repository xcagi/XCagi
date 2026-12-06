"""客户私有交付的应用层用例边界。"""

from app.application.private_mod_delivery_artifacts import (
    custom_delivery_remote_json as _custom_delivery_remote_json,
)
from app.application.private_mod_delivery_artifacts import (
    fetch_private_mod_library,
    install_custom_delivery_artifact,
    is_newer_version,
    update_private_mod_from_library,
    version_key,
)
from app.application.private_mod_delivery_progress import (
    attach_track_nodes,
    overall_status,
    set_node_status,
    set_track_status,
    stage_label,
)
from app.application.private_mod_delivery_state import (
    HAPPY_PATH,
    STAGE_GOALS,
    STAGE_LABELS,
    STAGE_TRANSITIONS,
    STAGES,
    TRACKS,
    account_projects,
    account_scope,
    allowed_next_stages,
    apply_account_state,
    assert_stage_transition,
    export_account_state,
    load_stage_flow_from_ssot,
    merge_orphan_local_delivery_into_market,
    normalize_track,
    project_state,
    stage_goal,
)


async def custom_delivery_remote_json(*args, **kwargs):
    return await _custom_delivery_remote_json(*args, **kwargs)


__all__ = [
    "HAPPY_PATH",
    "STAGES",
    "STAGE_GOALS",
    "STAGE_LABELS",
    "STAGE_TRANSITIONS",
    "TRACKS",
    "account_projects",
    "account_scope",
    "allowed_next_stages",
    "apply_account_state",
    "assert_stage_transition",
    "attach_track_nodes",
    "custom_delivery_remote_json",
    "export_account_state",
    "fetch_private_mod_library",
    "install_custom_delivery_artifact",
    "is_newer_version",
    "load_stage_flow_from_ssot",
    "merge_orphan_local_delivery_into_market",
    "normalize_track",
    "overall_status",
    "project_state",
    "set_node_status",
    "set_track_status",
    "stage_goal",
    "stage_label",
    "update_private_mod_from_library",
    "version_key",
]

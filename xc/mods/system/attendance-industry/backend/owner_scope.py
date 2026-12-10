"""考勤数据账号级归属隔离。

同一台桌面机器可能先后登录多个客户账号（开发/演示机、多租户试点），考勤人员、
部门与逐日记录必须按登录账号隔离，避免「A 公司看到 B 公司名单」。

已确认导入的归属键按稳定账号、租户映射；未绑定账号沿用当前登录用户名。
未登录/无法解析时返回空串，
调用方按「空结果 + 拒绝写入」处理（fail-closed），绝不回退到全量。

存量兼容：首次访问执行幂等迁移，为三张表补 ``owner_user_id`` 列，并把历史行
按原交付约定归属到太阳鸟账号。旧同步镜像缺少账号凭据，保留原行等待对账。
"""

from __future__ import annotations

from app.mod_sdk.attendance_account_binding import resolve_attendance_owner
from app.mod_sdk.attendance_owner_schema import LEGACY_OWNER_USERNAME, migrate_owner_column
from app.mod_sdk.errors import RECOVERABLE_ERRORS
from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path

__all__ = ["LEGACY_OWNER_USERNAME", "migrate_owner_column", "owner_from_request"]


def owner_from_request(request) -> str:
    """当前登录账号用户名；未登录或解析失败返回空串（调用方 fail-closed）。"""
    try:
        from app.mod_sdk.host_services import resolve_session_user
    except RECOVERABLE_ERRORS:
        return ""
    try:
        user = resolve_session_user(request)
    except RECOVERABLE_ERRORS:
        return ""
    if user is None:
        return ""
    try:
        return resolve_attendance_owner(resolve_mod_private_sqlite_path("taiyangniao_pro.db"), user)
    except RECOVERABLE_ERRORS:
        return ""

"""Butler activation belongs to the skill, independent of runtime version changes."""

import json

from sqlalchemy.orm import Session

from modstore_server.models import ESkill, ESkillVersion


class ButlerSkillDisabled(ValueError):
    pass


def _initial(db: Session):
    # Version 1 remains present across solidification and rollback. Never use
    # per-run overrides or a promoted copy of the policy as the activation flag.
    return (
        db.query(ESkill, ESkillVersion)
        .join(ESkillVersion, (ESkillVersion.eskill_id == ESkill.id) & (ESkillVersion.version == 1))
        .filter(ESkill.domain == "butler")
    )


def _policy(version: ESkillVersion) -> dict:
    raw: object = version.trigger_policy_json
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, str):
        raise ValueError("技能策略必须是 JSON 文本")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("butler_enabled", True), bool):
        raise ValueError("技能策略无效")
    return data


def require_enabled(db: Session, skill: ESkill) -> None:
    if skill.domain != "butler":
        return
    row = _initial(db).filter(ESkill.id == skill.id).first()
    if row is None or not _policy(row[1]).get("butler_enabled", True):
        raise ButlerSkillDisabled("管家技能已停用或缺少初始版本")


def list_skills(db: Session, user):
    query = _initial(db)
    if not user.is_admin:
        query = query.filter(ESkill.user_id == user.id)
    return [
        {
            "id": skill.id,
            "skill_id": f"eskill_{skill.id}",
            "name": skill.name,
            "description": skill.description,
            "version": str(skill.active_version),
            "kind": "butler",
            "trigger_keywords": [],
            "trigger_intent": [],
            "permission": "execute",
            "can_execute": skill.user_id == user.id,
            "is_active": _policy(initial).get("butler_enabled", True),
            "usage_count": 0,
            "created_at": skill.created_at.isoformat() if skill.created_at else "",
        }
        for skill, initial in query.all()
    ]


def set_enabled(db: Session, skill_id: int, enabled: bool) -> bool:
    row = _initial(db).filter(ESkill.id == skill_id).with_for_update().first()
    if row is None:
        return False
    version = row[1]
    version.trigger_policy_json = json.dumps(
        {**_policy(version), "butler_enabled": enabled}, ensure_ascii=False
    )
    db.commit()
    return True

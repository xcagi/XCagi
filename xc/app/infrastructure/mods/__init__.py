"""Infrastructure for Mod (extension) management and isolation."""


def installed_mod_ids() -> list[str]:
    """Read local inventory, preserving disk order followed by loaded-only IDs."""
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    try:
        from .mod_manager import get_mod_manager

        manager = get_mod_manager()
        loaded = [mod.id for mod in (manager.list_loaded_mods() or []) if getattr(mod, "id", None)]
        scanned = [mod.id for mod in manager.scan_mods() if getattr(mod, "id", None)]
        seen: set[str] = set()
        result: list[str] = []
        for raw in scanned + loaded:
            mod_id = str(raw or "").strip()
            if mod_id and mod_id not in seen:
                seen.add(mod_id)
                result.append(mod_id)
        return result
    except RECOVERABLE_ERRORS:
        return []

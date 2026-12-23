"""Self-contained Supabase table registry and data helpers for `kserver/`."""

import json
import logging
from typing import Any, Dict, List, Optional

import config

logger = logging.getLogger("kaizo_kserver.db")

TABLES: Dict[str, str] = {
    "config": "k_config",
    "bot_tasks": "k_bot_tasks",
    "guild_settings": "k_guild_settings",
    "guild_whitelist": "k_guild_whitelist",
    "protection_logs": "k_protection_logs",
    "command_configs": "k_command_configs",
    "reaction_roles": "k_reaction_roles",
    "custom_commands": "k_custom_commands",
    "giveaways": "k_giveaways",
    "economy_users": "k_economy_users",
    "economy_shop": "k_economy_shop",
    "economy_inventory": "k_economy_inventory",
    "music_playlists": "k_music_playlists",
    "music_playlist_tracks": "k_music_playlist_tracks",
    "temp_voice_channels": "k_temp_voice_channels",
    "leveling_users": "k_leveling_users",
    "guild_counters": "k_guild_counters",
    "temp_vc_settings": "k_temp_vc_settings",
    "active_temp_vcs": "k_active_temp_vcs",
    "decor_backups": "k_decor_backups",
    "awake_telemetry": "k_awake_telemetry",
    "guild_configs": "k_guild_configs",
}


class _LazySupabaseProxy:
    def __getattr__(self, name: str) -> Any:
        return getattr(config.get_supabase_client(), name)


supabase: Any = _LazySupabaseProxy()


def table_name(logical_name: str) -> str:
    if logical_name in TABLES:
        return TABLES[logical_name]
    if logical_name in TABLES.values():
        return logical_name
    raise KeyError(f"Unknown Supabase table key: {logical_name}")


def table(logical_name: str):
    return config.get_supabase_client().table(table_name(logical_name))


_settings_cache: Dict[str, Dict[str, Any]] = {}


def clear_guild_cache(guild_id: str) -> None:
    _settings_cache.pop(str(guild_id), None)


def unpack_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    if not settings:
        return settings
    warn_th = settings.get("warn_thresholds") or {}
    if isinstance(warn_th, str):
        try:
            warn_th = json.loads(warn_th)
        except Exception:
            warn_th = {}
    if isinstance(warn_th, dict):
        for section in ("economy", "tempvc", "music", "automod", "tickets"):
            sub = warn_th.get(section)
            if isinstance(sub, dict):
                for k, v in sub.items():
                    settings[k] = v
    settings["economy_enabled"] = True
    return settings


def get_guild_settings(guild_id: str) -> Dict[str, Any]:
    guild_id = str(guild_id)
    if guild_id in _settings_cache:
        return _settings_cache[guild_id]
    try:
        resp = table("guild_settings").select("*").eq("guild_id", guild_id).execute()
        if resp.data:
            data = unpack_settings(resp.data[0])
            _settings_cache[guild_id] = data
            return data
    except Exception as exc:
        logger.error(f"Error fetching guild settings for {guild_id}: {exc}")
    return {"guild_id": guild_id, "prefix": "k!, !", "economy_enabled": True}


def upsert_guild_settings(guild_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Update a guild's `k_guild_settings` row or insert it if none exists yet."""
    guild_id = str(guild_id)
    existing = table("guild_settings").select("guild_id").eq("guild_id", guild_id).execute()
    if existing.data:
        resp = table("guild_settings").update(fields).eq("guild_id", guild_id).execute()
    else:
        resp = table("guild_settings").insert({"guild_id": guild_id, **fields}).execute()
    clear_guild_cache(guild_id)
    if resp.data:
        return unpack_settings(dict(resp.data[0]))
    return {}


def get_protection_logs(guild_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    try:
        resp = (
            table("protection_logs")
            .select("*")
            .eq("guild_id", str(guild_id))
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        return resp.data or []
    except Exception as exc:
        logger.error(f"Error fetching protection logs for {guild_id}: {exc}")
        return []


def get_shop_items(guild_id: str) -> List[Dict[str, Any]]:
    try:
        resp = table("economy_shop").select("*").eq("guild_id", str(guild_id)).order("price", desc=False).execute()
        return resp.data or []
    except Exception as exc:
        logger.error(f"Error fetching shop items for {guild_id}: {exc}")
        return []


def add_shop_item(data: Dict[str, Any]) -> bool:
    try:
        resp = table("economy_shop").insert(data).execute()
        return bool(resp.data)
    except Exception as exc:
        logger.error(f"Error adding shop item: {exc}")
        return False


def remove_shop_item(guild_id: str, item_name: str) -> bool:
    try:
        resp = table("economy_shop").delete().eq("guild_id", str(guild_id)).ilike("name", item_name).execute()
        return bool(resp.data)
    except Exception as exc:
        logger.error(f"Error removing shop item {item_name}: {exc}")
        return False


def enqueue_bot_task(guild_id: str, action: str, payload: Optional[Dict[str, Any]] = None, total: int = 1, message: str = "Queued for remote bot...") -> Optional[str]:
    row = {
        "guild_id": str(guild_id),
        "action": action,
        "payload": payload or {},
        "status": "pending",
        "progress": 0,
        "total": total,
        "message": message,
    }
    resp = table("bot_tasks").insert(row).execute()
    if resp.data:
        return str(resp.data[0]["id"])
    return None


def get_bot_task(guild_id: str, task_id: str) -> Optional[Dict[str, Any]]:
    resp = table("bot_tasks").select("*").eq("guild_id", str(guild_id)).eq("id", str(task_id)).execute()
    return resp.data[0] if resp.data else None

"""Canonical Supabase table name registry with the `k_` namespace prefix."""

TABLE_PREFIX = "k_"

TABLES = {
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


def table_name(logical_name: str) -> str:
    """Resolve a logical table key to its prefixed Supabase table name."""
    if logical_name in TABLES:
        return TABLES[logical_name]
    if logical_name in TABLES.values():
        return logical_name
    raise KeyError(f"Unknown Supabase table key: {logical_name}")

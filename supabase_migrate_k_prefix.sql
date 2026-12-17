-- Kaizo Migration Script: Rename existing unprefixed tables to `k_<name>`
-- Safe & idempotent: preserves all existing rows.
-- Run this in Supabase SQL Editor BEFORE deploying the updated bot / kserver/,
-- then run `supabase_master.sql` to create any missing tables/columns.

DO $$
BEGIN
    IF to_regclass('public.guild_settings') IS NOT NULL AND to_regclass('public.k_guild_settings') IS NULL THEN ALTER TABLE public.guild_settings RENAME TO k_guild_settings; END IF;
    IF to_regclass('public.guild_whitelist') IS NOT NULL AND to_regclass('public.k_guild_whitelist') IS NULL THEN ALTER TABLE public.guild_whitelist RENAME TO k_guild_whitelist; END IF;
    IF to_regclass('public.protection_logs') IS NOT NULL AND to_regclass('public.k_protection_logs') IS NULL THEN ALTER TABLE public.protection_logs RENAME TO k_protection_logs; END IF;
    IF to_regclass('public.command_configs') IS NOT NULL AND to_regclass('public.k_command_configs') IS NULL THEN ALTER TABLE public.command_configs RENAME TO k_command_configs; END IF;
    IF to_regclass('public.reaction_roles') IS NOT NULL AND to_regclass('public.k_reaction_roles') IS NULL THEN ALTER TABLE public.reaction_roles RENAME TO k_reaction_roles; END IF;
    IF to_regclass('public.custom_commands') IS NOT NULL AND to_regclass('public.k_custom_commands') IS NULL THEN ALTER TABLE public.custom_commands RENAME TO k_custom_commands; END IF;
    IF to_regclass('public.giveaways') IS NOT NULL AND to_regclass('public.k_giveaways') IS NULL THEN ALTER TABLE public.giveaways RENAME TO k_giveaways; END IF;
    IF to_regclass('public.economy_users') IS NOT NULL AND to_regclass('public.k_economy_users') IS NULL THEN ALTER TABLE public.economy_users RENAME TO k_economy_users; END IF;
    IF to_regclass('public.economy_shop') IS NOT NULL AND to_regclass('public.k_economy_shop') IS NULL THEN ALTER TABLE public.economy_shop RENAME TO k_economy_shop; END IF;
    IF to_regclass('public.economy_inventory') IS NOT NULL AND to_regclass('public.k_economy_inventory') IS NULL THEN ALTER TABLE public.economy_inventory RENAME TO k_economy_inventory; END IF;
    IF to_regclass('public.music_playlists') IS NOT NULL AND to_regclass('public.k_music_playlists') IS NULL THEN ALTER TABLE public.music_playlists RENAME TO k_music_playlists; END IF;
    IF to_regclass('public.music_playlist_tracks') IS NOT NULL AND to_regclass('public.k_music_playlist_tracks') IS NULL THEN ALTER TABLE public.music_playlist_tracks RENAME TO k_music_playlist_tracks; END IF;
    IF to_regclass('public.temp_voice_channels') IS NOT NULL AND to_regclass('public.k_temp_voice_channels') IS NULL THEN ALTER TABLE public.temp_voice_channels RENAME TO k_temp_voice_channels; END IF;
    IF to_regclass('public.leveling_users') IS NOT NULL AND to_regclass('public.k_leveling_users') IS NULL THEN ALTER TABLE public.leveling_users RENAME TO k_leveling_users; END IF;
    IF to_regclass('public.guild_counters') IS NOT NULL AND to_regclass('public.k_guild_counters') IS NULL THEN ALTER TABLE public.guild_counters RENAME TO k_guild_counters; END IF;
    IF to_regclass('public.temp_vc_settings') IS NOT NULL AND to_regclass('public.k_temp_vc_settings') IS NULL THEN ALTER TABLE public.temp_vc_settings RENAME TO k_temp_vc_settings; END IF;
    IF to_regclass('public.active_temp_vcs') IS NOT NULL AND to_regclass('public.k_active_temp_vcs') IS NULL THEN ALTER TABLE public.active_temp_vcs RENAME TO k_active_temp_vcs; END IF;
    IF to_regclass('public.decor_backups') IS NOT NULL AND to_regclass('public.k_decor_backups') IS NULL THEN ALTER TABLE public.decor_backups RENAME TO k_decor_backups; END IF;
    IF to_regclass('public.awake_telemetry') IS NOT NULL AND to_regclass('public.k_awake_telemetry') IS NULL THEN ALTER TABLE public.awake_telemetry RENAME TO k_awake_telemetry; END IF;
    IF to_regclass('public.guild_configs') IS NOT NULL AND to_regclass('public.k_guild_configs') IS NULL THEN ALTER TABLE public.guild_configs RENAME TO k_guild_configs; END IF;
END $$;

CREATE TABLE IF NOT EXISTS k_config (
    key VARCHAR PRIMARY KEY,
    value TEXT,
    is_secret BOOLEAN DEFAULT false,
    description TEXT DEFAULT '',
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);
ALTER TABLE k_config ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS k_bot_tasks (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    action VARCHAR NOT NULL,
    payload JSONB DEFAULT '{}'::jsonb,
    status VARCHAR DEFAULT 'pending',
    progress INT DEFAULT 0,
    total INT DEFAULT 1,
    message TEXT DEFAULT '',
    result JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);
ALTER TABLE k_bot_tasks ENABLE ROW LEVEL SECURITY;

INSERT INTO storage.buckets (id, name, public)
VALUES ('k-uploads', 'k-uploads', true)
ON CONFLICT (id) DO NOTHING;

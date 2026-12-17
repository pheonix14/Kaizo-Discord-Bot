-- Kaizo MASTER SUPABASE SCHEMA (`k_` prefixed)
-- Copy and paste this into the Supabase SQL Editor and run it.
-- If migrating an existing unprefixed database, run `supabase_migrate_k_prefix.sql` instead.

-- 0. Central Configuration & Secrets Table (Service-Role Only via RLS)
CREATE TABLE IF NOT EXISTS k_config (
    key VARCHAR PRIMARY KEY,
    value TEXT,
    is_secret BOOLEAN DEFAULT false,
    description TEXT DEFAULT '',
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);
ALTER TABLE k_config ENABLE ROW LEVEL SECURITY;

-- 0b. Remote Bot Task Queue (polled by Wispbyte bot for kserver/ actions)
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

-- 1. Create `k_guild_settings` table
CREATE TABLE IF NOT EXISTS k_guild_settings (
    guild_id VARCHAR PRIMARY KEY,
    guild_name VARCHAR,

    -- Anti-Nuke Settings
    anti_ban_limit INT DEFAULT 3,
    anti_ban_time_frame INT DEFAULT 60,
    anti_kick_limit INT DEFAULT 3,
    anti_kick_time_frame INT DEFAULT 60,
    anti_channel_delete_limit INT DEFAULT 2,
    anti_channel_delete_time_frame INT DEFAULT 60,
    anti_role_delete_limit INT DEFAULT 2,
    anti_role_delete_time_frame INT DEFAULT 60,
    anti_bot_add BOOLEAN DEFAULT true,
    is_active BOOLEAN DEFAULT true,

    -- General Settings
    prefix VARCHAR DEFAULT 'k!',
    language VARCHAR DEFAULT 'en',
    embed_color VARCHAR DEFAULT '#0affe4',
    dj_role VARCHAR,
    admin_roles JSONB DEFAULT '[]'::jsonb,
    mod_roles JSONB DEFAULT '[]'::jsonb,

    -- Welcome & Goodbye
    welcome_enabled BOOLEAN DEFAULT false,
    welcome_channel VARCHAR,
    welcome_message TEXT DEFAULT 'Welcome {user} to {server}!',
    goodbye_enabled BOOLEAN DEFAULT false,
    goodbye_channel VARCHAR,
    goodbye_message TEXT DEFAULT '{user} left the server.',

    -- Leveling
    leveling_enabled BOOLEAN DEFAULT false,
    xp_rate FLOAT DEFAULT 1.0,
    level_up_message_enabled BOOLEAN DEFAULT true,
    level_up_channel VARCHAR,
    level_up_message TEXT DEFAULT 'GG {user}, you leveled up to level {level}!',
    xp_blacklist_channels JSONB DEFAULT '[]'::jsonb,

    -- Logging
    logging_enabled BOOLEAN DEFAULT false,
    log_channel VARCHAR,
    log_events JSONB DEFAULT '{"message_delete": true, "message_edit": true, "member_join": true}'::jsonb,

    -- Moderation Settings
    k4_defence_enabled BOOLEAN DEFAULT false,
    automod_rules JSONB DEFAULT '{}'::jsonb,
    warn_thresholds JSONB DEFAULT '{"3": "mute", "5": "kick", "10": "ban"}'::jsonb,
    mute_role VARCHAR,
    mod_log_channel VARCHAR,

    -- Tickets
    ticket_enabled BOOLEAN DEFAULT false,
    ticket_category VARCHAR,
    ticket_support_role VARCHAR,
    ticket_log_channel VARCHAR,
    ticket_limit INT DEFAULT 1,
    ticket_panel_message TEXT DEFAULT 'Click the button below to open a support ticket.',

    -- Live Stats Counters
    counter_style VARCHAR DEFAULT 'dot',
    counter_refresh_interval INT DEFAULT 10,
    counter_category_id VARCHAR,
    counter_tracked_vc_id VARCHAR,
    counter_total_chan_id VARCHAR,
    counter_total_fmt VARCHAR DEFAULT 'Total: {count}',
    counter_online_chan_id VARCHAR,
    counter_online_fmt VARCHAR DEFAULT 'Online: {count}',
    counter_offline_chan_id VARCHAR,
    counter_offline_fmt VARCHAR DEFAULT 'Offline: {count}',
    counter_invc_chan_id VARCHAR,
    counter_invc_fmt VARCHAR DEFAULT 'In VC: {count}',

    -- Temp VC
    temp_vc_lobby VARCHAR,
    temp_vc_category VARCHAR,
    temp_vc_name_format VARCHAR DEFAULT '{user}''s Lounge',
    temp_vc_limit INT DEFAULT 0,
    temp_vc_locked BOOLEAN DEFAULT false
);

-- 2. Create `k_guild_whitelist` table
CREATE TABLE IF NOT EXISTS k_guild_whitelist (
    guild_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    reason TEXT DEFAULT 'No reason provided',
    executor_tag VARCHAR DEFAULT 'System',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (guild_id, user_id)
);

-- 3. Create `k_protection_logs` table
CREATE TABLE IF NOT EXISTS k_protection_logs (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    event_type VARCHAR NOT NULL,
    executor_id VARCHAR NOT NULL,
    executor_tag VARCHAR DEFAULT 'Unknown',
    action_taken VARCHAR NOT NULL,
    details TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 4. Create `k_command_configs` table
CREATE TABLE IF NOT EXISTS k_command_configs (
    guild_id VARCHAR NOT NULL,
    command_name VARCHAR NOT NULL,
    enabled BOOLEAN DEFAULT true,
    permission_level VARCHAR DEFAULT 'Everyone',
    cooldown INT DEFAULT 0,
    allowed_channels JSONB DEFAULT '[]'::jsonb,
    allowed_roles JSONB DEFAULT '[]'::jsonb,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (guild_id, command_name)
);

-- 5. Create `k_reaction_roles` table
CREATE TABLE IF NOT EXISTS k_reaction_roles (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    message_id VARCHAR NOT NULL,
    channel_id VARCHAR NOT NULL,
    emoji VARCHAR NOT NULL,
    role_id VARCHAR NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    UNIQUE(guild_id, message_id, emoji)
);

-- 6. Create `k_custom_commands` table
CREATE TABLE IF NOT EXISTS k_custom_commands (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    trigger_word VARCHAR NOT NULL,
    response_text TEXT NOT NULL,
    permission_level VARCHAR DEFAULT 'Everyone',
    image_url TEXT,
    gif_url TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    UNIQUE(guild_id, trigger_word)
);

-- 7. Create `k_giveaways` table
CREATE TABLE IF NOT EXISTS k_giveaways (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    channel_id VARCHAR NOT NULL,
    message_id VARCHAR NOT NULL,
    host_id VARCHAR NOT NULL,
    prize VARCHAR NOT NULL,
    winners_count INT DEFAULT 1,
    start_time TIMESTAMP WITH TIME ZONE,
    end_time TIMESTAMP WITH TIME ZONE NOT NULL,
    is_ended BOOLEAN DEFAULT false,
    restrict_roles_enabled BOOLEAN DEFAULT false,
    allowed_roles JSONB DEFAULT '[]'::jsonb,
    roles_mode VARCHAR DEFAULT 'any',
    roles_reverse BOOLEAN DEFAULT false,
    animation_style VARCHAR DEFAULT 'scrolling_wheel',
    embed_config JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 8. Ensure new columns exist on `k_guild_settings`, `k_custom_commands`, `k_giveaways`
DO $$
BEGIN
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_style VARCHAR DEFAULT 'dot';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_refresh_interval INT DEFAULT 10;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_category_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_tracked_vc_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_total_chan_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_total_fmt VARCHAR DEFAULT 'Total: {count}';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_online_chan_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_online_fmt VARCHAR DEFAULT 'Online: {count}';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_offline_chan_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_offline_fmt VARCHAR DEFAULT 'Offline: {count}';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_invc_chan_id VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS counter_invc_fmt VARCHAR DEFAULT 'In VC: {count}';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS temp_vc_lobby VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS temp_vc_category VARCHAR;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS temp_vc_name_format VARCHAR DEFAULT '{user}''s Lounge';
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS temp_vc_limit INT DEFAULT 0;
    ALTER TABLE k_guild_settings ADD COLUMN IF NOT EXISTS temp_vc_locked BOOLEAN DEFAULT false;

    ALTER TABLE k_custom_commands ADD COLUMN IF NOT EXISTS image_url TEXT;
    ALTER TABLE k_custom_commands ADD COLUMN IF NOT EXISTS gif_url TEXT;

    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS start_time TIMESTAMP WITH TIME ZONE;
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS restrict_roles_enabled BOOLEAN DEFAULT false;
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS allowed_roles JSONB DEFAULT '[]'::jsonb;
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS roles_mode VARCHAR DEFAULT 'any';
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS roles_reverse BOOLEAN DEFAULT false;
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS animation_style VARCHAR DEFAULT 'scrolling_wheel';
    ALTER TABLE k_giveaways ADD COLUMN IF NOT EXISTS embed_config JSONB DEFAULT '{}'::jsonb;
END $$;

-- 9. Create `k_economy_users` table
CREATE TABLE IF NOT EXISTS k_economy_users (
    user_id VARCHAR NOT NULL,
    guild_id VARCHAR NOT NULL,
    wallet BIGINT DEFAULT 0,
    bank BIGINT DEFAULT 0,
    last_daily TIMESTAMP WITH TIME ZONE,
    last_weekly TIMESTAMP WITH TIME ZONE,
    last_monthly TIMESTAMP WITH TIME ZONE,
    last_work TIMESTAMP WITH TIME ZONE,
    last_rob TIMESTAMP WITH TIME ZONE,
    last_crime TIMESTAMP WITH TIME ZONE,
    last_fish TIMESTAMP WITH TIME ZONE,
    last_hunt TIMESTAMP WITH TIME ZONE,
    last_mine TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (user_id, guild_id)
);

-- 10. Create `k_economy_shop` table
CREATE TABLE IF NOT EXISTS k_economy_shop (
    item_id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    description TEXT,
    price BIGINT NOT NULL,
    type VARCHAR DEFAULT 'collectable',
    role_id VARCHAR,
    emoji VARCHAR,
    stock INT DEFAULT -1,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 11. Create `k_economy_inventory` table
CREATE TABLE IF NOT EXISTS k_economy_inventory (
    user_id VARCHAR NOT NULL,
    guild_id VARCHAR NOT NULL,
    item_id UUID NOT NULL REFERENCES k_economy_shop(item_id) ON DELETE CASCADE,
    quantity INT DEFAULT 1,
    PRIMARY KEY (user_id, guild_id, item_id)
);

-- 12. Create `k_music_playlists` table
CREATE TABLE IF NOT EXISTS k_music_playlists (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    share_code VARCHAR UNIQUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    UNIQUE(user_id, name)
);

-- 13. Create `k_music_playlist_tracks` table
CREATE TABLE IF NOT EXISTS k_music_playlist_tracks (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    playlist_id UUID NOT NULL REFERENCES k_music_playlists(id) ON DELETE CASCADE,
    title VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    duration INT,
    position INT NOT NULL
);

-- 14. Create `k_temp_voice_channels` table
CREATE TABLE IF NOT EXISTS k_temp_voice_channels (
    channel_id VARCHAR PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    owner_id VARCHAR NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 15. Create `k_leveling_users` table
CREATE TABLE IF NOT EXISTS k_leveling_users (
    guild_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    xp INT DEFAULT 0,
    level INT DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (guild_id, user_id)
);

-- 16. Create `k_guild_counters` table
CREATE TABLE IF NOT EXISTS k_guild_counters (
    guild_id VARCHAR PRIMARY KEY,
    category_id VARCHAR,
    total_channel_id VARCHAR,
    online_channel_id VARCHAR,
    offline_channel_id VARCHAR,
    invc_channel_id VARCHAR,
    tracked_vc_id VARCHAR,
    style VARCHAR DEFAULT 'minimal',
    refresh_interval VARCHAR DEFAULT '7d',
    total_format VARCHAR DEFAULT 'members: {count}',
    online_format VARCHAR DEFAULT 'online: {online}',
    offline_format VARCHAR DEFAULT 'offline: {offline}',
    invc_format VARCHAR DEFAULT 'in vc: {invc}',
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 17. Create `k_temp_vc_settings` table
CREATE TABLE IF NOT EXISTS k_temp_vc_settings (
    guild_id VARCHAR PRIMARY KEY,
    lobby_channel_id VARCHAR,
    category_id VARCHAR,
    default_limit INT DEFAULT 0,
    default_name_format VARCHAR DEFAULT '{user}''s VC',
    default_locked BOOLEAN DEFAULT false,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 18. Create `k_active_temp_vcs` table
CREATE TABLE IF NOT EXISTS k_active_temp_vcs (
    channel_id VARCHAR PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    owner_id VARCHAR NOT NULL,
    is_locked BOOLEAN DEFAULT false,
    is_hidden BOOLEAN DEFAULT false,
    allowed_users JSONB DEFAULT '[]'::jsonb,
    banned_users JSONB DEFAULT '[]'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 19. Create `k_decor_backups` table
CREATE TABLE IF NOT EXISTS k_decor_backups (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    guild_id VARCHAR NOT NULL,
    channels_backup JSONB DEFAULT '[]'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 20. Create `k_awake_telemetry` table
CREATE TABLE IF NOT EXISTS k_awake_telemetry (
    node_url VARCHAR PRIMARY KEY,
    label TEXT DEFAULT '',
    last_seen TIMESTAMP WITH TIME ZONE,
    ping_count INT DEFAULT 0,
    peers JSONB DEFAULT '[]'::jsonb,
    is_active BOOLEAN DEFAULT true,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 21. Create `k_guild_configs` table (legacy read support)
CREATE TABLE IF NOT EXISTS k_guild_configs (
    guild_id VARCHAR PRIMARY KEY,
    guild_name VARCHAR,
    config JSONB DEFAULT '{}'::jsonb,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 22. Public Storage bucket for dashboard image uploads (`k-uploads`)
INSERT INTO storage.buckets (id, name, public)
VALUES ('k-uploads', 'k-uploads', true)
ON CONFLICT (id) DO NOTHING;

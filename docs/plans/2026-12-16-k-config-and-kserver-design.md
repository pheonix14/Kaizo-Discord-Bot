# `k_config`, `k_<name>` Table Prefix, and Standalone `kserver/` Control Panel Design

Date: 2026-12-16. Status: User instructed `build it` after Approach A selection and Part 1 playback confirmation (provisional agent calls noted in Decisions).

## Intent
Refactor [Kaizo-Discord-Bot](file:///C:/Users/Roset/Kaizo-Discord-Bot) so that `.env` / host environment variables only need Supabase credentials (`SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_SECRET_KEY`), all other bot/panel secrets and runtime configuration live in a `k_config` table in Supabase, all bot database tables use a `k_` prefix (`k_<name>`), and the web control panel lives in a standalone, self-contained `kserver/` directory ready to deploy on **Render** or **Vercel** while the Discord bot runs on **Wispbyte**.

## Goals, Non-Goals, Anti-Goals
- **Goals:**
  - `.env` requires only `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_SECRET_KEY`).
  - All bot & panel secrets/settings live in `k_config` (`DISCORD_BOT_TOKEN`, `DISCORD_APP_ID`, `DISCORD_CLIENT_SECRET`, `FLASK_SECRET_KEY`, `DEVELOPER_ID`, `HOST`, `PORT`, `HOST_URL`, `DISCORD_REDIRECT_URI`, `SELF_URL`, `AWAKE_URL`, `SUPABASE_STORAGE_BUCKET`). Note: `BYPASS_DISCORD` is excluded from `k_config` and stays local-only (disabled whenever `VERCEL` or `RENDER` is set).
  - Every Supabase table queried by the bot and control panel is prefixed `k_` (`k_config`, `k_bot_tasks` + 20 `k_<name>` tables), defined in `supabase_master.sql` with an idempotent `supabase_migrate_k_prefix.sql` rename script.
  - Standalone `kserver/` folder deploys directly to Vercel (`api/index.py`, `vercel.json`) or Render (`render.yaml`, `app.py` via Gunicorn) with web-only dependencies and zero dependency on `src.bot` or `discord.py`.
  - Root bot runs cleanly on Wispbyte (`main.py` defaulting to bot-only when `RUN_MODE` is unset or `bot`, with optional `--mode all` for legacy combined local testing if needed).
- **Non-Goals:**
  - Automatically connecting to or mutating a live Supabase instance during setup (SQL scripts are generated for the user to run in Supabase SQL Editor, and a seed CLI `scripts/seed_k_config.py` populates `k_config` when executed against real credentials).
  - Direct Gateway RPC from Vercel serverless into Wispbyte memory (instead, single-step Discord actions run synchronously via Discord REST API v10, and multi-channel batch loops queue into `k_bot_tasks` polled by Wispbyte).
- **Anti-Goals:**
  - Exposing `k_config` secrets via Supabase `anon` / `publishable` roles (RLS must be enabled on `k_config` with zero public policies).
  - Hardcoding or committing any real secrets in code, `.env.example`, or SQL files.
  - Leaving duplicate unprefixed table strings or direct `os.getenv` bypasses for `k_config` keys.

## Constraints
- **Python / Runtime:** Python >= 3.11 (local `.venv` verified on Python 3.13.14; `supabase==2.34.2`, `flask==3.1.3`, `discord-py==2.7.1`).
- **Vercel Serverless Limits:** Setting Root Directory to `kserver` uploads only files inside `kserver/`; filesystem is read-only (except `/tmp`), background daemon threads do not persist across requests, and `discord.py`/`PyNaCl`/`yt-dlp` must not be required in `kserver/requirements.txt`.
- **Render Web Service:** Injects `PORT` dynamically per container; runs `gunicorn app:app` from `kserver/`.
- **Supabase RLS & `supabase-py` (`2.34.2`):** `create_client(url, service_role_or_secret_key)` bypasses RLS; enabling RLS without `anon`/`authenticated` policies protects `k_config`.
- **PostgREST Embedded Joins:** `src/db/client.py` executes `.select("*, music_playlist_tracks(*)")` and `.select("quantity, economy_shop(*)")` which must also update to `k_music_playlist_tracks(*)` and `k_economy_shop(*)`.

## Approach
**Approach A** (chosen by user):
1. **Shared Bootstrap & Precedence (`env > k_config > default`):**
   - Required bootstrap env vars: `SUPABASE_URL` and (`SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_SECRET_KEY`).
   - Precedence for every managed config key: non-empty, non-placeholder host/process env var -> `k_config` row in Supabase -> safe default (`HOST="127.0.0.1"`, `PORT=8000`, `SUPABASE_STORAGE_BUCKET="k-uploads"`). `BYPASS_DISCORD` is excluded from `k_config` and disabled whenever `VERCEL` or `RENDER` is set.
   - Mode-aware validation (`validate_config(mode)`): `bot` requires `DISCORD_BOT_TOKEN`; `web` requires `FLASK_SECRET_KEY` (explicit fail-fast so Vercel/Render signed sessions stay valid across cold starts), `DISCORD_APP_ID`, `DISCORD_CLIENT_SECRET`; `all` requires both.
2. **Centralized Table Registry (`k_<name>`):**
   - Define `TABLES` mapping in `src/db/tables.py` (and mirrored/shared cleanly in `kserver/db.py` since `kserver/` must be self-contained for Vercel Root Directory deployment) mapping logical names to `k_<name>` for `k_config`, `k_bot_tasks`, and all 20 `k_<name>` tables:
     - `k_config`, `k_bot_tasks`
     - `k_guild_settings`, `k_guild_whitelist`, `k_protection_logs`, `k_command_configs`, `k_reaction_roles`, `k_custom_commands`, `k_giveaways`
     - `k_economy_users`, `k_economy_shop`, `k_economy_inventory`, `k_music_playlists`, `k_music_playlist_tracks`, `k_temp_voice_channels`, `k_leveling_users`
     - `k_guild_counters`, `k_temp_vc_settings`, `k_active_temp_vcs`, `k_decor_backups`, `k_awake_telemetry`, `k_guild_configs`
3. **Root Bot (`src/`, `main.py`) for Wispbyte:**
   - `src/config.py` creates the shared Supabase client from bootstrap credentials, loads `k_config`, exposes `get(key, default=None)`, `reload_config()`, and `validate_config(mode)`.
   - `src/db/client.py` reuses `src/config.get_supabase_client()` and `TABLES`, updating all `.table(...)` calls and the two embedded join selects (`k_music_playlist_tracks(*)`, `k_economy_shop(*)`).
   - Cogs (`custom_commands.py`, `giveaways.py`, `temp_vc.py`, `help.py`), `engine.py`, and `admin_utils.py` use `TABLES` and `config`.
   - `GiveawaysCog` adds a lightweight 20s polling check for `message_id == "pending"` rows in `k_giveaways` (guarded by an in-flight set), and `RemoteTasksCog` polls `k_bot_tasks` (10s) + publishes a bot heartbeat row (`bot://wispbyte`) to `k_awake_telemetry` so long batch actions and live status work from `kserver/`.
   - `main.py` supports `--mode bot|all` (and `RUN_MODE`, defaulting to `bot` for Wispbyte; `all` remains available for combined local runs).
   - `src/web/flask_app.py` and `src/web/server.py` (if invoked via legacy `--mode all` or directly) also route through `config` + `TABLES` so no broken unprefixed references remain in `src/`.
4. **Standalone `kserver/` Control Panel for Render & Vercel:**
   - Self-contained directory `kserver/`:
     - `kserver/config.py`: identical `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY`/`SUPABASE_SECRET_KEY` bootstrap and `k_config` loader (`env > k_config > default`).
     - `kserver/db.py`: Supabase client + `TABLES` (`k_<name>`) + standalone DB helpers (`get_guild_settings`, `clear_guild_cache`, `get_protection_logs`, `remove_shop_item`, etc.).
     - `kserver/discord_rest.py`: Discord REST API v10 helper using `Bot <DISCORD_BOT_TOKEN>` from `k_config` to handle bot guilds, guild channels/roles, `server_audit`, `server_export`, `delete_channel`, `create_role`, `create_mod_log_channel`, `create_temp_vc_lobby`, `stats_add`, `send-embed-roles` (persisting non-link toggle buttons to `k_reaction_roles`), and `welcome/test` & `goodbye/test`.
     - `kserver/fonts.py`, `kserver/templates/`, `kserver/static/`: self-contained UI assets and font helpers.
     - `kserver/app.py`: standalone Flask WSGI app (`app`) with ProxyFix, `itsdangerous`-signed session cookies (`FLASK_SECRET_KEY`), Supabase-backed `k_config` + `k_*` tables, serverless-safe telemetry (`VERCEL` skips background ping thread and uses `/tmp` or Supabase-only instead of read-only project root disk), Supabase Storage image uploads (`k-uploads` bucket returning persistent `https://` URLs), and `k_bot_tasks` queuing + `/api/guild/<guild_id>/task-progress/<task_id>` polling for batch operations (`server_bulkpermissions`, `server_font_apply`, `server_apply_layout`, `server_template_apply`, `stats_refresh_all`, `create_mute_role`).
     - `kserver/api/index.py`: `from app import app` for Vercel Python runtime.
     - `kserver/vercel.json`, `kserver/render.yaml`, `kserver/requirements.txt`, `kserver/.env.example`, `kserver/README.md`.
5. **SQL Schemas & Seed Tooling:**
   - `supabase_master.sql`: creates `k_config` (with RLS enabled, no public policies) and all 20 `k_<name>` tables including missing columns (`custom_commands.image_url/gif_url`, `giveaways` scheduling/role/embed columns) and the 6 missing tables (`k_guild_counters`, `k_temp_vc_settings`, `k_active_temp_vcs`, `k_decor_backups`, `k_awake_telemetry`, `k_guild_configs`).
   - `supabase_migrate_k_prefix.sql`: idempotent Postgres `DO $$` script to rename existing unprefixed tables (`ALTER TABLE IF EXISTS ... RENAME TO k_...`) without losing data, then create `k_config` + missing tables/columns.
   - `scripts/seed_k_config.py`: CLI tool (`--from-env` / interactive / `--set KEY=VAL` / `--list` with secret masking) to upsert settings into `k_config`.

## Specification

### Inputs
| Input | Type | Required | Constraints | Default |
|---|---|---|---|---|
| `SUPABASE_URL` | env / `.env` string | Yes | Valid `https://...` URL, non-placeholder | None (raises `ValueError`) |
| `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_SECRET_KEY` | env / `.env` string | Yes | Non-empty, non-placeholder | None (raises `ValueError`) |
| `k_config` rows (`key`, `value`, `is_secret`) | Supabase table | For bot/web keys not in env | `key` non-empty string | Empty dict if table empty |
| `RUN_MODE` / `--mode` (`main.py`) | `"bot" \| "all"` | No | Allowlisted enum | `"bot"` |

### Outputs
| Case | Result | Shape |
|---|---|---|
| Bootstrap + `k_config` loaded | Populates `config.<KEY>` from `env > k_config > default` | Typed attributes (`PORT: int`, `BYPASS_DISCORD: bool`, strings) |
| Missing `SUPABASE_URL` or service key | Fails fast before connecting | `ValueError("Missing Supabase bootstrap credentials...")` |
| Missing required key for active mode (`DISCORD_BOT_TOKEN` in `bot`; `DISCORD_APP_ID`/`DISCORD_CLIENT_SECRET` in `web`) | Fails fast with actionable message naming missing keys & `scripts/seed_k_config.py` | `ValueError` |
| `kserver/` HTTP routes on Vercel / Render | Serves dashboard HTML & JSON APIs from `k_*` tables and Discord REST v10 | Flask responses (`200`, `401`, `400`, `503` when remote bot action unavailable) |

### Edge Cases
| Case | Input | Expected Behaviour |
|---|---|---|
| Placeholder value in `.env` (`your_discord_bot_token_here`) | `.env` retains template placeholder while `k_config` has real value | Placeholders (`your_*_here`, `YOUR_*_HERE`) are treated as unset so `k_config` wins |
| Empty or missing `k_config` table at import time | Fresh DB before SQL migration | `load_k_config()` logs clear warning and raises only at `validate_config(mode)` (or returns empty dict so `scripts/seed_k_config.py` / health checks can still diagnose cleanly) |
| Vercel read-only filesystem | `VERCEL=1` or read-only `PROJECT_ROOT` | Telemetry skips writing `awake_telemetry.json` to project root (uses `/tmp` + Supabase) and skips spawning daemon `TelemetryPingLoop` thread |
| Remote Wispbyte bot (`kserver/` standalone) | `/api/guild/<id>/channels`, `/roles`, `/guilds` | Uses Discord REST API v10 (`Bot <token>`) with caching/error handling instead of crashing on missing `src.bot.engine` |
| Missing Discord token on `/api/status` or `/health` in `kserver/` | `DISCORD_BOT_TOKEN` empty in `web` mode | `/health` still returns `200 {"web": "healthy", ...}` without crashing |
| PostgREST embedded relation queries | `k_music_playlists` + `k_music_playlist_tracks`, `k_economy_inventory` + `k_economy_shop` | Select strings dynamically use `f"*, {TABLES['music_playlist_tracks']}(*)"` and `f"quantity, {TABLES['economy_shop']}(*)"` |

### Acceptance Criteria
- [ ] `.env.example` and `kserver/.env.example` list only `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` (with optional `SUPABASE_SECRET_KEY` / `RUN_MODE` documented in comments).
- [ ] `src/config.py` and `kserver/config.py` load values with `env > k_config > default` precedence, ignore placeholder strings (`your_*_here`), and mask/never log secret values.
- [ ] Unit tests verify `env > k_config > default` precedence, placeholder ignoring, `validate_config("bot"|"web"|"all")`, and missing Supabase credential failure.
- [ ] Zero hardcoded unprefixed table names remain in `src/` or `kserver/` `.table(...)` / `.from_(...)` / PostgREST embedded select calls; all route through `TABLES` mapping to `k_<name>`.
- [ ] `supabase_master.sql` defines `k_config` (RLS enabled, no public policies) and all 20 `k_<name>` tables; `supabase_migrate_k_prefix.sql` safely renames existing unprefixed tables if they exist.
- [ ] `kserver/` imports cleanly via Flask test client (`kserver/api/index.py` -> `app`) with mocked Supabase, serves `/health`, `/`, `/login`, `/api/status`, `/api/guild/<id>/channels`, and handles `VERCEL=1` without spawning background threads or writing to project root.
- [ ] `scripts/seed_k_config.py --help` and dry-run / unit tests verify seeding logic without mutating live databases or leaking secrets.
- [ ] Existing unit tests (`test_k4_defence.py`, `test_developer.py`) and new unit tests pass in `.venv\Scripts\python.exe`.

### Out of Scope
- Deploying directly to user's Wispbyte, Render, or Vercel accounts.
- Running SQL migrations against a live remote Supabase project (we do not have user's live Supabase credentials).
- Rewriting `bot.py` (`disnake` legacy file) unless referencing config.

## Decisions
- **User's calls:**
  - Option A (`k_config` + all tables prefixed `k_<name>`).
  - Approach A (shared `k_config` KV table with `env > k_config > default` precedence, centralized table registry).
  - Separate self-contained `kserver/` control panel folder deployable to Render or Vercel, while bot deploys on Wispbyte.
- **Agent's calls (provisional per user `"build it"` directive):**
  - Default `main.py` `RUN_MODE` to `"bot"` (for Wispbyte), keeping `--mode all` available for local combined bot+web runs.
  - Copy `templates/` and `static/` (plus `fonts.py`) into `kserver/` so setting Root Directory = `kserver` works standalone on Vercel and Render without parent-path escapes.
  - Treat `your_*_here` / `YOUR_*_HERE` placeholder strings as unset when evaluating env var overrides.
  - Add a 20s polling check in `GiveawaysCog` (`k_giveaways` `message_id == "pending"`) and `RemoteTasksCog` (`k_bot_tasks` 10s loop + `bot://wispbyte` heartbeat in `k_awake_telemetry`) so remote `kserver/` actions and giveaways execute on the Wispbyte bot.
  - Route `/api/upload-image` through Supabase Storage (`k-uploads` public bucket) so Discord embeds receive persistent `https://` URLs on Vercel/Render.
  - Sign session cookies with `itsdangerous.URLSafeTimedSerializer` (`FLASK_SECRET_KEY`), fail fast if `FLASK_SECRET_KEY` is missing in `web` mode, and keep `BYPASS_DISCORD` out of `k_config` (disabled whenever `VERCEL` or `RENDER` is set).
  - Leave `test_oauth_creds.py` / `test_supabase.py` untouched (out-of-scope legacy test scripts from earlier templates).

## Sources
- `supabase-py` `2.34.2` `create_client` signature inspected locally in `.venv`.
- Supabase RLS `service_role` bypass behavior verified via Supabase docs search (`supabase.com`, 2026-12-16).
- Vercel Python Flask deployment conventions (`api/index.py`, `vercel.json`, `requirements.txt`) verified via Vercel docs search (`vercel.com`, 2026-12-16).

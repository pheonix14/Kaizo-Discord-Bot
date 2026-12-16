# `k_config`, `k_<name>` Table Prefix, and Standalone `kserver/` Implementation Plan

> For the executing agent: use `godmode:inline-execution` to run this plan task by task. Steps use checkboxes for tracking.

**Goal:** Refactor [Kaizo-Discord-Bot](file:///C:/Users/Roset/Kaizo-Discord-Bot) so `.env` only needs Supabase credentials, all other secrets/settings live in `k_config` (`env > k_config > default`), all Supabase tables use a `k_` prefix (`k_<name>`), and `kserver/` deploys standalone to Render or Vercel while the bot runs on Wispbyte.
**Design:** `docs/plans/2026-12-16-k-config-and-kserver-design.md`
**Architecture:** A shared `k_config` key-value loader (`env > k_config > default`) + centralized `TABLES` registry (`k_<name>`) backs both the Wispbyte bot (`src/`) and a self-contained Flask control panel (`kserver/`). `kserver/` talks to Supabase (`k_*` tables + Storage) and Discord REST API v10 directly, delegating long multi-channel operations and giveaways through `k_bot_tasks` and `k_giveaways` polled by the Wispbyte bot, with `itsdangerous`-signed session cookies.
**Stack:** Python 3.11+ (3.13.14 local), `supabase==2.34.2`, `flask==3.1.3`, `itsdangerous`, `python-dotenv==1.2.4`, `requests`, `discord-py==2.7.1` (bot only), `gunicorn` (Render).

## Global Constraints
- `.env` / host env requires only `SUPABASE_URL` and (`SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_SECRET_KEY`).
- Precedence: `non-empty, non-placeholder host env var > k_config row > default`. Placeholder strings (`your_*_here`, `YOUR_*_HERE`) count as unset.
- `BYPASS_DISCORD` is excluded from `k_config` and disabled whenever `VERCEL` or `RENDER` env vars are set.
- `k_config` has Row Level Security enabled with zero `anon`/`authenticated` policies.
- `kserver/` must be 100% self-contained (zero `src.*` or `discord.py` imports, local `templates/` and `static/`, no background threads or root-disk writes when `VERCEL` is set).
- Every Supabase table in `src/` and `kserver/` resolves through the `TABLES` registry (`k_<name>`), including PostgREST embedded relation selects (`k_music_playlist_tracks(*)`, `k_economy_shop(*)`).
- Never log or expose secret values (`DISCORD_BOT_TOKEN`, `DISCORD_CLIENT_SECRET`, `FLASK_SECRET_KEY`, `SUPABASE_SERVICE_ROLE_KEY`).

## Review Focus
1. **Unseeded `k_config` or placeholder `.env` at import time:** Importing `src.config` or `src.db.client` during tests or before `seed_k_config.py` must not crash tests when Supabase client is mocked or lazy, while `validate_config(mode)` still fails fast with an actionable error at startup. (Pinned to Task 1 & Task 2)
2. **Unsigned or tampered `session` cookie in `kserver/`:** Forged JSON cookies must fail `verify_session()`, and missing `FLASK_SECRET_KEY` in `web` mode must fail validation rather than silently minting an ephemeral key that breaks Vercel cold starts. (Pinned to Task 6)
3. **PostgREST embedded joins (`music_playlist_tracks(*)`, `economy_shop(*)`):** Both string table names and embedded `.select(...)` relation names must carry the `k_` prefix. (Pinned to Task 2)
4. **Vercel read-only filesystem & no background threads:** `VERCEL=1` must prevent spawning `TelemetryPingLoop` and redirect/skip local `awake_telemetry.json` disk writes without raising `OSError`. (Pinned to Task 6)
5. **`k_bot_tasks` status contract with `templates/server.html`:** Error terminal state must be `"error"` (matching `server.html` line 3566), alongside `"pending"`, `"running"`, `"completed"`. (Pinned to Task 4 & Task 6)

## Sources
- `supabase-py` `2.34.2` `create_client(supabase_url, supabase_key)` inspected locally in `.venv` (2026-12-16).
- Supabase RLS `service_role` bypass verified via `supabase.com` docs search (2026-12-16).
- Vercel Python Flask layout (`api/index.py`, `vercel.json`, `requirements.txt`) verified via `vercel.com` docs search (2026-12-16).

## File Map
| File | Action | Responsibility |
|---|---|---|
| `src/db/tables.py` | Create | Canonical `TABLES` dict (`logical -> k_<name>`) and `table_name(key)` helper |
| `src/config.py` | Modify | Supabase-only bootstrap, `k_config` loader (`env > k_config > default`), `validate_config(mode)`, `reload_config()` |
| `src/db/client.py` | Modify | Shared lazy/cached Supabase client + `TABLES` usage across all queries and embedded joins |
| `src/bot/cogs/custom_commands.py`, `giveaways.py`, `temp_vc.py` | Modify | Route `.table(...)` calls through `db_client.table(...)`; add `pending` giveaway poller |
| `src/bot/cogs/remote_tasks.py` | Create | Polls `k_bot_tasks` & publishes bot heartbeat to `k_awake_telemetry` for Wispbyte <-> `kserver/` |
| `src/bot/engine.py`, `src/bot/admin_utils.py`, `src/bot/cogs/help.py` | Modify | Ensure clean config attribute access & register `RemoteTasksCog` |
| `main.py` | Modify | Support `--mode bot|all` (`RUN_MODE`, default `bot`), `validate_config`, clean bot startup |
| `src/web/flask_app.py`, `src/web/server.py` | Modify | Use `config` + `TABLES` + signed session helper (keep legacy `--mode all` consistent) |
| `supabase_master.sql`, `supabase_migrate_k_prefix.sql` | Modify / Create | Complete `k_config` (RLS), `k_bot_tasks`, 20 `k_<name>` tables, `k-uploads` bucket, idempotent rename migration |
| `scripts/seed_k_config.py`, `.env.example` | Create / Modify | CLI to seed/list `k_config` securely; `.env.example` stripped to Supabase bootstrap only |
| `kserver/*` | Create | Self-contained Render/Vercel control panel (`app.py`, `api/index.py`, `config.py`, `db.py`, `discord_rest.py`, `fonts.py`, `templates/`, `static/`, `vercel.json`, `render.yaml`, `requirements.txt`, `.env.example`, `README.md`) |
| `tests/test_config_loader.py`, `tests/test_tables_and_db.py`, `tests/test_remote_tasks.py`, `tests/test_seed_k_config.py`, `tests/test_kserver_app.py` | Create | Unit test suite covering all new modules and routes |

---

### Task 1: Canonical `k_<name>` Table Registry (`src/db/tables.py`) and Config Loader (`src/config.py`)

**Files:**
- Create: `src/db/tables.py`
- Modify: `src/config.py:1-41`
- Test: `tests/test_config_loader.py`

**Covers:** Acceptance criteria 1, 2, 3, and Review Focus 1.

**Interfaces:**
- Produces: `TABLES: dict[str, str]`, `table_name(logical: str) -> str` in `src/db/tables.py`
- Produces: `MANAGED_KEYS`, `get(key, default=None)`, `get_supabase_client()`, `reload_config()`, `validate_config(mode: str = "bot")` in `src/config.py`

- [ ] **Step 1: Write the failing test (`tests/test_config_loader.py`)**
  Test `TABLES` mapping (`k_config`, `k_bot_tasks`, and all 20 `k_` tables), `env > k_config > default` precedence, placeholder ignoring (`your_discord_bot_token_here`), `SUPABASE_SECRET_KEY` alias fallback, `BYPASS_DISCORD` forced `False` on `VERCEL`/`RENDER`, and `validate_config("bot"|"web"|"all")` failures when keys missing.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_config_loader.py -v`
  Expected: FAIL (`ModuleNotFoundError: No module named 'src.db.tables'` / missing `reload_config`).
- [ ] **Step 3: Implement `src/db/tables.py` and `src/config.py`**
  Define `TABLES` and `table_name(name)` in `src/db/tables.py`; rewrite `src/config.py` to support lazy Supabase bootstrap (`SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_SECRET_KEY`), `k_config` loading with `env > k_config > default`, placeholder detection, `validate_config(mode)`, and `BYPASS_DISCORD` host-guard.
- [ ] **Step 4: Run it and confirm it passes**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_config_loader.py -v`
  Expected: PASS (all tests in `tests/test_config_loader.py` ok, exit code 0).

---

### Task 2: Route All `src/` Database Calls Through `TABLES` (`k_<name>`)

**Files:**
- Modify: `src/db/client.py:1-827`
- Modify: `src/bot/cogs/custom_commands.py:25-65`
- Modify: `src/bot/cogs/giveaways.py:25-525`
- Modify: `src/bot/cogs/temp_vc.py:120-321`
- Test: `tests/test_tables_and_db.py`

**Covers:** Acceptance criteria 4, 8, and Review Focus 3.

**Interfaces:**
- Consumes: `TABLES`, `table_name` from `src/db/tables.py`; `get_supabase_client` from `src/config.py`
- Produces: `db_client.table(logical_name)` helper and lazy `supabase` proxy on `src.db.client`

- [ ] **Step 1: Write the failing test (`tests/test_tables_and_db.py`)**
  Test that `db_client.table("guild_settings")` queries `"k_guild_settings"`, `get_user_playlists` uses embedded select `f"*, {TABLES['music_playlist_tracks']}(*)"`, `get_inventory` uses `f"quantity, {TABLES['economy_shop']}(*)"`, and AST/regex scan of `src/` finds zero unprefixed literal `.table("...")` / `.from_("...")` calls.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_tables_and_db.py -v`
  Expected: FAIL (`AttributeError: module 'src.db.client' has no attribute 'table'` and unprefixed table strings found).
- [ ] **Step 3: Update `src/db/client.py`, `custom_commands.py`, `giveaways.py`, `temp_vc.py`**
  Add lazy `supabase` proxy + `table(name)` wrapper in `src/db/client.py`; update all `.table(...)` and join `.select(...)` calls in `client.py` and the 3 cogs to use `db_client.table(...)` / `TABLES[...]`.
- [ ] **Step 4: Run tests and existing bot tests**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_tables_and_db.py test_k4_defence.py test_developer.py -v`
  Expected: PASS (all tests ok, including without dummy env needed if lazy client works cleanly).

---

### Task 3: Route Legacy `src/web/` & `main.py` (`--mode bot|all`) + `k_config` Compatibility

**Files:**
- Modify: `main.py:1-170`
- Modify: `src/web/flask_app.py` (config/env calls, `from_("...")` -> `TABLES[...]`, signed cookie helper)
- Modify: `src/web/server.py` (config/env calls)
- Modify: `src/bot/engine.py` (register `RemoteTasksCog`, config calls)

**Covers:** Acceptance criteria 1, 2, 4.

**Interfaces:**
- Consumes: `config.validate_config(mode)`, `TABLES`
- Produces: `main.py --mode bot|all` (`RUN_MODE` env var, default `"bot"`)

- [ ] **Step 1: Write the failing test**
  Add test in `tests/test_config_loader.py` verifying `main.parse_args(["--mode", "bot"])` defaults to `"bot"`, accepts `"all"`, rejects invalid modes, and `src/web/` scan finds zero unprefixed `.from_("...")` calls.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_config_loader.py tests/test_tables_and_db.py -v`
  Expected: FAIL (`main` has no `parse_args` / `flask_app.py` still has unprefixed `.from_(...)`).
- [ ] **Step 3: Update `main.py`, `src/web/flask_app.py`, `src/web/server.py`, `src/bot/engine.py`**
  Add `parse_args` + `validate_config(mode)` in `main.py`; replace all `os.getenv` config keys and unprefixed `.from_("...")` calls in `flask_app.py` and `server.py` with `config` and `TABLES[...]`.
- [ ] **Step 4: Run tests**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_config_loader.py tests/test_tables_and_db.py -v`
  Expected: PASS.

---

### Task 4: Wispbyte Remote Task Poller (`RemoteTasksCog`), Bot Heartbeat, and Pending Giveaway Polling

**Files:**
- Create: `src/bot/cogs/remote_tasks.py`
- Modify: `src/bot/cogs/giveaways.py` (add 20s pending giveaway polling loop with in-flight guard)
- Modify: `src/bot/engine.py` (already loads all `src/bot/cogs/*.py` dynamically — verify load)
- Test: `tests/test_remote_tasks.py`

**Covers:** Review Focus 5 (`k_bot_tasks` status transitions including `"error"`).

**Interfaces:**
- Consumes: `db_client.table("bot_tasks")`, `db_client.table("awake_telemetry")`, `db_client.table("giveaways")`
- Produces: `RemoteTasksCog` handling `server_bulkpermissions`, `server_font_apply`, `server_apply_layout`, `server_template_apply`, `stats_refresh_all`, `create_mute_role`, and `bot://wispbyte` heartbeat.

- [ ] **Step 1: Write the failing test (`tests/test_remote_tasks.py`)**
  Test processing a pending `k_bot_tasks` task (`running` -> `completed` with progress/total), handling a failing/missing guild (`status="error"`, matching `templates/server.html`), publishing `bot://wispbyte` heartbeat, and `GiveawaysCog` avoiding duplicate launches for an already-tracked `pending` giveaway ID.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_remote_tasks.py -v`
  Expected: FAIL (`ModuleNotFoundError: No module named 'src.bot.cogs.remote_tasks'`).
- [ ] **Step 3: Implement `src/bot/cogs/remote_tasks.py` and update `src/bot/cogs/giveaways.py`**
  Implement task dispatcher + progress updater (`k_bot_tasks`) + heartbeat (`k_awake_telemetry`) and 20s pending giveaway check in `GiveawaysCog`.
- [ ] **Step 4: Run it and confirm it passes**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_remote_tasks.py -v`
  Expected: PASS.

---

### Task 5: SQL Schemas (`supabase_master.sql`, `supabase_migrate_k_prefix.sql`), `scripts/seed_k_config.py`, and `.env.example`

**Files:**
- Modify: `supabase_master.sql`
- Create: `supabase_migrate_k_prefix.sql`
- Create: `scripts/seed_k_config.py`
- Modify: `.env.example`, `.env`
- Test: `tests/test_seed_k_config.py`

**Covers:** Acceptance criteria 1, 5, 7.

- [ ] **Step 1: Write the failing test (`tests/test_seed_k_config.py`)**
  Test `seed_k_config.py` parsing (`--set KEY=VAL`, `--from-env`), ignoring placeholder values (`your_*_here`), marking secret keys (`is_secret=True`), masking secrets in `--list`, and verifying `supabase_master.sql` defines `k_config` (with `ENABLE ROW LEVEL SECURITY`), `k_bot_tasks`, `k-uploads` storage bucket, and all 20 `k_<name>` tables.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_seed_k_config.py -v`
  Expected: FAIL (`ModuleNotFoundError` / missing `k_config` in SQL).
- [ ] **Step 3: Implement SQL files, `scripts/seed_k_config.py`, and update `.env.example` / `.env`**
  Write complete `supabase_master.sql`, `supabase_migrate_k_prefix.sql`, and `scripts/seed_k_config.py`; simplify `.env.example` (and update untracked `.env` keeping placeholder Supabase lines only).
- [ ] **Step 4: Run it and confirm it passes**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_seed_k_config.py -v`
  Expected: PASS.

---

### Task 6: Standalone `kserver/` Control Panel (Render + Vercel Ready)

**Files:**
- Create: `kserver/config.py`, `kserver/db.py`, `kserver/discord_rest.py`, `kserver/fonts.py`, `kserver/app.py`, `kserver/api/index.py`
- Create: `kserver/vercel.json`, `kserver/render.yaml`, `kserver/requirements.txt`, `kserver/.env.example`, `kserver/README.md`
- Copy: `templates/` -> `kserver/templates/`, `static/` -> `kserver/static/`
- Test: `tests/test_kserver_app.py`

**Covers:** Acceptance criteria 1, 2, 4, 6, and Review Focus 2, 4, 5.

**Interfaces:**
- Consumes: Supabase (`k_config`, `k_bot_tasks`, 20 `k_<name>` tables, `k-uploads` Storage) and Discord REST API v10.
- Produces: WSGI `app` in `kserver/app.py` and `kserver/api/index.py`.

- [ ] **Step 1: Write the failing test (`tests/test_kserver_app.py`)**
  Test importing `kserver.api.index` under `VERCEL=1` (no `src.*` or `discord` imported, no background thread started), `/health` returning `200`, signed `session` cookie rejection on forged JSON cookies (`verify_session` returns `False` / `/api/guild/...` returns `401`), `/api/guild/<id>/channels` returning Discord REST channels, `/api/upload-image` calling Supabase Storage, `/api/guild/<id>/server-action` queueing `server_font_apply` into `k_bot_tasks`, and `/api/guild/<id>/task-progress/<id>` reading from `k_bot_tasks`.
- [ ] **Step 2: Run it and confirm it fails**
  Run: `.\.venv\Scripts\python.exe -m unittest tests/test_kserver_app.py -v`
  Expected: FAIL (`ModuleNotFoundError: No module named 'kserver'`).
- [ ] **Step 3: Build standalone `kserver/`**
  Copy `templates/` and `static/` into `kserver/`; write `kserver/config.py`, `kserver/db.py`, `kserver/discord_rest.py`, `kserver/fonts.py`, `kserver/app.py`, `kserver/api/index.py`, `kserver/vercel.json`, `kserver/render.yaml`, `kserver/requirements.txt`, `kserver/.env.example`, and `kserver/README.md`.
- [ ] **Step 4: Run full test suite & compilation check**
  Run: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` and `.\.venv\Scripts\python.exe -m unittest test_k4_defence.py test_developer.py -v` and `.\.venv\Scripts\python.exe -m compileall -q main.py src kserver`
  Expected: PASS (all tests ok, 0 compilation errors).

---

### Task 7: Final Code Review, Documentation Update, and Completion Gate

**Files:**
- Modify: `README.md` (document minimal `.env`, `k_config`, `k_<name>`, Wispbyte bot vs `kserver/` Render/Vercel deployment)
- Review: whole diff via `code-reviewer` subagent (`godmode:inline-execution` final review)

- [ ] **Step 1: Update root `README.md`** with accurate Wispbyte + Render/Vercel + `k_config` setup docs.
- [ ] **Step 2: Run whole-suite verification** (`tests/`, `test_k4_defence.py`, `test_developer.py`, `compileall`, `scripts/seed_k_config.py --help`).
- [ ] **Step 3: Dispatch `code-reviewer` subagent** on the changes, resolve any Critical/Important findings with test-first fixes, and re-run the entire suite.

# `kserver/` — Standalone Kaizo Control Panel

Self-contained Flask web control panel deployable independently to **Vercel** or **Render**, sharing Supabase (`k_config` + `k_<name>` tables) with the Discord bot running on **Wispbyte**.

## Required Host Environment Variables
Only two environment variables are required on Render or Vercel:
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_SECRET_KEY`)

All Discord & Flask secrets (`DISCORD_BOT_TOKEN`, `DISCORD_APP_ID`, `DISCORD_CLIENT_SECRET`, `FLASK_SECRET_KEY`, `HOST_URL`, `DISCORD_REDIRECT_URI`, `DEVELOPER_ID`) are loaded from the `k_config` table in Supabase (`env > k_config > default`).

## Deploy to Vercel
1. Create a new Vercel project importing this repository.
2. Set **Root Directory** to `kserver`.
3. Add `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in Project Settings -> Environment Variables.
4. Set `HOST_URL` (e.g., `https://your-panel.vercel.app`) and `DISCORD_REDIRECT_URI` (e.g., `https://your-panel.vercel.app/callback`) in `k_config` via `python scripts/seed_k_config.py`.

## Deploy to Render
1. Create a new Render Web Service (or use `kserver/render.yaml`) with **Root Directory** set to `kserver`.
2. Build command: `pip install -r requirements.txt`
3. Start command: `gunicorn app:app --bind 0.0.0.0:$PORT`
4. Add `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in Render Environment Variables.

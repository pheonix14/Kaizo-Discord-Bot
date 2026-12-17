# Kaizo Discord Bot

An advanced, high-performance, modular Discord bot and synchronized web control dashboard built for modern communities. Designed with an ultra-clean, emoji-free interface, high-throughput moderation, and enterprise-grade security.

Developed and maintained with credits to **pheonix14**. Fully open source under the MIT License.

---

## Highlights

- Clean Zero-Emoji Architecture: Polished, professional text and ASCII styling across all embeds, logs, and dashboard views.
- Modular Cogs System: Dynamic command loading, enabling selective feature deployment.
- High-Performance Moderation & AutoMod: Anti-raid, anti-spam, invite filters, and real-time defense.
- Server Builder Studio: Automatic channel, role, category, and permission structure templates.
- Rich Interactive Dashboard: Responsive Flask/Jinja2 management panel for guild settings and analytics.
- Cloud Database: Supabase PostgreSQL integration with real-time state synchronization.
- Music & Audio Engine: Voice channel streaming powered by yt-dlp and PyNaCl.
- Complete Utility Suite: Giveaways, tickets, economy, leveling, reaction roles, and temporary voice channels.

---

## Repository Structure

```text
Kaizo-Discord-Bot/
|-- src/
|   |-- bot/
|   |   |-- cogs/             # Modular feature cogs (moderation, tickets, etc.)
|   |   |-- admin_commands.py # Bot owner & developer utilities
|   |   |-- anti_nuke.py      # Guild security protection
|   |   |-- builder.py        # Server setup engine
|   |   |-- engine.py         # Discord client lifecycle
|   |-- db/
|   |   |-- client.py         # Supabase connection client
|   |-- web/
|   |   |-- flask_app.py      # Web dashboard backend
|   |   |-- server.py         # Dashboard server runners
|   |-- config.py             # Configuration loader
|-- templates/                # Dashboard HTML templates
|-- static/                   # Dashboard styles and scripts
|-- main.py                   # Main unified launcher
|-- bot.py                    # Standalone bot launcher
|-- requirements.txt          # Python dependencies
|-- pyproject.toml            # Project configuration
|-- .env.example              # Environment variables template
|-- LICENSE                   # MIT License
```

---

## Getting Started

### 1. Prerequisites
- Python 3.11 or higher
- Discord Developer Bot Application & Token
- Supabase Project (Database URL and API Keys)

### 2. Clone the Repository
```bash
git clone https://github.com/pheonix14/Kaizo-Discord-Bot.git
cd Kaizo-Discord-Bot
```

### 3. Install Dependencies
```bash
pip install -r requirements.txt
```

### 4. Supabase Database Setup & Minimal `.env`
1. Run [supabase_master.sql](supabase_master.sql) in your Supabase SQL Editor (or run [supabase_migrate_k_prefix.sql](supabase_migrate_k_prefix.sql) first if upgrading an existing unprefixed database). All tables use the `k_` prefix (`k_config`, `k_bot_tasks`, `k_guild_settings`, etc.).
2. Copy the example environment template:
   ```bash
   cp .env.example .env
   ```
   Fill in **only** your Supabase credentials in `.env`:
   ```env
   SUPABASE_URL=your_supabase_url
   SUPABASE_SERVICE_ROLE_KEY=your_supabase_service_role_key
   ```
3. Seed Discord & dashboard secrets into `k_config` (stored in Supabase with RLS enabled):
   ```bash
   python scripts/seed_k_config.py --set DISCORD_BOT_TOKEN=... --set DISCORD_APP_ID=... --set DISCORD_CLIENT_SECRET=... --set FLASK_SECRET_KEY=... --set HOST_URL=https://your-panel.vercel.app --set DEVELOPER_ID=...
   ```

### 5. Run Locally or Deploy (`Wispbyte` Bot + `kserver/` Control Panel)
- **Local Windows one-command launchers (auto-uses `.venv`):**
  ```powershell
  .\run_bot.bat                 # Start the Discord bot
  .\run_kserver.bat             # Start kserver control panel on http://127.0.0.1:8000
  .\run_kserver.bat --bypass    # Local UI preview without Discord OAuth login
  ```
- **Bot only (Wispbyte / default):**
  ```bash
  python main.py
  ```
- **Standalone Web Control Panel (`kserver/` locally, or deploy on Render / Vercel):**
  ```bash
  python kserver/app.py         # Or pass --bypass locally for UI preview
  ```
  For cloud hosting, deploy the `kserver/` folder (set Root Directory to `kserver`) with only `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in environment variables. See [kserver/README.md](kserver/README.md).
- **Combined local mode (legacy):**
  ```bash
  python main.py --mode all
  ```

---

## Modules and Capabilities

| Category | Description |
|---|---|
| Moderation | Ban, kick, mute, warn, purge, slowmode, and audit logging |
| AutoMod | Automatic link filtering, caps limits, spam shields, and mention limits |
| Defense | K4 anti-nuke, anti-raid, and permission change interceptors |
| Server Builder | One-click server restructuring and category generation |
| Tickets | Interactive button-based support ticket lifecycle |
| Giveaways | UTC/Local synced multi-winner giveaway scheduler |
| Leveling & Economy | Member activity tracking, leveling formulas, and custom transactions |
| Temp Voice | Automatic dynamic private voice room creation and deletion |
| Dashboard | Real-time web panel for server owners and administrators |

---

## Credits & Author

- **Author**: [pheonix14](https://github.com/pheonix14)
- **Project**: Kaizo Discord Bot

---

## License

This project is licensed under the **MIT License**. See the [LICENSE](LICENSE) file for details.

# src/web/flask_app.py
"""Flask backend for Kaizer K5 Discord bot dashboard.
Implements OAuth2 flow, session handling, and Supabase integration for
storing guild settings, shortcuts, and logs.
"""

import hashlib
import logging
import os
import json
import secrets
import time
import urllib.parse
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

TASK_PROGRESS = {}
SESSION_MAX_AGE = 30 * 24 * 3600
ALLOWED_COMMAND_CONFIG_FIELDS = {"enabled", "permission_level", "cooldown", "allowed_channels", "allowed_roles"}
_ADMIN_GUILDS_CACHE: Dict[str, Tuple[float, set]] = {}

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    make_response,
    jsonify,
    session,
)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from src import config
from src.db import client as db_client

# ---------------------------------------------------------------------------
# Configuration & Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("kaizo_bot.flask_app")

# ---------------------------------------------------------------------------
# Flask App Setup
# ---------------------------------------------------------------------------

from pathlib import Path
from werkzeug.middleware.proxy_fix import ProxyFix
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
app = Flask(
    __name__,
    template_folder=str(PROJECT_ROOT / "templates"),
    static_folder=str(PROJECT_ROOT / "static")
)
# Trust Render's reverse-proxy headers so Flask sees the correct https:// scheme
# x_for=1, x_proto=1, x_host=1 matches a single-hop proxy (Render's load balancer)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Use a stable, explicitly-set secret key – never fall back to a random value
# on cloud runtimes where unsigned/ephemeral keys break security and fail closed.
_IS_CLOUD_RUNTIME = bool(os.getenv("VERCEL") or os.getenv("RENDER"))
app.secret_key = config.FLASK_SECRET_KEY
if not app.secret_key:
    if _IS_CLOUD_RUNTIME:
        logger.error("FLASK_SECRET_KEY is not set in k_config/env on cloud runtime!")
    else:
        logger.warning(
            "FLASK_SECRET_KEY is not set in k_config/env! "
            "Sessions will break on every restart until configured."
        )
        app.secret_key = secrets.token_hex(32)


def _get_serializer() -> Optional[URLSafeTimedSerializer]:
    secret = config.FLASK_SECRET_KEY
    if not secret:
        if _IS_CLOUD_RUNTIME:
            return None
        secret = app.secret_key
    if not secret:
        return None
    return URLSafeTimedSerializer(secret, salt="kaizo-flask-session")


def sign_session(payload: Dict[str, Any]) -> str:
    ser = _get_serializer()
    if ser is None:
        raise RuntimeError("FLASK_SECRET_KEY is not configured; cannot sign session.")
    return ser.dumps(payload)


def unsign_session(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    ser = _get_serializer()
    if ser is None:
        return None
    try:
        data = ser.loads(token, max_age=SESSION_MAX_AGE)
        return data if isinstance(data, dict) else None
    except (BadSignature, SignatureExpired):
        return None


def _is_https_request() -> bool:
    return request.scheme == "https" or (config.HOST_URL or "").startswith("https")


def _set_cookie_flags(resp, name: str, value: str) -> None:
    is_https = _is_https_request()
    resp.set_cookie(
        name,
        value,
        httponly=True,
        samesite="None" if is_https else "Lax",
        secure=is_https,
    )

# Register template helper for Discord invite URL
@app.context_processor
def inject_globals():
    def get_invite_url(req=None):
        client_id = config.DISCORD_APP_ID or "1507250208495505478"
        return f"https://discord.com/oauth2/authorize?client_id={client_id}&permissions=8&scope=bot%20applications.commands"
    return dict(get_invite_url=get_invite_url)

# ---------------------------------------------------------------------------
# Supabase client
# ---------------------------------------------------------------------------

supabase = db_client.supabase

import datetime

# ---------------------------------------------------------------------------
# Telemetry Heartbeat / Uptime Globals & Helpers
# ---------------------------------------------------------------------------
START_TIME = time.time()
TELEMETRY_FILE = str(PROJECT_ROOT / "awake_telemetry.json")

def load_telemetry():
    """Load telemetry data from local JSON file. Fallback to empty dict."""
    if os.path.exists(TELEMETRY_FILE):
        try:
            with open(TELEMETRY_FILE, "r") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to read local telemetry file: {e}")
    
    # Try fetching from Supabase
    try:
        resp = db_client.table("awake_telemetry").select("*").execute()
        if resp.data:
            data = {}
            for row in resp.data:
                data[row["node_url"]] = {
                    "node_url": row["node_url"],
                    "label": row.get("label") or "",
                    "last_seen": row.get("last_seen"),
                    "ping_count": row.get("ping_count", 0),
                    "peers": row.get("peers") or [],
                    "is_active": row.get("is_active", True)
                }
            # Cache locally
            with open(TELEMETRY_FILE, "w") as f:
                json.dump(data, f, indent=2)
            return data
    except Exception as e:
        logger.warning(f"Could not load telemetry from Supabase: {e}")
    
    return {}

def save_telemetry(data):
    """Write telemetry data to local JSON file and attempt sync to Supabase."""
    try:
        with open(TELEMETRY_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        logger.error(f"Failed to write local telemetry file: {e}")
        
    try:
        for node_url, info in data.items():
            db_payload = {
                "node_url": node_url,
                "label": info.get("label", ""),
                "last_seen": info.get("last_seen"),
                "ping_count": info.get("ping_count", 0),
                "peers": info.get("peers", []),
                "is_active": info.get("is_active", True)
            }
            db_client.table("awake_telemetry").upsert(db_payload).execute()
    except Exception as e:
        logger.warning(f"Failed to sync telemetry to Supabase: {e}")

def register_awake_heartbeat(node_url, peers_raw):
    """Record an inbound heartbeat and update peer lists."""
    if not node_url:
        return
    
    node_url = node_url.strip().rstrip("/")
    if not node_url.startswith("http"):
        node_url = "https://" + node_url
        
    inbound_peers = []
    if peers_raw:
        try:
            for p in peers_raw.split(","):
                p = p.strip().rstrip("/")
                if p:
                    if not p.startswith("http"):
                        p = "https://" + p
                    inbound_peers.append(p)
        except Exception as e:
            logger.error(f"Error parsing peers header: {e}")
            
    registry = load_telemetry()
    now_iso = datetime.datetime.utcnow().isoformat() + "Z"
    
    if node_url in registry:
        registry[node_url]["last_seen"] = now_iso
        registry[node_url]["ping_count"] = registry[node_url].get("ping_count", 0) + 1
        current_peers = set(registry[node_url].get("peers", []))
        current_peers.update(inbound_peers)
        registry[node_url]["peers"] = list(current_peers)
        registry[node_url]["is_active"] = True
    else:
        registry[node_url] = {
            "node_url": node_url,
            "label": "PEER NODE",
            "last_seen": now_iso,
            "ping_count": 1,
            "peers": inbound_peers,
            "is_active": True
        }
        
    for peer in inbound_peers:
        if peer not in registry:
            registry[peer] = {
                "node_url": peer,
                "label": "DISCOVERED PEER",
                "last_seen": None,
                "ping_count": 0,
                "peers": [],
                "is_active": True
            }
            
    save_telemetry(registry)

# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def get_redirect_uri() -> str:
    """Build the OAuth2 callback redirect URL.

    Priority:
    1. DISCORD_REDIRECT_URI env var (explicit override, e.g. for Render)
    2. HOST_URL env var + /callback  (set HOST_URL=https://kaizer-k5.onrender.com on Render)
    3. Dynamically from request – only reliable on local HTTP, NOT behind a reverse proxy.
    """
    env_redirect = config.DISCORD_REDIRECT_URI
    if env_redirect:
        return env_redirect.rstrip("/")
    host_url = config.HOST_URL
    if host_url:
        return host_url.rstrip("/") + "/callback"
    # Last-resort: derive from the request (only works correctly on local dev)
    scheme = request.scheme  # Will be 'https' if ProxyFix is working
    host = request.host
    return f"{scheme}://{host}/callback"

def verify_session() -> bool:
    """Validate the signed session cookie."""
    if getattr(config, "BYPASS_DISCORD", False):
        return True
    payload = unsign_session(request.cookies.get("session"))
    if not payload:
        return False
    expires = payload.get("expires")
    if not expires or time.time() > float(expires):
        return False
    return True


def _session_data() -> Dict[str, Any]:
    return unsign_session(request.cookies.get("session")) or {}


def _get_discord_token() -> Optional[str]:
    if getattr(config, "BYPASS_DISCORD", False):
        return "bypass_token_mock_val"
    raw = request.cookies.get("discord_token")
    if not raw:
        return None
    token_data = unsign_session(raw)
    if not isinstance(token_data, dict) or not token_data.get("token"):
        return None
    session_user = str(_session_data().get("user_id") or "")
    token_user = str(token_data.get("user_id") or "")
    if session_user and token_user and session_user != token_user:
        return None
    return str(token_data["token"])


def authorize_guild(guild_id: str) -> bool:
    """Verify signed session user has Manage Server (0x20) or Administrator (0x8) in `guild_id`."""
    if getattr(config, "BYPASS_DISCORD", False):
        return True
    if not verify_session():
        return False
    session_data = _session_data()
    gid = str(guild_id)
    admin_guilds = session_data.get("admin_guilds")
    if isinstance(admin_guilds, list):
        if gid in {str(g) for g in admin_guilds}:
            return True
        if not session_data.get("admin_guilds_truncated"):
            return False

    token = _get_discord_token()
    if not token:
        return False
    cache_key = f"{session_data.get('user_id', '')}:{hashlib.sha256(token.encode()).hexdigest()[:16]}"
    cached = _ADMIN_GUILDS_CACHE.get(cache_key)
    if cached and time.monotonic() < cached[0]:
        return gid in cached[1]
    try:
        guilds = get_user_guilds(token)
    except Exception as exc:
        logger.warning(f"Failed verifying guild permissions for {gid}: {exc}")
        return False
    allowed = {
        str(g["id"])
        for g in guilds
        if (int(g.get("permissions", 0)) & 0x20) == 0x20 or (int(g.get("permissions", 0)) & 0x8) == 0x8
    }
    _ADMIN_GUILDS_CACHE[cache_key] = (time.monotonic() + 60.0, allowed)
    return gid in allowed


def _require_guild_access(guild_id: str, include_success: bool = False):
    if not verify_session():
        payload = {"success": False, "error": "unauthorized"} if include_success else {"error": "unauthorized"}
        return jsonify(payload), 401
    if not authorize_guild(guild_id):
        payload = {"success": False, "error": "forbidden"} if include_success else {"error": "forbidden"}
        return jsonify(payload), 403
    return None

def get_user_info(token: str) -> dict:
    """Fetch Discord user information using the provided OAuth token."""
    from src import config
    if getattr(config, 'BYPASS_DISCORD', False):
        return {
            "id": "123456789012345678",
            "username": "BypassUser",
            "discriminator": "0000",
            "avatar": None
        }
    import requests
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get("https://discord.com/api/users/@me", headers=headers)
    resp.raise_for_status()
    return resp.json()

def get_user_guilds(token: str) -> list:
    """Fetch guilds the user belongs to (requires the `guilds` scope)."""
    from src import config
    if getattr(config, 'BYPASS_DISCORD', False):
        from src.bot.engine import bot
        guilds = []
        if bot and bot.is_ready():
            for g in bot.guilds:
                guilds.append({
                    "id": str(g.id),
                    "name": g.name,
                    "icon": g.icon.key if (g.icon and hasattr(g.icon, 'key')) else None,
                    "permissions": "8"
                })
        if not guilds:
            try:
                db_resp = db_client.table("guild_settings").select("guild_id").execute()
                if db_resp.data:
                    for item in db_resp.data:
                        gid = item.get("guild_id")
                        guilds.append({
                            "id": str(gid),
                            "name": f"Kaizer Server {gid}",
                            "icon": None,
                            "permissions": "8"
                        })
            except Exception:
                pass
        if not guilds:
            guilds.append({
                "id": "123456789012345678",
                "name": "Kaizer Mock Guild",
                "icon": None,
                "permissions": "8"
            })
        return guilds
    import requests
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get("https://discord.com/api/users/@me/guilds", headers=headers)
    resp.raise_for_status()
    return resp.json()

def get_session_guild_context():
    """Retrieve authorized guild_id and guild_name from signed session cookie if present."""
    session_data = _session_data()
    guild_id = session_data.get("guild_id")
    if guild_id and not authorize_guild(str(guild_id)):
        return None, None
    guild_name = None
    if guild_id:
        from src.bot.engine import bot
        if bot and bot.is_ready():
            guild = bot.get_guild(int(guild_id))
            if guild:
                guild_name = guild.name
    return guild_id, guild_name

# ---------------------------------------------------------------------------
# Routes – UI Pages
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    user = None
    if verify_session():
        token = _get_discord_token()
        if token:
            try:
                user = get_user_info(token)
            except Exception as e:
                logger.warning(f"Failed to get user info: {e}")
                user = None
    return render_template("index.html", user=user)

@app.route("/login")
def login():
    if getattr(config, 'BYPASS_DISCORD', False):
        resp = make_response(redirect("/dashboard?login=success"))
        _set_cookie_flags(
            resp,
            "session",
            sign_session({"expires": time.time() + SESSION_MAX_AGE, "user_id": "123456789012345678"}),
        )
        _set_cookie_flags(
            resp,
            "discord_token",
            sign_session({"token": "bypass_token_mock_val", "user_id": "123456789012345678"}),
        )
        logger.info("Bypassed Discord OAuth: logged in user BypassUser immediately.")
        return resp

    if not config.DISCORD_APP_ID or not config.DISCORD_CLIENT_SECRET or not _get_serializer():
        return "Dashboard OAuth/session secrets are missing from k_config.", 500

    state = secrets.token_urlsafe(16)
    params = {
        "client_id": config.DISCORD_APP_ID,
        "redirect_uri": get_redirect_uri(),
        "response_type": "code",
        "scope": "identify guilds",
        "state": state,
    }
    url = f"https://discord.com/api/oauth2/authorize?{urlencode(params)}"
    resp = make_response(redirect(url))
    _set_cookie_flags(resp, "oauth_state", sign_session({"state": state, "expires": time.time() + 600}))
    return resp

@app.route("/callback")
def callback():
    error = request.args.get("error")
    if error:
        return f"OAuth error: {error}", 400
    code = request.args.get("code")
    if not code:
        return "Missing OAuth code", 400
    state = request.args.get("state")
    stored = request.cookies.get("oauth_state")
    if not stored:
        return "Missing OAuth state cookie", 400
    payload = unsign_session(stored)
    if not payload:
        return "Invalid state cookie", 400
    expires = payload.get("expires")
    if not expires or time.time() > float(expires):
        return "OAuth state expired", 400
    if payload.get("state") != state:
        return "State mismatch", 400
    # Exchange code for token
    import requests
    client_secret = config.DISCORD_CLIENT_SECRET
    redirect_uri = get_redirect_uri()
    logger.info(f"[OAuth callback] Using redirect_uri: {redirect_uri}")

    data = {
        "client_id": config.DISCORD_APP_ID,
        "client_secret": client_secret,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    token_resp = requests.post("https://discord.com/api/oauth2/token", data=data, headers=headers)
    try:
        token_resp.raise_for_status()
    except requests.exceptions.HTTPError:
        logger.error(f"Failed to exchange token. Discord response: {token_resp.text}")
        return f"Discord API Error: {token_resp.text}", 400
    token_json = token_resp.json()
    access_token = token_json["access_token"]
    user_id = ""
    admin_guilds = None
    admin_guilds_truncated = False
    try:
        user_data = get_user_info(access_token)
        user_id = str(user_data.get("id") or "")
        logger.info(f"User {user_data.get('username')} (ID: {user_id}) successfully authorized and logged into the dashboard.")
        guilds = get_user_guilds(access_token)
        all_admin = [
            str(g["id"])
            for g in guilds
            if (int(g.get("permissions", 0)) & 0x20) == 0x20 or (int(g.get("permissions", 0)) & 0x8) == 0x8
        ]
        if len(all_admin) > 150:
            admin_guilds = all_admin[:150]
            admin_guilds_truncated = True
        else:
            admin_guilds = all_admin
    except Exception as exc:
        logger.warning(f"Authorized user, but failed fetching user/guilds metadata: {exc}")

    session_payload: Dict[str, Any] = {
        "expires": time.time() + SESSION_MAX_AGE,
        "user_id": user_id,
    }
    if admin_guilds is not None:
        session_payload["admin_guilds"] = admin_guilds
        if admin_guilds_truncated:
            session_payload["admin_guilds_truncated"] = True

    resp = make_response(redirect("/dashboard?login=success"))
    _set_cookie_flags(resp, "session", sign_session(session_payload))
    _set_cookie_flags(resp, "discord_token", sign_session({"token": access_token, "user_id": user_id}))
    return resp

@app.route("/logout")
def logout():
    resp = make_response(redirect("/"))
    is_https = request.scheme == "https" or (config.HOST_URL or "").startswith("https")
    for cookie in ["session", "discord_token", "oauth_state"]:
        # Must specify same SameSite/Secure attributes used when setting the cookie
        resp.delete_cookie(
            cookie,
            samesite="None" if is_https else "Lax",
            secure=is_https,
        )
    return resp

@app.route("/dashboard")
def dashboard():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
        guilds = get_user_guilds(token)
        from src.bot.engine import bot
        filtered_guilds = []
        for g in guilds:
            perms = int(g.get("permissions", 0))
            is_admin = (perms & 0x20) == 0x20 or (perms & 0x8) == 0x8
            if is_admin:
                bot_in_guild = False
                if bot and bot.is_ready():
                    bot_in_guild = bot.get_guild(int(g["id"])) is not None
                g["bot_in_guild"] = bot_in_guild
                filtered_guilds.append(g)
        user["guilds"] = filtered_guilds
    except Exception as e:
        logger.error(f"Failed to fetch user or guilds for dashboard: {e}")
        return redirect("/login")
    
    # Remove guild_id from signed session since we are in general view
    session_data = dict(_session_data())
    if "guild_id" in session_data:
        del session_data["guild_id"]
        resp = make_response(render_template("dashboard.html", user=user))
        _set_cookie_flags(resp, "session", sign_session(session_data))
        return resp
    return render_template("dashboard.html", user=user)

@app.route("/dashboard/<guild_id>")
def server_dashboard(guild_id):
    if not verify_session():
        return redirect("/login")
    if not authorize_guild(guild_id):
        return "Forbidden: missing guild permissions", 403
    token = _get_discord_token()
    try:
        user = get_user_info(token)
    except Exception as e:
        logger.error(f"Failed to fetch user for server dashboard: {e}")
        return redirect("/login")
    
    session_data = dict(_session_data() or {"expires": time.time() + SESSION_MAX_AGE})
    session_data["guild_id"] = str(guild_id)
    
    from src.bot.admin_utils import is_developer
    is_dev = is_developer(user.get("id"))
    resp = make_response(render_template("server.html", user=user, guild_id=guild_id, is_developer=is_dev))
    _set_cookie_flags(resp, "session", sign_session(session_data))
    return resp

@app.route("/logs")
def logs_page():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
    except Exception:
        return redirect("/login")
    
    guild_id, guild_name = get_session_guild_context()
    return render_template("logs.html", user=user, guild_id=guild_id, guild_name=guild_name)

@app.route("/help")
def help_page():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
    except Exception:
        return redirect("/login")
    
    from src.bot.admin_utils import is_developer
    is_dev = is_developer(user.get("id"))
    
    guild_id, guild_name = get_session_guild_context()
    
    # Dynamically retrieve prefix and commands from Bot
    from src.bot.engine import bot
    from discord.ext import commands as discord_commands
    
    guild_prefix = "k!"
    if guild_id:
        settings = db_client.get_guild_settings(guild_id)
        guild_prefix = settings.get("prefix", "k!")
        if "," in guild_prefix:
            guild_prefix = guild_prefix.split(",")[0].strip()

    prefix_commands = []
    slash_commands = []
    
    if bot:
        # 1. Prefix Commands
        cog_commands = {}
        for cmd in bot.commands:
            if cmd.hidden:
                continue
            cog_name = cmd.cog.qualified_name if cmd.cog else "General"
            if cog_name.lower() in ["developer", "jishaku"]:
                continue
                
            syntax = f"{cmd.name} {cmd.signature}".strip()
            subcommands = []
            if isinstance(cmd, discord_commands.Group):
                for sub in cmd.walk_commands():
                    subcommands.append({
                        "name": sub.qualified_name,
                        "syntax": f"{sub.qualified_name} {sub.signature}".strip(),
                        "desc": sub.help or sub.description or "No description provided."
                    })
            
            cmd_data = {
                "name": cmd.name,
                "syntax": syntax,
                "desc": cmd.help or cmd.description or "No description provided.",
                "subcommands": subcommands
            }
            cog_commands.setdefault(cog_name, []).append(cmd_data)
            
        for cog_name, cmds in cog_commands.items():
            cmds.sort(key=lambda x: x["name"])
            prefix_commands.append({
                "category": cog_name,
                "commands": cmds
            })
        prefix_commands.sort(key=lambda x: x["category"])
        
        # 2. Slash Commands
        if bot.tree:
            for cmd in bot.tree.get_commands():
                subcommands = []
                if hasattr(cmd, "commands") and cmd.commands:
                    for sub in cmd.commands:
                        if hasattr(sub, "commands") and sub.commands:
                            for subsub in sub.commands:
                                subcommands.append({
                                    "name": f"/{cmd.name} {sub.name} {subsub.name}",
                                    "desc": subsub.description or "No description provided."
                                })
                        else:
                            subcommands.append({
                                "name": f"/{cmd.name} {sub.name}",
                                "desc": sub.description or "No description provided."
                            })
                
                slash_commands.append({
                    "name": f"/{cmd.name}",
                    "desc": cmd.description or "No description provided.",
                    "subcommands": subcommands
                })
            slash_commands.sort(key=lambda x: x["name"])

    return render_template(
        "help.html",
        user=user,
        guild_id=guild_id,
        guild_name=guild_name,
        is_developer=is_dev,
        prefix_commands=prefix_commands,
        slash_commands=slash_commands,
        guild_prefix=guild_prefix
    )


# ---------------------------------------------------------------------------
# API Endpoints – JSON
# ---------------------------------------------------------------------------

@app.route("/api/me")
def api_me():
    if not verify_session():
        return jsonify({"error": "unauthorized"}), 401
    token = _get_discord_token()
    try:
        user = get_user_info(token)
        return jsonify(user)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/guild/<guild_id>/logs")
def api_guild_logs_by_id(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    try:
        resp = db_client.table("protection_logs").select("*").eq("guild_id", guild_id).order("created_at", desc=True).limit(50).execute()
        return jsonify(resp.data or [])
    except Exception as e:
        logger.error(f"Failed to fetch protection logs for guild {guild_id}: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/me/guilds")
def api_me_guilds():
    if not verify_session():
        return jsonify({"error": "unauthorized"}), 401
    token = _get_discord_token()
    try:
        guilds = get_user_guilds(token)
        from src.bot.engine import bot
        filtered_guilds = []
        for g in guilds:
            # Check if user has MANAGE_GUILD (0x20) or ADMINISTRATOR (0x8)
            # permissions is a string of bitwise integer
            perms = int(g.get("permissions", 0))
            is_admin = (perms & 0x20) == 0x20 or (perms & 0x8) == 0x8
            
            # Check if bot is in guild
            bot_in_guild = False
            if bot and bot.is_ready():
                bot_in_guild = bot.get_guild(int(g["id"])) is not None
            
            # Add to response
            g["is_admin"] = is_admin
            g["bot_in_guild"] = bot_in_guild
            if is_admin:
                filtered_guilds.append(g)
                
        return jsonify(filtered_guilds)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/guild/<guild_id>")
def api_guild(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    resp = db_client.table("guild_configs").select("*").eq("guild_id", guild_id).execute()
    return jsonify(resp.data[0] if resp.data else {})

@app.route("/api/guild/<guild_id>/commands")
def api_guild_commands(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    resp = db_client.table("command_configs").select("*").eq("guild_id", guild_id).execute()
    return jsonify(resp.data or [])

@app.route("/api/guild/<guild_id>/command/<command_name>", methods=["PATCH"])
def api_guild_command_patch(guild_id, command_name):
    err = _require_guild_access(guild_id)
    if err:
        return err
    payload = request.get_json()
    if not isinstance(payload, dict) or not payload:
        return jsonify({"error": "Missing JSON"}), 400
    filtered = {k: v for k, v in payload.items() if k in ALLOWED_COMMAND_CONFIG_FIELDS}
    if not filtered:
        return jsonify({"error": "No valid command config fields provided"}), 400
    
    try:
        resp = db_client.table("command_configs").select("*").eq("guild_id", guild_id).eq("command_name", command_name).execute()
        if resp.data:
            res = db_client.table("command_configs").update(filtered).eq("guild_id", guild_id).eq("command_name", command_name).execute()
        else:
            insert_row = {**filtered, "guild_id": guild_id, "command_name": command_name}
            res = db_client.table("command_configs").insert(insert_row).execute()
        db_client.clear_guild_cache(guild_id)
        return jsonify(res.data or []), 200
    except Exception as e:
        logger.error(f"Failed to patch command '{command_name}' for guild {guild_id}: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/guild/<guild_id>/settings", methods=["GET", "PATCH"])
def api_guild_settings(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    if request.method == "GET":
        resp = db_client.table("guild_settings").select("*").eq("guild_id", guild_id).execute()
        data = resp.data[0] if resp.data else {}
        warn_th = data.get("warn_thresholds") or {}
        if isinstance(warn_th, str):
            try:
                warn_th = json.loads(warn_th)
            except:
                warn_th = {}
        if isinstance(warn_th, dict):
            if "economy" in warn_th:
                eco = warn_th["economy"]
                if isinstance(eco, dict):
                    for k, v in eco.items():
                        data[k] = v
            if "tempvc" in warn_th:
                tvc = warn_th["tempvc"]
                if isinstance(tvc, dict):
                    for k, v in tvc.items():
                        data[k] = v
            if "music" in warn_th:
                mus = warn_th["music"]
                if isinstance(mus, dict):
                    for k, v in mus.items():
                        data[k] = v
        # Map DB columns to UI expected IDs
        data["tempvc_join_channel"] = data.get("temp_vc_lobby") or ""
        data["tempvc_category"] = data.get("temp_vc_category") or ""
        data["tempvc_name_template"] = data.get("temp_vc_name_format") or "{user}'s Channel"
        data["tempvc_default_limit"] = data.get("temp_vc_limit") or 0
        data["mod_mute_role"] = data.get("mute_role") or ""
        data["music_dj_role"] = data.get("dj_role") or ""
        data["stats_interval_val"] = data.get("counter_refresh_interval") or 10
        if "warn_thresholds" in data and isinstance(data["warn_thresholds"], dict) and "tempvc" in data["warn_thresholds"]:
            data["tempvc_enabled"] = data["warn_thresholds"]["tempvc"].get("tempvc_enabled", data.get("temp_vc_lobby") is not None)
        else:
            data["tempvc_enabled"] = data.get("temp_vc_lobby") is not None

        # Unpack log_events
        log_events = data.get("log_events") or []
        if isinstance(log_events, str):
            log_events = log_events.strip("{}[]").split(",")
            log_events = [e.strip().strip('"') for e in log_events if e.strip()]
        data["log_msg_del"] = "message_delete" in log_events
        data["log_msg_edit"] = "message_edit" in log_events
        data["log_mem_join"] = ("member_join" in log_events or "member_leave" in log_events)
        data["log_role_upd"] = "role_update" in log_events

        data["economy_enabled"] = True  # Compulsory
        return jsonify(data)
    elif request.method == "PATCH":
        payload = request.get_json()
        if not payload:
            return jsonify({"success": False, "error": "Missing JSON"}), 400
        
        category = payload.pop("category", None)
        
        # Check developer permission for economy
        eco_keys = ["economy_enabled", "economy_currency_name", "economy_currency_emoji", "economy_daily", "economy_work_min", "economy_work_max"]
        is_eco_change = category in ["economy_general", "economy_shop_add"] or any(k in payload for k in eco_keys) or any(k.startswith("shop_") for k in payload)
        
        if is_eco_change:
            token = _get_discord_token()
            try:
                user_info = get_user_info(token)
                user_id = user_info.get("id")
            except Exception:
                user_id = None
            from src.bot.admin_utils import is_developer
            if not is_developer(user_id):
                return jsonify({"success": False, "error": "Only the developer can modify economy settings."}), 403

        # Handle Shop Item Addition
        if category == "economy_shop_add":
            name = payload.get("shop_item_name")
            price = payload.get("shop_item_price")
            item_type = payload.get("shop_item_type", "item")
            if not name:
                return jsonify({"success": False, "error": "Item Name is required."}), 400
            try:
                price = int(price)
            except (TypeError, ValueError):
                return jsonify({"success": False, "error": "Price must be a valid number."}), 400
            
            # Find matching role in Discord if type is role
            role_id = None
            if item_type == "role":
                from src.bot.engine import bot
                import discord
                guild = bot.get_guild(int(guild_id)) if bot else None
                if guild:
                    role = discord.utils.get(guild.roles, name=name)
                    if role:
                        role_id = str(role.id)
            
            db_payload = {
                "guild_id": str(guild_id),
                "name": name,
                "price": price,
                "type": item_type,
                "role_id": role_id
            }
            if db_client.add_shop_item(db_payload):
                return jsonify({"success": True, "message": f"Added shop item '{name}' successfully!"}), 200
            else:
                return jsonify({"success": False, "error": "Failed to add shop item to database."}), 500

        # Pack general economy settings into warn_thresholds JSONB
        eco_data = {}
        for key in eco_keys:
            if key in payload:
                eco_data[key] = payload.pop(key)
        
        if eco_data or category == "economy_general":
            eco_data["economy_enabled"] = True  # Forced compulsory
            existing_warn_th = {}
            resp = db_client.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
            if resp.data:
                existing_warn_th = resp.data[0].get("warn_thresholds") or {}
                if isinstance(existing_warn_th, str):
                    try:
                        existing_warn_th = json.loads(existing_warn_th)
                    except:
                        existing_warn_th = {}
            if not isinstance(existing_warn_th, dict):
                existing_warn_th = {}
            existing_warn_th["economy"] = eco_data
            payload["warn_thresholds"] = existing_warn_th

        # Pack logging checkboxes into log_events list
        if category == "logging" or any(k in payload for k in ["log_msg_del", "log_msg_edit", "log_mem_join", "log_role_upd"]):
            log_events = []
            if payload.pop("log_msg_del", False):
                log_events.append("message_delete")
            if payload.pop("log_msg_edit", False):
                log_events.append("message_edit")
            if payload.pop("log_mem_join", False):
                log_events.append("member_join")
                log_events.append("member_leave")
            if payload.pop("log_role_upd", False):
                log_events.append("role_update")
            payload["log_events"] = log_events

        # Map UI tempvc expected IDs to DB columns
        if category == "tempvc_setup" or any(k in payload for k in ["tempvc_enabled", "tempvc_join_channel", "tempvc_category", "tempvc_name_template", "tempvc_default_limit"]):
            enabled = payload.pop("tempvc_enabled", True)
            lobby = payload.pop("tempvc_join_channel", None)
            category_id = payload.pop("tempvc_category", None)
            name_fmt = payload.pop("tempvc_name_template", None)
            limit = payload.pop("tempvc_default_limit", None)
            
            if lobby is not None:
                payload["temp_vc_lobby"] = lobby
            if category_id is not None:
                payload["temp_vc_category"] = category_id
            if name_fmt is not None:
                payload["temp_vc_name_format"] = name_fmt
            if limit is not None:
                try:
                    payload["temp_vc_limit"] = int(limit)
                except (ValueError, TypeError):
                    payload["temp_vc_limit"] = 0
            
            # Save enabled state in warn_thresholds JSONB
            existing_warn_th = {}
            resp = db_client.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
            if resp.data:
                existing_warn_th = resp.data[0].get("warn_thresholds") or {}
                if isinstance(existing_warn_th, str):
                    try:
                        existing_warn_th = json.loads(existing_warn_th)
                    except:
                        existing_warn_th = {}
            if not isinstance(existing_warn_th, dict):
                existing_warn_th = {}
            existing_warn_th["tempvc"] = {"tempvc_enabled": enabled}
            payload["warn_thresholds"] = existing_warn_th

        # Map UI mod_mute_role to DB mute_role
        if "mod_mute_role" in payload:
            payload["mute_role"] = payload.pop("mod_mute_role")

        # Map UI music_dj_role to DB dj_role
        if "music_dj_role" in payload:
            payload["dj_role"] = payload.pop("music_dj_role")

        # Map UI stats_interval_val to DB counter_refresh_interval
        if "stats_interval_val" in payload:
            val = payload.pop("stats_interval_val")
            try:
                payload["counter_refresh_interval"] = int(val)
            except (ValueError, TypeError):
                payload["counter_refresh_interval"] = 10
            
            from src.bot.engine import bot
            cog = bot.get_cog("Stats")
            if cog and hasattr(cog.stats_loop, "change_interval"):
                try:
                    cog.stats_loop.change_interval(minutes=payload["counter_refresh_interval"])
                except Exception as loop_err:
                    logger.warning(f"Failed to change stats loop interval: {loop_err}")

        # Pack music settings into warn_thresholds["music"]
        music_keys = [
            "music_channel", "music_voice_channel", "music_djmode", "music_autoplay", 
            "music_announce", "music_default_volume", "music_bassboost_level", 
            "music_max_queue", "music_max_duration", "music_voteskip_enabled", "music_voteskip_percent",
            "filter_8d", "filter_bassboost", "filter_nightcore", "filter_vaporwave",
            "filter_karaoke", "filter_tremolo", "filter_vibrato", "filter_chipmunk",
            "filter_slowed", "filter_echo"
        ]
        music_data = {}
        for key in music_keys:
            if key in payload:
                music_data[key] = payload.pop(key)
                
        if music_data or category == "music_general" or (category and category.startswith("music_")):
            existing_warn_th = {}
            resp = db_client.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
            if resp.data:
                existing_warn_th = resp.data[0].get("warn_thresholds") or {}
                if isinstance(existing_warn_th, str):
                    try:
                        existing_warn_th = json.loads(existing_warn_th)
                    except:
                        existing_warn_th = {}
            if not isinstance(existing_warn_th, dict):
                existing_warn_th = {}
            if "music" not in existing_warn_th or not isinstance(existing_warn_th["music"], dict):
                existing_warn_th["music"] = {}
            existing_warn_th["music"].update(music_data)
            payload["warn_thresholds"] = existing_warn_th

        # Pack AutoMod Settings tab toggles into warn_thresholds["automod"]
        automod_keys = [
            "antilink_enabled", "antilink_whitelist", "antilink_exempt_roles",
            "antispam_enabled", "antispam_threshold", "antispam_action",
            "badwords_enabled", "badwords_list",
            "caps_enabled", "caps_percent",
        ]
        automod_data = {k: payload.pop(k) for k in automod_keys if k in payload}
        if automod_data or (category and category.startswith("automod_")):
            existing_warn_th = payload.get("warn_thresholds")
            if not isinstance(existing_warn_th, dict):
                existing_warn_th = {}
                resp = db_client.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
                if resp.data:
                    existing_warn_th = resp.data[0].get("warn_thresholds") or {}
                    if isinstance(existing_warn_th, str):
                        try:
                            existing_warn_th = json.loads(existing_warn_th)
                        except Exception:
                            existing_warn_th = {}
                if not isinstance(existing_warn_th, dict):
                    existing_warn_th = {}
            if not isinstance(existing_warn_th.get("automod"), dict):
                existing_warn_th["automod"] = {}
            existing_warn_th["automod"].update(automod_data)
            payload["warn_thresholds"] = existing_warn_th

        # Pack Ticket panel channel into warn_thresholds["tickets"]
        has_ticket_panel_field = "ticket_panel_channel" in payload
        ticket_panel_channel = payload.pop("ticket_panel_channel", None) if has_ticket_panel_field else None
        if has_ticket_panel_field or category == "tickets":
            existing_warn_th = payload.get("warn_thresholds")
            if not isinstance(existing_warn_th, dict):
                existing_warn_th = {}
                resp = db_client.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
                if resp.data:
                    existing_warn_th = resp.data[0].get("warn_thresholds") or {}
                    if isinstance(existing_warn_th, str):
                        try:
                            existing_warn_th = json.loads(existing_warn_th)
                        except Exception:
                            existing_warn_th = {}
                if not isinstance(existing_warn_th, dict):
                    existing_warn_th = {}
            tickets_sub = existing_warn_th.get("tickets")
            if not isinstance(tickets_sub, dict):
                tickets_sub = {}
            if has_ticket_panel_field:
                tickets_sub["ticket_panel_channel"] = ticket_panel_channel or None
            existing_warn_th["tickets"] = tickets_sub
            payload["warn_thresholds"] = existing_warn_th
            if "ticket_limit" in payload:
                try:
                    payload["ticket_limit"] = max(1, int(payload["ticket_limit"]))
                except (TypeError, ValueError):
                    payload["ticket_limit"] = 1

        # Safely deserialize JSON string fields from client to write properly to JSONB or array columns
        for key in ["level_roles", "level_permissions", "automod_rules", "admin_roles", "mod_roles"]:
            if key in payload and isinstance(payload[key], str):
                try:
                    payload[key] = json.loads(payload[key])
                except Exception as e:
                    logger.warning(f"Failed to deserialize {key}: {e}")
        
        # Filter payload to keep only valid DB columns
        VALID_SETTINGS_COLUMNS = {
            "guild_id", "guild_name", "anti_ban_limit", "anti_ban_time_frame", 
            "anti_kick_limit", "anti_kick_time_frame", "anti_channel_delete_limit", 
            "anti_channel_delete_time_frame", "anti_role_delete_limit", 
            "anti_role_delete_time_frame", "anti_bot_add", "is_active", "prefix", 
            "language", "embed_color", "dj_role", "admin_roles", "mod_roles", 
            "welcome_enabled", "welcome_channel", "welcome_message", "goodbye_enabled", 
            "goodbye_channel", "goodbye_message", "leveling_enabled", "xp_rate", 
            "level_up_message_enabled", "level_up_channel", "level_up_message", 
            "xp_blacklist_channels", "logging_enabled", "log_channel", "log_events", 
            "k4_defence_enabled", "automod_rules", "warn_thresholds", "mute_role", 
            "mod_log_channel", "ticket_enabled", "ticket_category", "ticket_support_role", 
            "ticket_log_channel", "ticket_limit", "ticket_panel_message", "counter_style", 
            "counter_refresh_interval", "counter_category_id", "counter_tracked_vc_id", 
            "counter_total_chan_id", "counter_total_fmt", "counter_online_chan_id", 
            "counter_online_fmt", "counter_offline_chan_id", "counter_offline_fmt", 
            "counter_invc_chan_id", "counter_invc_fmt", "temp_vc_lobby", "temp_vc_category", 
            "temp_vc_name_format", "temp_vc_limit", "temp_vc_locked"
        }
        db_payload = {k: v for k, v in payload.items() if k in VALID_SETTINGS_COLUMNS}

        try:
            db_client.update_guild_settings(guild_id, db_payload)

            if category == "tickets" or has_ticket_panel_field:
                merged_settings = db_client.get_guild_settings(guild_id)
                panel_ch_id = str(merged_settings.get("ticket_panel_channel") or "").strip()
                if panel_ch_id and merged_settings.get("ticket_enabled") is not False:
                    from src.bot.engine import bot
                    from src.bot.cogs.tickets import deploy_ticket_panel
                    import asyncio

                    deploy_res = None
                    if bot and bot.is_ready() and bot.loop and bot.loop.is_running():
                        guild_obj = bot.get_guild(int(guild_id))
                        if guild_obj:
                            future = asyncio.run_coroutine_threadsafe(
                                deploy_ticket_panel(
                                    guild_obj,
                                    merged_settings,
                                    bot_user_id=bot.user.id if bot.user else None,
                                ),
                                bot.loop,
                            )
                            deploy_res = future.result(timeout=15)
                    if deploy_res and deploy_res.get("success"):
                        return jsonify({
                            "success": True,
                            "ticket_panel_deployed": True,
                            "channel_id": deploy_res.get("channel_id"),
                            "message_id": deploy_res.get("message_id"),
                            "message": f"Ticket settings saved! Locked #{deploy_res.get('channel_name')} and posted Open Ticket button.",
                        }), 200
                    elif deploy_res and not deploy_res.get("success"):
                        return jsonify({
                            "success": False,
                            "error": f"Settings saved, but failed to lock/post panel: {deploy_res.get('error')}",
                        }), 400

            return jsonify({"success": True, "message": f"{category.capitalize() + ' s' if category else 'S'}ettings saved successfully!"}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/shop_items", methods=["GET"])
def api_guild_shop_items(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    items = db_client.get_shop_items(guild_id)
    return jsonify(items)

@app.route("/api/guild/<guild_id>/shop_items/<path:item_name>", methods=["DELETE"])
def api_guild_delete_shop_item(guild_id, item_name):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    
    token = _get_discord_token()
    try:
        user_info = get_user_info(token)
        user_id = user_info.get("id")
    except Exception:
        user_id = None
    from src.bot.admin_utils import is_developer
    if not is_developer(user_id):
        return jsonify({"success": False, "error": "Only the developer can delete shop items."}), 403

    if db_client.remove_shop_item(guild_id, item_name):
        return jsonify({"success": True, "message": f"Shop item '{item_name}' removed successfully!"}), 200
    else:
        return jsonify({"success": False, "error": f"Failed to remove shop item '{item_name}'."}), 500

@app.route("/api/guild/<guild_id>/welcome/test", methods=["POST"])
def api_guild_welcome_test(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    
    token = _get_discord_token()
    try:
        user_info = get_user_info(token)
        user_id = int(user_info["id"])
    except Exception as e:
        return jsonify({"success": False, "error": f"Failed to authenticate user: {e}"}), 400

    import asyncio
    from src.bot.engine import bot
    
    async def do_test_welcome():
        guild = bot.get_guild(int(guild_id))
        if not guild:
            return {"success": False, "error": "Bot is not in this guild."}
        
        member = guild.get_member(user_id)
        if not member:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = guild.owner or guild.me
                
        cog = bot.get_cog("WelcomeGoodbye")
        if not cog:
            return {"success": False, "error": "Welcome/Goodbye system cog is not loaded."}
            
        try:
            await cog.send_welcome_goodbye(member, is_join=True, force=True)
            return {"success": True}
        except Exception as err:
            return {"success": False, "error": str(err)}
            
    future = asyncio.run_coroutine_threadsafe(do_test_welcome(), bot.loop)
    try:
        res = future.result(timeout=15)
        if res.get("success"):
            return jsonify({"success": True, "message": "Test Welcome Alert triggered successfully!"}), 200
        else:
            return jsonify({"success": False, "error": res.get("error")}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/goodbye/test", methods=["POST"])
def api_guild_goodbye_test(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    
    token = _get_discord_token()
    try:
        user_info = get_user_info(token)
        user_id = int(user_info["id"])
    except Exception as e:
        return jsonify({"success": False, "error": f"Failed to authenticate user: {e}"}), 400

    import asyncio
    from src.bot.engine import bot
    
    async def do_test_goodbye():
        guild = bot.get_guild(int(guild_id))
        if not guild:
            return {"success": False, "error": "Bot is not in this guild."}
        
        member = guild.get_member(user_id)
        if not member:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = guild.owner or guild.me
                
        cog = bot.get_cog("WelcomeGoodbye")
        if not cog:
            return {"success": False, "error": "Welcome/Goodbye system cog is not loaded."}
            
        try:
            await cog.send_welcome_goodbye(member, is_join=False, force=True)
            return {"success": True}
        except Exception as err:
            return {"success": False, "error": str(err)}
            
    future = asyncio.run_coroutine_threadsafe(do_test_goodbye(), bot.loop)
    try:
        res = future.result(timeout=15)
        if res.get("success"):
            return jsonify({"success": True, "message": "Test Goodbye Alert triggered successfully!"}), 200
        else:
            return jsonify({"success": False, "error": res.get("error")}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

def _parse_button_emoji(raw: Any):
    import re
    import discord
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    custom_match = re.match(r"^<(a?):([^:]+):(\d+)>$", text)
    if custom_match:
        return discord.PartialEmoji(
            name=custom_match.group(2),
            id=int(custom_match.group(3)),
            animated=bool(custom_match.group(1)),
        )
    has_emoji_cp = any(
        (0x1F000 <= ord(ch) <= 0x1FAFF)
        or (0x2600 <= ord(ch) <= 0x27BF)
        or (0x2B00 <= ord(ch) <= 0x2BFF)
        or (0x2300 <= ord(ch) <= 0x23FF)
        or ord(ch) in (0xFE0F, 0x20E3)
        for ch in text
    )
    if has_emoji_cp and "◈" not in text:
        return text
    return None


@app.route("/api/guild/<guild_id>/reaction_roles", methods=["GET", "PATCH"])
def api_guild_reaction_roles(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    if request.method == "GET":
        try:
            resp = db_client.table("reaction_roles").select("*").eq("guild_id", guild_id).order("created_at", desc=True).execute()
            return jsonify({"success": True, "items": resp.data or []}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    payload = request.get_json() or {}
    payload.pop("category", None)
    payload["guild_id"] = guild_id
    
    # Map frontend IDs to database columns
    db_payload = {
        "guild_id": guild_id,
        "message_id": payload.get("rr_message_id"),
        "channel_id": payload.get("rr_channel_id"),
        "emoji": payload.get("rr_emoji"),
        "role_id": payload.get("rr_role_id")
    }
    
    try:
        db_client.table("reaction_roles").insert(db_payload).execute()
        return jsonify({"success": True, "message": "Reaction role added successfully!"}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/guild/<guild_id>/reaction_roles/<entry_id>", methods=["DELETE"])
def api_guild_delete_reaction_role(guild_id, entry_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        db_client.table("reaction_roles").delete().eq("guild_id", guild_id).eq("id", entry_id).execute()
        return jsonify({"success": True, "message": "Self-role entry removed."}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/upload-image", methods=["POST"])
def api_upload_image():
    if not verify_session():
        return jsonify({"success": False, "error": "unauthorized"}), 401
    if "image" not in request.files:
        return jsonify({"success": False, "error": "No image file provided"}), 400
    file = request.files["image"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Empty filename"}), 400
    
    # Ensure upload folder exists
    upload_dir = os.path.join(PROJECT_ROOT, "static", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    
    # Generate safe name
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".png", ".jpg", ".jpeg", ".gif", ".webp"]:
        return jsonify({"success": False, "error": "Invalid file extension"}), 400
        
    filename = f"{uuid.uuid4()}{ext}"
    filepath = os.path.join(upload_dir, filename)
    file.save(filepath)
    
    url = f"/static/uploads/{filename}"
    return jsonify({"success": True, "url": url}), 200

@app.route("/api/guild/<guild_id>/send-embed-roles", methods=["POST"])
def api_guild_send_embed_roles(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
        
    payload = request.get_json() or {}
    channel_id = payload.get("channel_id")
    embed_data = payload.get("embed_data", {})
    buttons = payload.get("buttons", [])
    picker_type = str(payload.get("picker_type") or "buttons").lower()
    select_placeholder = str(payload.get("select_placeholder") or "Choose your custom roles...")[:150]
    select_mode = str(payload.get("select_mode") or "sync").lower()
    
    if not channel_id:
        return jsonify({"success": False, "error": "Missing channel ID"}), 400
        
    from src.bot.engine import bot
    import asyncio
    import discord

    if not (bot and bot.is_ready() and bot.loop and bot.loop.is_running()):
        return jsonify({"success": False, "error": "Bot is offline or still connecting."}), 503
    
    async def do_send():
        guild = bot.get_guild(int(guild_id))
        if not guild:
            return {"success": False, "error": "Bot is not in this guild or is still connecting."}
            
        channel = guild.get_channel(int(channel_id))
        if not channel or not isinstance(channel, discord.TextChannel):
            return {"success": False, "error": "Text channel not found."}
            
        # Build Embed
        color_hex = str(embed_data.get("color", "#0affe4")).lstrip("#")
        try:
            color_val = int(color_hex, 16)
        except ValueError:
            color_val = 0x0affe4
            
        embed = discord.Embed(
            title=embed_data.get("title") or None,
            description=embed_data.get("description") or None,
            color=color_val
        )
        
        if embed_data.get("author_name"):
            embed.set_author(
                name=embed_data["author_name"],
                icon_url=embed_data.get("author_icon_url") or None,
                url=embed_data.get("author_link") or None
            )
        if embed_data.get("thumbnail_url"):
            embed.set_thumbnail(url=embed_data["thumbnail_url"])
        if embed_data.get("image_url"):
            img_url = embed_data["image_url"]
            if img_url.startswith("/"):
                img_url = request.host_url.rstrip("/") + img_url
            embed.set_image(url=img_url)
        if embed_data.get("footer_text"):
            embed.set_footer(
                text=embed_data["footer_text"],
                icon_url=embed_data.get("footer_icon_url") or None
            )
            
        view = None
        stored_items = []
        if buttons:
            view = discord.ui.View(timeout=None)
            if picker_type == "select":
                seen_roles = set()
                select_options = []
                for idx, btn in enumerate(buttons):
                    role_id = str(btn.get("role_id") or "").strip()
                    if not role_id or role_id in seen_roles:
                        continue
                    seen_roles.add(role_id)
                    role_obj = guild.get_role(int(role_id)) if role_id.isdigit() else None
                    opt_label = (str(btn.get("label") or "").strip() or (role_obj.name if role_obj else f"Role {role_id}"))[:100]
                    emoji_obj = _parse_button_emoji(btn.get("emoji"))
                    select_options.append(
                        discord.SelectOption(
                            label=opt_label,
                            value=role_id,
                            emoji=emoji_obj,
                            description=(str(btn.get("description") or "").strip()[:100] or None),
                        )
                    )
                    stored_items.append({"item": {**btn, "label": opt_label, "idx": idx, "picker_type": "select"}, "prefix": "SELECT"})
                    if len(select_options) >= 25:
                        break
                if not select_options:
                    return {"success": False, "error": "Please select at least one role for the Role Picker dropdown."}
                min_vals = max(0, min(len(select_options), int(payload.get("select_min") or 0)))
                raw_max = payload.get("select_max")
                max_vals = len(select_options) if raw_max in (None, "", 0, "0") else max(1, min(len(select_options), int(raw_max)))
                if max_vals < min_vals:
                    max_vals = min_vals
                view.add_item(
                    discord.ui.Select(
                        custom_id=f"selfrole_select:{select_mode}:{guild_id}",
                        placeholder=select_placeholder,
                        min_values=min_vals,
                        max_values=max_vals,
                        options=select_options,
                    )
                )
            else:
                seen_custom_ids = set()
                for idx, btn in enumerate(buttons[:25]):
                    style_str = str(btn.get("style", "primary")).lower()
                    label = str(btn.get("label") or "").strip()
                    emoji_obj = _parse_button_emoji(btn.get("emoji"))
                    role_id = str(btn.get("role_id") or "").strip()
                    mode = str(btn.get("mode") or "toggle").lower()

                    style = discord.ButtonStyle.primary
                    url = None
                    custom_id = None

                    if style_str == "secondary":
                        style = discord.ButtonStyle.secondary
                    elif style_str in ("success", "accent"):
                        style = discord.ButtonStyle.success
                    elif style_str in ("danger", "amber"):
                        style = discord.ButtonStyle.danger
                    elif style_str == "link":
                        style = discord.ButtonStyle.link
                        url = btn.get("url") or "https://discord.com"

                    if style != discord.ButtonStyle.link:
                        if not role_id:
                            continue
                        base_cid = f"selfrole:{mode}:{role_id}"
                        custom_id = f"{base_cid}:{idx}" if base_cid in seen_custom_ids else base_cid
                        seen_custom_ids.add(custom_id)
                        stored_items.append({"item": {**btn, "idx": idx}, "prefix": "BUTTON"})

                    if not label and not emoji_obj:
                        role_obj = guild.get_role(int(role_id)) if role_id.isdigit() else None
                        label = role_obj.name if role_obj else ("Open Link" if style == discord.ButtonStyle.link else "Select Role")

                    button_comp = discord.ui.Button(
                        style=style,
                        label=(label[:80] if label else None),
                        emoji=emoji_obj,
                        custom_id=custom_id,
                        url=url,
                    )
                    view.add_item(button_comp)
                
        try:
            sent_msg = await channel.send(embed=embed, view=view)
            
            # Sync role-assigning entries to Supabase (skip link buttons which have no role_id)
            for entry in stored_items:
                item = entry["item"]
                r_id = str(item.get("role_id") or "").strip()
                if not r_id:
                    continue
                db_payload = {
                    "guild_id": guild_id,
                    "channel_id": channel_id,
                    "message_id": str(sent_msg.id),
                    "role_id": r_id,
                    "emoji": f"{entry['prefix']}:{json.dumps(item)}",
                }
                db_client.table("reaction_roles").insert(db_payload).execute()
                    
            return {"success": True, "message_id": str(sent_msg.id)}
        except Exception as send_err:
            return {"success": False, "error": str(send_err)}
            
    future = asyncio.run_coroutine_threadsafe(do_send(), bot.loop)
    try:
        res = future.result(timeout=15)
        if res.get("success"):
            return jsonify({"success": True, "message": "Embed message sent successfully!", "message_id": res["message_id"]}), 200
        else:
            return jsonify({"success": False, "error": res.get("error")}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/tempvcs", methods=["GET"])
def api_guild_tempvcs(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    
    try:
        res = db_client.table("temp_voice_channels").select("*").eq("guild_id", guild_id).execute()
        return jsonify({"success": True, "data": res.data or []}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/font-preview", methods=["POST"])
def api_font_preview():
    if not verify_session():
        return jsonify({"success": False, "error": "unauthorized"}), 401
    
    payload = request.get_json()
    text = payload.get("text", "general chat")
    font_id = payload.get("font_id")
    
    import src.web.fonts as fonts
    new_name = fonts.apply_font_to_string(text, font_id)
    return jsonify({"success": True, "preview": new_name}), 200

@app.route("/api/guild/<guild_id>/task-progress/<task_id>", methods=["GET"])
def api_task_progress(guild_id, task_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    task = TASK_PROGRESS.get(task_id)
    if not task:
        return jsonify({"success": False, "error": "Task not found"}), 404
    return jsonify({"success": True, "task": task}), 200

@app.route("/api/guild/<guild_id>/server-action", methods=["POST"])
def api_guild_server_action(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    payload = request.get_json()
    action = payload.get("action")
    
    from src.bot.engine import bot
    import asyncio
    import discord
    
    if action == "server_audit":
        async def do_audit():
            guild = bot.get_guild(int(guild_id))
            if not guild: 
                return {"error": "Guild not found or bot not in guild."}
            
            import datetime
            permission_issues = []
            duplicate_groups = {}
            category_groups = {}
            
            for channel in guild.channels:
                # 1. Check for permission issues (hidden/locked channels)
                if isinstance(channel, discord.TextChannel):
                    overrides = channel.overwrites_for(guild.default_role)
                    if overrides.read_messages is False and len(channel.changed_roles) == 0:
                        permission_issues.append({
                            "id": str(channel.id),
                            "name": channel.name,
                            "type": "text",
                            "category": channel.category.name if channel.category else "None",
                            "reason": "Completely hidden to @everyone with no role overrides."
                        })
                elif isinstance(channel, discord.VoiceChannel):
                    overrides = channel.overwrites_for(guild.default_role)
                    if overrides.connect is False and len(channel.changed_roles) == 0:
                        permission_issues.append({
                            "id": str(channel.id),
                            "name": channel.name,
                            "type": "voice",
                            "category": channel.category.name if channel.category else "None",
                            "reason": "Completely locked to @everyone with no role overrides."
                        })
                
                # 2. Track duplicate candidates
                if isinstance(channel, discord.CategoryChannel):
                    key = channel.name.lower()
                    category_groups.setdefault(key, []).append(channel)
                else:
                    key = (channel.name.lower(), str(channel.type))
                    duplicate_groups.setdefault(key, []).append(channel)
            
            duplicates = []
            
            # Add duplicate categories to report
            for cat_name, cats in category_groups.items():
                if len(cats) > 1:
                    cats_sorted = sorted(cats, key=lambda c: c.created_at if c.created_at else datetime.datetime.min)
                    cats_data = []
                    for idx, c in enumerate(cats_sorted):
                        recommendation = "Keep (Oldest)" if idx == 0 else "Duplicate (Newer)"
                        cats_data.append({
                            "id": str(c.id),
                            "name": c.name,
                            "created_at": c.created_at.isoformat() + "Z" if c.created_at else "Unknown",
                            "recommendation": recommendation,
                            "keep": idx == 0
                        })
                    duplicates.append({
                        "name": cats_sorted[0].name,
                        "type": "category",
                        "category": "N/A",
                        "channels": cats_data
                    })
            
            # Add duplicate channels to report
            for (name, chan_type), chans in duplicate_groups.items():
                if len(chans) > 1:
                    chans_sorted = sorted(chans, key=lambda c: c.created_at if c.created_at else datetime.datetime.min)
                    chans_data = []
                    for idx, c in enumerate(chans_sorted):
                        recommendation = "Keep (Oldest)" if idx == 0 else "Duplicate (Newer)"
                        chans_data.append({
                            "id": str(c.id),
                            "name": c.name,
                            "created_at": c.created_at.isoformat() + "Z" if c.created_at else "Unknown",
                            "recommendation": recommendation,
                            "keep": idx == 0
                        })
                    
                    categories_found = []
                    for c in chans_sorted:
                        cat_name = c.category.name if c.category else "None"
                        if cat_name not in categories_found:
                            categories_found.append(cat_name)
                            
                    duplicates.append({
                        "name": chans_sorted[0].name,
                        "type": chan_type,
                        "category": " / ".join(categories_found),
                        "channels": chans_data
                    })
                    
            return {
                "permission_issues": permission_issues,
                "duplicates": duplicates
            }
            
        future = asyncio.run_coroutine_threadsafe(do_audit(), bot.loop)
        try:
            results = future.result(timeout=10)
            return jsonify({"success": True, "results": results}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
            
    elif action == "stats_add":
        stat_type = payload.get("stat_type")
        stat_format = payload.get("stat_format")
        voice_channel_id = payload.get("voice_channel_id")
        category_id = payload.get("category_id") or None
        
        if not stat_type or stat_type not in ["total", "online", "offline", "invc"]:
            return jsonify({"success": False, "error": "Invalid stat type"}), 400
        if not stat_format or ("{value}" not in stat_format and "{count}" not in stat_format):
            return jsonify({"success": False, "error": "Format must contain {value} or {count}"}), 400
            
        async def do_add():
            guild = bot.get_guild(int(guild_id))
            if not guild: return {"success": False, "error": "Guild not found"}
            
            chan = None
            if voice_channel_id == "new":
                # Create a new voice channel
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(connect=False)
                }
                cat = None
                if category_id:
                    cat = guild.get_channel(int(category_id))
                else:
                    cat = discord.utils.find(lambda c: c.name.upper() in ["SERVER STATS", "STATS"], guild.categories)
                    if not cat:
                        try:
                            cat = await guild.create_category("SERVER STATS")
                        except Exception as cat_err:
                            logger.warning(f"Could not create stats category: {cat_err}")
                
                # Fetch initial count
                count = 0
                if stat_type == "total":
                    count = guild.member_count or 0
                elif stat_type == "online":
                    count = sum(1 for m in guild.members if m.status != discord.Status.offline)
                elif stat_type == "offline":
                    count = sum(1 for m in guild.members if m.status == discord.Status.offline)
                elif stat_type == "invc":
                    count = sum(1 for m in guild.members if m.voice)
                
                chan_name = stat_format.replace("{value}", str(count)).replace("{count}", str(count))
                chan = await guild.create_voice_channel(
                    chan_name,
                    category=cat,
                    overwrites=overwrites,
                    reason="Live Stats channel created via Dashboard"
                )
            else:
                # Use existing voice channel
                chan = guild.get_channel(int(voice_channel_id))
                if not chan or not isinstance(chan, discord.VoiceChannel):
                    return {"success": False, "error": "Voice channel not found"}
                
                # Update its name immediately
                count = 0
                if stat_type == "total":
                    count = guild.member_count or 0
                elif stat_type == "online":
                    count = sum(1 for m in guild.members if m.status != discord.Status.offline)
                elif stat_type == "offline":
                    count = sum(1 for m in guild.members if m.status == discord.Status.offline)
                elif stat_type == "invc":
                    count = sum(1 for m in guild.members if m.voice)
                
                chan_name = stat_format.replace("{value}", str(count)).replace("{count}", str(count))
                await chan.edit(name=chan_name, reason="Live Stats channel configured via Dashboard")
                
            # Update settings
            db_payload = {
                f"counter_{stat_type}_chan_id": str(chan.id),
                f"counter_{stat_type}_fmt": stat_format
            }
            db_client.update_guild_settings(guild_id, db_payload)
            
            return {"success": True, "channel_id": str(chan.id), "name": chan.name}
            
        future = asyncio.run_coroutine_threadsafe(do_add(), bot.loop)
        try:
            res = future.result(timeout=20)
            if res.get("success"):
                return jsonify({"success": True, "channel": res}), 200
            else:
                return jsonify({"success": False, "error": res.get("error")}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "stats_remove":
        stat_type = payload.get("stat_type")
        if not stat_type or stat_type not in ["total", "online", "offline", "invc"]:
            return jsonify({"success": False, "error": "Invalid stat type"}), 400
            
        db_payload = {
            f"counter_{stat_type}_chan_id": None,
            f"counter_{stat_type}_fmt": None
        }
        try:
            db_client.update_guild_settings(guild_id, db_payload)
            return jsonify({"success": True, "message": f"Successfully removed {stat_type} configuration."}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "stats_refresh_all":
        async def do_refresh():
            guild = bot.get_guild(int(guild_id))
            if not guild: return {"success": False, "error": "Guild not found"}
            
            settings = db_client.get_guild_settings(guild.id)
            if not settings:
                return {"success": False, "error": "No settings found for this guild"}
                
            updated = 0
            # Total Members
            if settings.get("counter_total_chan_id"):
                chan = guild.get_channel(int(settings["counter_total_chan_id"]))
                if chan:
                    fmt = settings.get("counter_total_fmt", "Total: {count}")
                    val = guild.member_count
                    new_name = fmt.replace("{count}", str(val)).replace("{value}", str(val))
                    if chan.name != new_name:
                        await chan.edit(name=new_name)
                        updated += 1

            # Online Members
            if settings.get("counter_online_chan_id"):
                chan = guild.get_channel(int(settings["counter_online_chan_id"]))
                if chan:
                    online = sum(1 for m in guild.members if m.status != discord.Status.offline)
                    fmt = settings.get("counter_online_fmt", "Online: {count}")
                    new_name = fmt.replace("{count}", str(online)).replace("{value}", str(online))
                    if chan.name != new_name:
                        await chan.edit(name=new_name)
                        updated += 1

            # Offline Members
            if settings.get("counter_offline_chan_id"):
                chan = guild.get_channel(int(settings["counter_offline_chan_id"]))
                if chan:
                    offline = sum(1 for m in guild.members if m.status == discord.Status.offline)
                    fmt = settings.get("counter_offline_fmt", "Offline: {count}")
                    new_name = fmt.replace("{count}", str(offline)).replace("{value}", str(offline))
                    if chan.name != new_name:
                        await chan.edit(name=new_name)
                        updated += 1

            # In VC
            if settings.get("counter_invc_chan_id"):
                chan = guild.get_channel(int(settings["counter_invc_chan_id"]))
                if chan:
                    in_vc = sum(1 for m in guild.members if m.voice)
                    fmt = settings.get("counter_invc_fmt", "In VC: {count}")
                    new_name = fmt.replace("{count}", str(in_vc)).replace("{value}", str(in_vc))
                    if chan.name != new_name:
                        await chan.edit(name=new_name)
                        updated += 1
                        
            return {"success": True, "message": f"Refreshed stats. Updated {updated} channels."}
            
        future = asyncio.run_coroutine_threadsafe(do_refresh(), bot.loop)
        try:
            res = future.result(timeout=20)
            if res.get("success"):
                return jsonify(res), 200
            else:
                return jsonify({"success": False, "error": res.get("error")}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
            
    elif action == "delete_channel":
        channel_id = payload.get("channel_id")
        if not channel_id:
            return jsonify({"success": False, "error": "Missing channel_id"}), 400
            
        async def do_delete():
            guild = bot.get_guild(int(guild_id))
            if not guild: return "Guild not found"
            channel = guild.get_channel(int(channel_id))
            if not channel: return "Channel not found"
            await channel.delete()
            return f"Successfully deleted channel {channel.name}"
            
        future = asyncio.run_coroutine_threadsafe(do_delete(), bot.loop)
        try:
            res = future.result(timeout=10)
            return jsonify({"success": True, "message": res}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
            
    elif action == "create_role":
        role_name = payload.get("role_name")
        role_color = payload.get("role_color")
        if not role_name:
            return jsonify({"success": False, "error": "Missing role_name"}), 400
            
        async def do_create():
            guild = bot.get_guild(int(guild_id))
            if not guild: return None
            
            kwargs = {"name": role_name, "reason": "Created via Dashboard"}
            if role_color:
                try:
                    color_hex = role_color.lstrip('#')
                    kwargs["color"] = discord.Color(int(color_hex, 16))
                except Exception as e:
                    logger.warning(f"Failed to parse role color {role_color}: {e}")
            
            # NO DUPLICATE ROLES, OVERWRITES IT
            role = discord.utils.get(guild.roles, name=role_name)
            if role:
                # Overwrite/edit the color of the existing role
                if role_color:
                    try:
                        color_hex = role_color.lstrip('#')
                        await role.edit(color=discord.Color(int(color_hex, 16)), reason="Overwritten/Updated via Dashboard")
                    except Exception as e:
                        logger.warning(f"Failed to overwrite role color {role_color}: {e}")
            else:
                # Create a new one
                role = await guild.create_role(**kwargs)
                
            color_str = f"#{role.color.value:06x}" if role.color.value else "#99aab5"
            return {"id": str(role.id), "name": role.name, "color": color_str}
            
        future = asyncio.run_coroutine_threadsafe(do_create(), bot.loop)
        try:
            role_data = future.result(timeout=10)
            if role_data:
                return jsonify({"success": True, "role": role_data}), 200
            else:
                return jsonify({"success": False, "error": "Guild not found"}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "create_mute_role":
        async def do_create():
            guild = bot.get_guild(int(guild_id))
            if not guild: return None
            
            # Check if there is already a Muted / Flagged role
            role = discord.utils.get(guild.roles, name="Muted")
            if not role:
                role = discord.utils.get(guild.roles, name="Flagged")
            
            if not role:
                # Create a new Muted role
                role = await guild.create_role(
                    name="Muted",
                    color=discord.Color.dark_grey(),
                    reason="Mute/Flag role created via Dashboard"
                )
            
            # Set overrides on all channels concurrently
            tasks = []
            for channel in guild.channels:
                try:
                    if isinstance(channel, discord.TextChannel):
                        tasks.append(channel.set_permissions(role, send_messages=False, add_reactions=False, reason="Muted override set via Dashboard"))
                    elif isinstance(channel, discord.VoiceChannel):
                        tasks.append(channel.set_permissions(role, speak=False, reason="Muted override set via Dashboard"))
                except Exception as e:
                    logger.warning(f"Error preparing overrides for channel {channel.name}: {e}")
                    
            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for r, channel in zip(results, guild.channels):
                    if isinstance(r, Exception):
                        logger.warning(f"Error setting permission override on channel {channel.name}: {r}")
            
            # Save it to guild_settings
            db_payload = {"mute_role": str(role.id)}
            db_client.update_guild_settings(guild_id, db_payload)
            
            color_str = f"#{role.color.value:06x}" if role.color.value else "#99aab5"
            return {"id": str(role.id), "name": role.name, "color": color_str}
            
        future = asyncio.run_coroutine_threadsafe(do_create(), bot.loop)
        try:
            role_data = future.result(timeout=25)
            if role_data:
                return jsonify({"success": True, "role": role_data}), 200
            else:
                return jsonify({"success": False, "error": "Guild not found"}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "create_mod_log_channel":
        async def do_create():
            guild = bot.get_guild(int(guild_id))
            if not guild: return None
            
            # Check if there is already a mod-logs channel
            channel = discord.utils.get(guild.text_channels, name="mod-logs")
            if not channel:
                # Create a new mod-logs channel hidden to @everyone
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(read_messages=False),
                    guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True, embed_links=True)
                }
                channel = await guild.create_text_channel(
                    "mod-logs",
                    overwrites=overwrites,
                    reason="Mod logs channel created via Dashboard"
                )
            
            # Save it to guild_settings
            db_payload = {"mod_log_channel": str(channel.id)}
            db_client.update_guild_settings(guild_id, db_payload)
            
            return {"id": str(channel.id), "name": channel.name}
            
        future = asyncio.run_coroutine_threadsafe(do_create(), bot.loop)
        try:
            channel_data = future.result(timeout=15)
            if channel_data:
                return jsonify({"success": True, "channel": channel_data}), 200
            else:
                return jsonify({"success": False, "error": "Guild not found"}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "create_temp_vc_lobby":
        lobby_name = payload.get("lobby_name", "Join to Create")
        is_private = payload.get("is_private", False)
        
        async def do_create():
            guild = bot.get_guild(int(guild_id))
            if not guild: return None
            
            # Find or create category named "Temporary Channels"
            category = discord.utils.get(guild.categories, name="Temporary Channels")
            if not category:
                category = await guild.create_category("Temporary Channels")
            
            # Create lobby voice channel
            overwrites = {}
            if is_private:
                overwrites[guild.default_role] = discord.PermissionOverwrite(connect=False)
                # Ensure bot has connect permissions
                overwrites[guild.me] = discord.PermissionOverwrite(connect=True, view_channel=True)
                
            channel = await guild.create_voice_channel(
                lobby_name,
                category=category,
                overwrites=overwrites,
                reason="Temporary VC lobby created via Dashboard"
            )
            
            # Save it to guild_settings
            db_payload = {
                "temp_vc_lobby": str(channel.id),
                "temp_vc_category": str(category.id)
            }
            db_client.update_guild_settings(guild_id, db_payload)
            
            return {
                "id": str(channel.id), 
                "name": channel.name, 
                "category_id": str(category.id),
                "category_name": category.name
            }
            
        future = asyncio.run_coroutine_threadsafe(do_create(), bot.loop)
        try:
            channel_data = future.result(timeout=20)
            if channel_data:
                return jsonify({"success": True, "channel": channel_data}), 200
            else:
                return jsonify({"success": False, "error": "Guild not found"}), 400
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
            
    elif action == "server_bulkpermissions":
        role_id = payload.get("role_id")
        preset = payload.get("preset")
        if not role_id or not preset:
            return jsonify({"success": False, "error": "Missing role_id or preset"}), 400
            
        task_id = str(uuid.uuid4())
        
        async def apply_bulk_perms(t_id):
            try:
                guild = bot.get_guild(int(guild_id))
                if not guild:
                    TASK_PROGRESS[t_id] = {"status": "error", "message": "Guild not found"}
                    return
                
                role = guild.get_role(int(role_id))
                if not role:
                    TASK_PROGRESS[t_id] = {"status": "error", "message": "Role not found"}
                    return
                
                channels_to_update = [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)]
                total_chans = len(channels_to_update)
                
                TASK_PROGRESS[t_id] = {
                    "status": "running", 
                    "progress": 0, 
                    "total": total_chans, 
                    "message": f"Applying preset '{preset}' to {total_chans} channels..."
                }
                
                ow = discord.PermissionOverwrite()
                if preset == "read_only":
                    ow.read_messages = True
                    ow.send_messages = False
                    ow.connect = True
                    ow.speak = False
                elif preset == "member":
                    ow.read_messages = True
                    ow.send_messages = True
                    ow.connect = True
                    ow.speak = True
                elif preset == "mod":
                    ow.read_messages = True
                    ow.send_messages = True
                    ow.manage_messages = True
                    ow.connect = True
                    ow.speak = True
                    ow.mute_members = True
                    ow.deafen_members = True
                    ow.move_members = True
                elif preset == "locked":
                    ow.read_messages = False
                    ow.connect = False
                
                processed = 0
                for chan in channels_to_update:
                    TASK_PROGRESS[t_id]["message"] = f"Updating permissions for: {chan.name}"
                    
                    overwrites = chan.overwrites
                    overwrites[role] = ow
                    await chan.edit(overwrites=overwrites)
                    
                    processed += 1
                    TASK_PROGRESS[t_id]["progress"] = processed
                    await asyncio.sleep(0.5)
                    
                TASK_PROGRESS[t_id] = {
                    "status": "completed", 
                    "progress": total_chans, 
                    "total": total_chans, 
                    "message": f"Successfully applied bulk permissions to all channels!"
                }
            except Exception as e:
                TASK_PROGRESS[t_id] = {"status": "error", "message": str(e)}
                
        asyncio.run_coroutine_threadsafe(apply_bulk_perms(task_id), bot.loop)
        return jsonify({"success": True, "task_id": task_id}), 200
        
    elif action == "server_export":
        async def do_export():
            guild = bot.get_guild(int(guild_id))
            if not guild: return None
            data = {
                "name": guild.name,
                "roles": [
                    {"id": str(r.id), "name": r.name, "color": str(r.color)}
                    for r in sorted(guild.roles, key=lambda role: role.position, reverse=True)
                    if not r.is_default() and not r.managed
                ],
                "categories": []
            }
            # Also capture un-categorized channels
            uncat = {"id": "none", "name": "Uncategorized", "channels": []}
            for chan in guild.channels:
                if chan.category is None and not isinstance(chan, discord.CategoryChannel):
                    uncat["channels"].append({"id": str(chan.id), "name": chan.name, "type": chan.type.name})
            if uncat["channels"]:
                data["categories"].append(uncat)
                
            for cat in guild.categories:
                data["categories"].append({
                    "id": str(cat.id),
                    "name": cat.name,
                    "channels": [{"id": str(c.id), "name": c.name, "type": c.type.name} for c in cat.channels]
                })
            return data
            
        future = asyncio.run_coroutine_threadsafe(do_export(), bot.loop)
        try:
            data = future.result(timeout=10)
            return jsonify({"success": True, "export_data": data}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
            
    elif action == "server_template_apply":
        template_id = payload.get("template_id")
        templates = {
            "gaming": {
                "name": "Gaming Server",
                "categories": [
                    {"name": "◈ ─ INFORMATION ─ ◈", "channels": [{"name": "-rules", "type": "text"}, {"name": "-announcements", "type": "text"}]},
                    {"name": "⬪ ٫ CHAT HUB ‧", "channels": [{"name": "₊-general-chat", "type": "text"}, {"name": "₊-clips-and-highlights", "type": "text"}]},
                    {"name": "┇ ٫ VOICE LOBBIES | ", "channels": [{"name": "Lobby (No Mic)", "type": "voice"}, {"name": "Squad Room 1", "type": "voice"}, {"name": "Squad Room 2", "type": "voice"}]}
                ]
            },
            "community": {
                "name": "Community Server",
                "categories": [
                    {"name": " ─ WELCOME GATE ─ ", "channels": [{"name": "◈-rules-and-info", "type": "text"}, {"name": "◈-events-feed", "type": "text"}]},
                    {"name": "⬪ ٫ HANGOUT ZONE ‧", "channels": [{"name": "⁕-general-chat", "type": "text"}, {"name": "⁕-memes-and-media", "type": "text"}, {"name": "⁕-hobbies", "type": "text"}]},
                    {"name": "┇ ٫ CHILL VOICES | ", "channels": [{"name": "Acoustic Lounge", "type": "voice"}, {"name": "Coffee Shop VC", "type": "voice"}]}
                ]
            },
            "creator": {
                "name": "Creator Server",
                "categories": [
                    {"name": "◈ ─ BROADCAST ─ ◈", "channels": [{"name": "▲-rules", "type": "text"}, {"name": "▲-stream-alerts", "type": "text"}, {"name": "▲-upload-feed", "type": "text"}]},
                    {"name": "⬪ ٫ SUBSCRIBER ROOMS ‧", "channels": [{"name": "-sub-lounge", "type": "text"}, {"name": "-exclusive-media", "type": "text"}]},
                    {"name": "┇ ٫ RECORDING ZONE | ", "channels": [{"name": "Waiting Room", "type": "voice"}, {"name": "Recording Booth", "type": "voice"}]}
                ]
            },
            "tech": {
                "name": "Tech/Dev Server",
                "categories": [
                    {"name": " ─ DOCUMENTATION ─ ", "channels": [{"name": "◈-guidelines", "type": "text"}, {"name": "◈-github-updates", "type": "text"}]},
                    {"name": "⬪ ٫ TERMINAL ‧", "channels": [{"name": "⁕-general-coding", "type": "text"}, {"name": "⁕-resources", "type": "text"}, {"name": "⁕-help-desk", "type": "text"}]},
                    {"name": "┇ ٫ VOICE DISCUSSIONS | ", "channels": [{"name": "Daily Standup", "type": "voice"}, {"name": "Pair Programming", "type": "voice"}]}
                ]
            },
            "anime": {
                "name": "Anime & Manga",
                "categories": [
                    {"name": " ─ ANIME DIRECTORY ─ ", "channels": [{"name": "◈-rules-and-news", "type": "text"}, {"name": "◈-weekly-schedule", "type": "text"}]},
                    {"name": "⬪ ٫ DISCUSSIONS ‧", "channels": [{"name": "₊-general-chat", "type": "text"}, {"name": "₊-anime-media", "type": "text"}, {"name": "₊-cosplay-and-art", "type": "text"}, {"name": "₊-recommendations", "type": "text"}]},
                    {"name": "┇ ٫ WATCH PARTIES | ", "channels": [{"name": "Stream Room 1", "type": "voice"}, {"name": "Stream Room 2", "type": "voice"}]}
                ]
            },
            "study": {
                "name": "Study & Productivity",
                "categories": [
                    {"name": "◈ ─ RECEPTION ─ ◈", "channels": [{"name": "-announcements", "type": "text"}, {"name": "-focus-resources", "type": "text"}]},
                    {"name": "⬪ ٫ STUDY HALL ‧", "channels": [{"name": "⁕-general-desk", "type": "text"}, {"name": "⁕-pomodoro-timer", "type": "text"}, {"name": "⁕-weekly-goals", "type": "text"}]},
                    {"name": "┇ ٫ SILENT LIBRARY | ", "channels": [{"name": "Quiet Room (Muted)", "type": "voice"}, {"name": "Study Session A", "type": "voice"}, {"name": "Study Session B", "type": "voice"}]}
                ]
            },
            "music": {
                "name": "Music & Lounge",
                "categories": [
                    {"name": " ─ STATION DETAILS ─ ", "channels": [{"name": "⬪-rules", "type": "text"}, {"name": "⬪-music-events", "type": "text"}]},
                    {"name": "⬪ ٫ MUSIC DECK ‧", "channels": [{"name": "-general-lounge", "type": "text"}, {"name": "-song-requests", "type": "text"}, {"name": "-playlist-sharing", "type": "text"}]},
                    {"name": "┇ ٫ AUDIO ROOMS | ", "channels": [{"name": "Chill Corner", "type": "voice"}, {"name": "Live Stage", "type": "voice"}, {"name": "Stage Backstage", "type": "voice"}]}
                ]
            },
            "crypto": {
                "name": "Web3 & Crypto",
                "categories": [
                    {"name": "◈ ─ HUB TELEMETRY ─ ◈", "channels": [{"name": "▲-rules-and-signals", "type": "text"}, {"name": "▲-market-updates", "type": "text"}]},
                    {"name": "⬪ ٫ TRADING TERMINAL ‧", "channels": [{"name": "-general-discussion", "type": "text"}, {"name": "-charts-analysis", "type": "text"}, {"name": "-nft-showroom", "type": "text"}]},
                    {"name": "┇ ٫ ALPHA LOUNGES | ", "channels": [{"name": "Alpha Lounge", "type": "voice"}, {"name": "Trading Desk VC", "type": "voice"}]}
                ]
            },
            "artistic": {
                "name": "Artistic Studio",
                "categories": [
                    {"name": "┋  ─ 𝔠𝔯𝔢𝔞𝔱𝔦𝔳𝔢 𝔷𝔬𝔫𝔢 ─  ┋", "channels": [{"name": "-gallery-showroom", "type": "text"}, {"name": "-design-critique", "type": "text"}, {"name": "-commissions", "type": "text"}]},
                    {"name": "┋ ⬪ ٫ 𝔭𝔬𝔯𝔱𝔣𝔬𝔩𝔦𝔬𝔰 ‧ ┋", "channels": [{"name": "⁕-digital-art", "type": "text"}, {"name": "⁕-traditional-art", "type": "text"}, {"name": "⁕-resources", "type": "text"}]},
                    {"name": "┋ ┇ ٫ 𝔩𝔦𝔳𝔢 𝔡𝔯𝔞𝔴𝔦𝔫𝔤 |  ┋", "channels": [{"name": "Co-Working Space", "type": "voice"}, {"name": "Sketch & Chat", "type": "voice"}]}
                ]
            },
            "roleplay": {
                "name": "Neon Roleplay",
                "categories": [
                    {"name": "┋  ─ ɴᴇᴏ-ᴛᴏᴋʏᴏ ─  ┋", "channels": [{"name": "◣-archives-lore", "type": "text"}, {"name": "◣-rules-and-signup", "type": "text"}]},
                    {"name": "┋ ⬪ ٫ ʀᴘ ᴅɪsᴛʀɪᴄᴛs ‧ ┋", "channels": [{"name": "▲-neon-alley-rp", "type": "text"}, {"name": "▲-underground-bar", "type": "text"}, {"name": "▲-corporate-sector", "type": "text"}]},
                    {"name": "┋ ┇ ٫ ᴠᴏɪᴄᴇ ʀᴘ |  ┋", "channels": [{"name": "Tavern VC", "type": "voice"}, {"name": "Campfire Stories", "type": "voice"}]}
                ]
            },
            "esports": {
                "name": "Esports Arena",
                "categories": [
                    {"name": "┋ [SETTINGS] ─ ᴛᴏᴜʀɴᴀᴍᴇɴᴛ ʜǫ ─ [SETTINGS] ┋", "channels": [{"name": "▲-news-and-updates", "type": "text"}, {"name": "▲-schedule-brackets", "type": "text"}]},
                    {"name": "┋ ⬪ ٫ ᴡᴀʀ ʀᴏᴏᴍs ‧ ┋", "channels": [{"name": "-scrim-results", "type": "text"}, {"name": "-strategy-chat", "type": "text"}, {"name": "-vod-reviews", "type": "text"}]},
                    {"name": "┋ ┇ ٫ ᴄᴏᴍᴘᴇᴛɪᴛɪᴠᴇ ᴠᴄs |  ┋", "channels": [{"name": "Team Alpha VC", "type": "voice"}, {"name": "Team Beta VC", "type": "voice"}, {"name": "Tournament Main", "type": "voice"}]}
                ]
            },
            "chill_cafe": {
                "name": "Cozy Cafe",
                "categories": [
                    {"name": "┋  ─ 𝓒𝓪𝓯𝓮 𝓡𝓮𝓬𝓮𝓹𝓽𝓲𝓸𝓷 ─  ┋", "channels": [{"name": "◈-rules-and-menu", "type": "text"}, {"name": "◈-announcements", "type": "text"}]},
                    {"name": "┋ ⬪ ٫ 𝓒𝓱𝓲𝓵𝓵 𝓣𝓪𝓫𝓵𝓮𝓼 ‧ ┋", "channels": [{"name": "⁕-fireside-chat", "type": "text"}, {"name": "⁕-media-sharing", "type": "text"}, {"name": "⁕-bot-commands", "type": "text"}]},
                    {"name": "┋ ┇ ٫ 𝓒𝓸𝓯𝓯𝓮𝓮 𝓑𝓻𝓮𝓪𝓴𝓼 |  ┋", "channels": [{"name": "Cozy Fireplace", "type": "voice"}, {"name": "Lofi Bar", "type": "voice"}]}
                ]
            }
        }
        
        if template_id not in templates:
            return jsonify({"success": False, "error": "Invalid template ID"}), 400
            
        async def apply_tmpl():
            guild = bot.get_guild(int(guild_id))
            if not guild: return "Guild not found"
            
            tmpl = templates[template_id]["categories"]
            for cat_data in tmpl:
                cat = await guild.create_category(cat_data["name"])
                for chan in cat_data["channels"]:
                    if chan["type"] == "text":
                        await guild.create_text_channel(chan["name"], category=cat)
                    elif chan["type"] == "voice":
                        await guild.create_voice_channel(chan["name"], category=cat)
            return f"Successfully applied '{templates[template_id]['name']}' template!"
            
        future = asyncio.run_coroutine_threadsafe(apply_tmpl(), bot.loop)
        try:
            res = future.result(timeout=30)
            return jsonify({"success": True, "results": res}), 200
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    elif action == "server_font_apply":
        font_id = payload.get("font_id")
        target_channel_id = payload.get("channel_id")
        custom_name = payload.get("custom_name")
        task_id = str(uuid.uuid4())
        
        TASK_PROGRESS[task_id] = {"status": "running", "progress": 0, "total": 1, "message": "Starting font update..."}
        import src.web.fonts as fonts
        async def apply_font(t_id):
            try:
                guild = bot.get_guild(int(guild_id))
                if not guild:
                    TASK_PROGRESS[t_id] = {"status": "error", "message": "Guild not found"}
                    return
                
                affect_categories = payload.get("affect_categories", False)
                pattern = payload.get("pattern")
                
                # Apply to single channel
                if target_channel_id and target_channel_id != "all":
                    chan = guild.get_channel(int(target_channel_id))
                    if not chan: 
                        TASK_PROGRESS[t_id] = {"status": "error", "message": "Channel not found"}
                        return
                    base_name = custom_name if custom_name else chan.name.replace("-", " ")
                    base_name = fonts.clean_styled_string(base_name)
                    new_name = fonts.apply_font_to_string(base_name, font_id)
                    if pattern:
                        if "{word}" in pattern:
                            new_name = pattern.replace("{word}", new_name)
                        elif "{char}" in pattern:
                            new_name = "".join([pattern.replace("{char}", c) if c != " " else " " for c in new_name])
                    if isinstance(chan, discord.TextChannel):
                        new_name = new_name.replace(" ", "-")
                    await chan.edit(name=new_name)
                    TASK_PROGRESS[t_id] = {"status": "completed", "progress": 1, "total": 1, "message": f"Successfully renamed channel to '{new_name}'!"}
                    return

                # Apply to whole server
                total_cats = len(guild.categories) if affect_categories else 0
                total_chans = len([c for c in guild.channels if not isinstance(c, discord.CategoryChannel)])
                total_items = total_cats + total_chans
                TASK_PROGRESS[t_id]["total"] = total_items
                
                processed = 0
                if affect_categories:
                    for cat in guild.categories:
                        TASK_PROGRESS[t_id]["message"] = f"Renaming category: {cat.name}"
                        clean_name = cat.name.replace("-", " ")
                        clean_name = fonts.clean_styled_string(clean_name)
                        new_name = fonts.apply_font_to_string(clean_name, font_id)
                        if pattern:
                            if "{word}" in pattern:
                                new_name = pattern.replace("{word}", new_name)
                            elif "{char}" in pattern:
                                new_name = "".join([pattern.replace("{char}", c) if c != " " else " " for c in new_name])
                        if new_name != cat.name:
                            await cat.edit(name=new_name)
                            await asyncio.sleep(0.5)
                        processed += 1
                        TASK_PROGRESS[t_id]["progress"] = processed

                for chan in guild.channels:
                    if not isinstance(chan, discord.CategoryChannel):
                        TASK_PROGRESS[t_id]["message"] = f"Renaming channel: {chan.name}"
                        clean_name = chan.name.replace("-", " ")
                        clean_name = fonts.clean_styled_string(clean_name)
                        new_name = fonts.apply_font_to_string(clean_name, font_id)
                        if pattern:
                            if "{word}" in pattern:
                                new_name = pattern.replace("{word}", new_name)
                            elif "{char}" in pattern:
                                new_name = "".join([pattern.replace("{char}", c) if c != " " else " " for c in new_name])
                        if new_name != chan.name:
                            if isinstance(chan, discord.TextChannel):
                                new_name = new_name.replace(" ", "-")
                            await chan.edit(name=new_name)
                            await asyncio.sleep(0.5)
                        processed += 1
                        TASK_PROGRESS[t_id]["progress"] = processed

                TASK_PROGRESS[t_id] = {"status": "completed", "progress": total_items, "total": total_items, "message": f"Successfully applied font style '{font_id}'!"}
            except Exception as e:
                TASK_PROGRESS[t_id] = {"status": "error", "message": str(e)}

        asyncio.run_coroutine_threadsafe(apply_font(task_id), bot.loop)
        return jsonify({"success": True, "task_id": task_id}), 200

    elif action == "server_apply_layout":
        layout = payload.get("layout", {})
        task_id = str(uuid.uuid4())
        
        chan_updates = layout.get("channels", {})
        total_updates = len(chan_updates)
        TASK_PROGRESS[task_id] = {"status": "running", "progress": 0, "total": total_updates, "message": "Starting permission updates..."}
        
        async def apply_layout(t_id):
            try:
                guild = bot.get_guild(int(guild_id))
                if not guild:
                    TASK_PROGRESS[t_id] = {"status": "error", "message": "Guild not found"}
                    return
                
                processed = 0
                for chan_id, chan_data in chan_updates.items():
                    chan = guild.get_channel(int(chan_id))
                    if not chan: 
                        processed += 1
                        continue
                    
                    TASK_PROGRESS[t_id]["message"] = f"Updating permissions for: {chan.name}"
                    
                    overwrites = chan.overwrites
                    # Apply public/private
                    if chan_data.get("public"):
                        if guild.default_role in overwrites:
                            overwrites[guild.default_role].read_messages = None
                    else:
                        if guild.default_role not in overwrites:
                            overwrites[guild.default_role] = discord.PermissionOverwrite()
                        overwrites[guild.default_role].read_messages = False
                        
                    # Apply roles
                    allowed_roles = chan_data.get("roles", [])
                    for role_id in allowed_roles:
                        role = guild.get_role(int(role_id))
                        if role:
                            if role not in overwrites:
                                overwrites[role] = discord.PermissionOverwrite()
                            overwrites[role].read_messages = True
                            
                    await chan.edit(overwrites=overwrites)
                    await asyncio.sleep(0.5)
                    processed += 1
                    TASK_PROGRESS[t_id]["progress"] = processed
                    
                TASK_PROGRESS[t_id] = {"status": "completed", "progress": total_updates, "total": total_updates, "message": "Server layout permissions successfully updated!"}
            except Exception as e:
                TASK_PROGRESS[t_id] = {"status": "error", "message": str(e)}
                
        asyncio.run_coroutine_threadsafe(apply_layout(task_id), bot.loop)
        return jsonify({"success": True, "task_id": task_id}), 200

@app.route("/api/guild/<guild_id>/custom_commands", methods=["PATCH"])
def api_guild_custom_commands(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    payload = request.get_json()
    payload.pop("category", None)
    
    trigger_word = str(payload.get("cc_trigger", "")).strip().lower()
    if not trigger_word:
        return jsonify({"success": False, "error": "Trigger word is required."}), 400
        
    db_payload = {
        "guild_id": guild_id,
        "trigger_word": trigger_word,
        "response_text": payload.get("cc_response", ""),
        "permission_level": payload.get("cc_permission", "Everyone"),
        "image_url": payload.get("cc_image") or None,
        "gif_url": payload.get("cc_gif") or None
    }
    
    try:
        # Update if exists, else insert
        resp = db_client.table("custom_commands").select("*").eq("guild_id", guild_id).eq("trigger_word", trigger_word).execute()
        if resp.data:
            db_client.table("custom_commands").update(db_payload).eq("guild_id", guild_id).eq("trigger_word", trigger_word).execute()
        else:
            db_client.table("custom_commands").insert(db_payload).execute()
            
        db_client.clear_guild_cache(guild_id)
        
        return jsonify({"success": True, "message": "Custom command saved successfully!"}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/custom_commands", methods=["GET"])
def api_guild_get_custom_commands(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        resp = db_client.table("custom_commands").select("*").eq("guild_id", guild_id).order("trigger_word").execute()
        return jsonify({"success": True, "commands": resp.data or []}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/custom_commands/<path:trigger_word>", methods=["DELETE"])
def api_guild_delete_custom_command(guild_id, trigger_word):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    trigger_word = trigger_word.strip().lower()
    try:
        db_client.table("custom_commands").delete().eq("guild_id", guild_id).eq("trigger_word", trigger_word).execute()
        db_client.clear_guild_cache(guild_id)
        
        return jsonify({"success": True, "message": f"Custom command '{trigger_word}' deleted successfully!"}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/giveaways", methods=["PATCH"])
def api_guild_giveaways(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    payload = request.get_json()
    payload.pop("category", None)
    
    # Get user info from token to set host_id
    token = _get_discord_token()
    user_id = "unknown"
    if token:
        try:
            user_data = get_user_info(token)
            user_id = user_data.get("id", "unknown")
        except:
            pass

    import uuid
    import datetime
    import json
    
    db_id = str(uuid.uuid4())
    
    # Parse Timing
    start_time = None
    if payload.get("gw_use_dates"):
        start_str = payload.get("gw_start_time")
        end_str = payload.get("gw_end_time")
        if start_str:
            if "T" in start_str and not start_str.endswith("Z") and "+" not in start_str:
                start_time = f"{start_str}:00Z"
            else:
                start_time = start_str
        if end_str:
            if "T" in end_str and not end_str.endswith("Z") and "+" not in end_str:
                end_time = f"{end_str}:00Z"
            else:
                end_time = end_str
        else:
            duration_hours = int(payload.get("gw_duration", 24))
            end_time = (datetime.datetime.utcnow() + datetime.timedelta(hours=duration_hours)).isoformat() + "Z"
    else:
        duration_hours = int(payload.get("gw_duration", 24))
        end_time = (datetime.datetime.utcnow() + datetime.timedelta(hours=duration_hours)).isoformat() + "Z"

    # Deserialize role list & embed settings
    allowed_roles = []
    allowed_roles_str = payload.get("gw_allowed_roles")
    if allowed_roles_str:
        try:
            allowed_roles = json.loads(allowed_roles_str) if isinstance(allowed_roles_str, str) else allowed_roles_str
        except:
            allowed_roles = []
            
    embed_config = {}
    embed_config_str = payload.get("gw_embed_config")
    if embed_config_str:
        try:
            embed_config = json.loads(embed_config_str) if isinstance(embed_config_str, str) else embed_config_str
        except:
            embed_config = {}

    if isinstance(embed_config, dict):
        embed_config["participants"] = []

    db_payload = {
        "id": db_id,
        "guild_id": guild_id,
        "channel_id": payload.get("gw_channel_id"),
        "message_id": "pending",
        "host_id": user_id,
        "prize": payload.get("gw_prize"),
        "winners_count": int(payload.get("gw_winners", 1)),
        "start_time": start_time,
        "end_time": end_time,
        "restrict_roles_enabled": bool(payload.get("gw_restrict_roles_enabled", False)),
        "allowed_roles": allowed_roles,
        "roles_mode": payload.get("gw_roles_mode", "any"),
        "roles_reverse": bool(payload.get("gw_roles_reverse", False)),
        "animation_style": payload.get("gw_animation_style", "scrolling_wheel"),
        "embed_config": embed_config
    }
    
    try:
        db_client.table("giveaways").insert(db_payload).execute()
        
        # Trigger the bot to schedule the giveaway
        from src.bot.engine import bot
        cog = bot.get_cog("Giveaways")
        if cog:
            import asyncio
            asyncio.run_coroutine_threadsafe(cog.start_dashboard_giveaway(db_id), bot.loop)
            
        return jsonify({"success": True, "message": "Giveaway successfully created and scheduled! [GIVEAWAY]"}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/guild/<guild_id>/channels")
def api_guild_channels(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    
    from src import config
    from src.bot.engine import bot
    
    guild = None
    if bot and bot.is_ready():
        guild = bot.get_guild(int(guild_id))
        
    if guild:
        channels = [{"id": str(c.id), "name": c.name, "type": str(c.type)} for c in guild.channels]
        return jsonify(channels)
        
    if getattr(config, 'BYPASS_DISCORD', False):
        return jsonify([
            {"id": "100000000000000001", "name": "welcome", "type": "text"},
            {"id": "100000000000000002", "name": "general", "type": "text"},
            {"id": "100000000000000003", "name": "bot-commands", "type": "text"},
            {"id": "100000000000000004", "name": "mod-logs", "type": "text"},
            {"id": "200000000000000001", "name": "Lounge", "type": "voice"},
            {"id": "200000000000000002", "name": "Join to Create VC", "type": "voice"},
            {"id": "200000000000000003", "name": "Music VC", "type": "voice"},
            {"id": "300000000000000001", "name": "Information", "type": "category"},
            {"id": "300000000000000002", "name": "Text Channels", "type": "category"},
            {"id": "300000000000000003", "name": "Voice Channels", "type": "category"},
        ])
    return jsonify([])

@app.route("/api/guild/<guild_id>/roles")
def api_guild_roles(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
        
    from src import config
    from src.bot.engine import bot
    
    guild = None
    if bot and bot.is_ready():
        guild = bot.get_guild(int(guild_id))
        
    if guild:
        roles = [
            {"id": str(r.id), "name": r.name, "color": str(r.color), "managed": bool(r.managed), "position": int(r.position)}
            for r in sorted(guild.roles, key=lambda role: role.position, reverse=True)
            if not r.is_default() and not r.managed
        ]
        return jsonify(roles)
        
    if getattr(config, 'BYPASS_DISCORD', False):
        return jsonify([
            {"id": "900000000000000001", "name": "Admin", "color": "#ff2d55"},
            {"id": "900000000000000002", "name": "Moderator", "color": "#0affe4"},
            {"id": "900000000000000003", "name": "DJ", "color": "#c9a84c"},
            {"id": "900000000000000004", "name": "Muted", "color": "#6b7280"},
        ])
    return jsonify([])

@app.route("/api/guild/logs")
def api_guild_logs():
    if not verify_session():
        return jsonify({"error": "unauthorized"}), 401
    session_gid = _session_data().get("guild_id")
    if session_gid and not authorize_guild(str(session_gid)):
        return jsonify({"error": "forbidden"}), 403
    
    guild_id, _ = get_session_guild_context()
    if not guild_id:
        return jsonify({"logs": []})
        
    logs = db_client.get_protection_logs(guild_id, limit=50)
    return jsonify({"logs": logs})

@app.route("/api/status")
def api_status():
    from src.bot.engine import bot
    import math
    ready = bot.is_ready() if bot else False
    
    latency_ms = "N/A"
    if ready and bot.latency and not math.isinf(bot.latency):
        latency_ms = f"{round(bot.latency * 1000)}ms"
        
    return jsonify({
        "status": "online" if ready else "offline",
        "latency": latency_ms,
        "guilds": len(bot.guilds) if ready else 0,
        "users": len(bot.users) if ready else 0
    })

def get_telemetry_summary():
    """Calculate and return telemetry metrics."""
    uptime_sec = int(time.time() - START_TIME)
    h, rem = divmod(uptime_sec, 3600)
    m, s = divmod(rem, 60)
    formatted_uptime = f"{h:02d}h {m:02d}m {s:02d}s"
    
    registry = load_telemetry()
    total_pings = sum(info.get("ping_count", 0) for info in registry.values())
    
    nodes_list = []
    now = datetime.datetime.utcnow()
    active_count = 0
    
    for url, info in registry.items():
        last_seen_str = info.get("last_seen")
        status = "offline"
        
        if last_seen_str:
            try:
                clean_time = last_seen_str
                if clean_time.endswith("Z"):
                    clean_time = clean_time[:-1]
                dt = datetime.datetime.fromisoformat(clean_time)
                diff = (now - dt).total_seconds()
                if diff < 90:
                    status = "online"
                    active_count += 1
            except Exception as e:
                logger.error(f"Error parsing date {last_seen_str}: {e}")
                
        nodes_list.append({
            "node_url": url,
            "label": info.get("label", "PEER NODE"),
            "last_seen": last_seen_str or "Never",
            "ping_count": info.get("ping_count", 0),
            "status": status,
            "peers": info.get("peers", [])
        })
        
    # Sort nodes: online first, then by ping count desc, then url
    nodes_list.sort(key=lambda x: (x["status"] != "online", -x["ping_count"], x["node_url"]))
    
    return {
        "uptime": formatted_uptime,
        "total_pings": total_pings,
        "nodes": nodes_list,
        "node_count": len(nodes_list),
        "active_count": active_count
    }

def ping_single_peer(ping_url, headers, base_url):
    """Pings a single peer and processes its response."""
    import urllib.request
    try:
        req = urllib.request.Request(ping_url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            body = response.read().decode('utf-8', errors='ignore')
            if response.status == 200:
                registry = load_telemetry()
                now_iso = datetime.datetime.utcnow().isoformat() + "Z"
                if base_url in registry:
                    registry[base_url]["last_seen"] = now_iso
                    registry[base_url]["is_active"] = True
                    
                if body:
                    try:
                        data = json.loads(body)
                        if isinstance(data, dict) and "peers" in data:
                            for peer in data["peers"]:
                                peer = peer.strip().rstrip("/")
                                if peer and peer not in registry:
                                    registry[peer] = {
                                        "node_url": peer,
                                        "label": "GOSSIP DISCOVERED",
                                        "last_seen": None,
                                        "ping_count": 0,
                                        "peers": [],
                                        "is_active": True
                                    }
                    except:
                        pass
                save_telemetry(registry)
    except Exception:
        pass

def background_ping_loop():
    """Background thread that pings registered peers to maintain mesh activity."""
    import threading
    time.sleep(15)  # Wait for startup
    while True:
        try:
            registry = load_telemetry()
            if not registry:
                time.sleep(30)
                continue
                
            self_url = config.SELF_URL or config.AWAKE_URL
            active_peers = [url for url, info in registry.items() if info.get("is_active", True)]
            
            headers = {
                "User-Agent": "Kaizer-Telemetry-Node/2.0 (Windows; P2P-Mesh)",
            }
            if self_url:
                headers["X-Awake-URL"] = self_url
                
            peers_list = [p for p in active_peers if p != self_url]
            if peers_list:
                headers["X-Peers"] = ",".join(peers_list)
                
            for url in registry.keys():
                if self_url and url == self_url:
                    continue
                ping_url = url
                if ping_url.count('/') == 2:
                    ping_url += "/hook.html"
                
                t = threading.Thread(target=ping_single_peer, args=(ping_url, headers, url), daemon=True)
                t.start()
        except Exception as e:
            logger.error(f"Error in background ping loop: {e}")
        time.sleep(30)

# Start background ping thread
import threading
threading.Thread(target=background_ping_loop, daemon=True, name="TelemetryPingLoop").start()

@app.route("/hook.html", methods=["GET", "POST"])
@app.route("/hook", methods=["GET", "POST"])
@app.route("/api/hook", methods=["GET", "POST"])
def awake_hook():
    # If requests are arriving, we can dynamically detect and set SELF_URL if not set
    host = request.headers.get("Host")
    if host and not host.startswith("localhost") and not host.startswith("127.0.0.1"):
        scheme = request.scheme or "https"
        detected_url = f"{scheme}://{host}"
        if not config.SELF_URL and not config.AWAKE_URL:
            config.SELF_URL = detected_url

    awake_url = request.headers.get("X-Awake-URL") or request.args.get("awake_url")
    peers_raw = request.headers.get("X-Peers") or request.args.get("peers")
    
    is_json = (
        awake_url is not None or 
        request.headers.get("Accept") == "application/json" or 
        request.args.get("format") == "json" or 
        request.method == "POST"
    )
    
    if awake_url:
        register_awake_heartbeat(awake_url, peers_raw)
        
    cors_headers = {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type, X-Awake-URL, X-Peers',
    }
    
    if request.method == 'OPTIONS':
        resp = make_response('', 204)
        for k, v in cors_headers.items():
            resp.headers[k] = v
        return resp
        
    if is_json:
        registry = load_telemetry()
        peers_list = [url for url, info in registry.items() if info.get("is_active", True)]
        self_url = config.SELF_URL or config.AWAKE_URL or request.host_url.rstrip("/")
        if self_url not in peers_list:
            peers_list.append(self_url)
            
        resp = jsonify({
            "status": "pulse received",
            "node": "KAIZER-PULSE",
            "peers": peers_list
        })
        for k, v in cors_headers.items():
            resp.headers[k] = v
        return resp
        
    telemetry_data = get_telemetry_summary()
    return render_template("hook.html", **telemetry_data)

@app.route("/api/awake/status", methods=["GET"])
def awake_status_api():
    cors_headers = {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET',
        'Access-Control-Allow-Headers': 'Content-Type',
    }
    resp = jsonify(get_telemetry_summary())
    for k, v in cors_headers.items():
        resp.headers[k] = v
    return resp

@app.route("/health")
def health_check():
    from src.bot.engine import bot
    bot_ready = bot.is_ready() if bot else False
    return jsonify({"web": "healthy", "bot": "online" if bot_ready else "connecting"})

# ---------------------------------------------------------------------------
# Run the development server (only when invoked directly)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info(f"Starting Flask dashboard on http://{config.HOST}:{config.PORT}")
    app.run(host=config.HOST, port=config.PORT, debug=False)

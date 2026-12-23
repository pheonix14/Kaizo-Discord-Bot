"""Standalone Flask Control Panel for Kaizo Bot (`kserver/`).

Deployable directly to Vercel (`api/index.py`) or Render (`gunicorn app:app`)
with only `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` / `SUPABASE_SECRET_KEY`
in host environment variables. All other settings/secrets load from Supabase `k_config`.
"""

import datetime
import getpass
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import httpx
from flask import Flask, jsonify, make_response, redirect, render_template, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix

KSERVER_ROOT = Path(__file__).resolve().parent
if str(KSERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(KSERVER_ROOT))

import config  # noqa: E402
import db  # noqa: E402
import discord_rest  # noqa: E402
import fonts  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("kaizo_kserver.app")

app = Flask(
    __name__,
    template_folder=str(KSERVER_ROOT / "templates"),
    static_folder=str(KSERVER_ROOT / "static"),
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

if config.FLASK_SECRET_KEY:
    app.secret_key = config.FLASK_SECRET_KEY
elif not config.is_cloud_runtime():
    logger.warning("FLASK_SECRET_KEY not set in k_config/env; using temporary local dev secret.")
    app.secret_key = secrets.token_hex(32)
else:
    logger.critical("FLASK_SECRET_KEY is not set in k_config or host env; signed sessions will fail closed.")

SESSION_MAX_AGE = 30 * 24 * 3600
START_TIME = time.time()
TELEMETRY_FILE = (
    "/tmp/kaizo_awake_telemetry.json"
    if os.getenv("VERCEL")
    else str(KSERVER_ROOT / "awake_telemetry.json")
)


def _get_serializer() -> Optional[URLSafeTimedSerializer]:
    secret = config.FLASK_SECRET_KEY
    if not secret:
        if config.is_cloud_runtime():
            return None
        secret = app.secret_key
    if not secret:
        return None
    return URLSafeTimedSerializer(secret, salt="kaizo-kserver-session")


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


def _clear_cookie_flags(resp, name: str) -> None:
    is_https = _is_https_request()
    resp.delete_cookie(
        name,
        samesite="None" if is_https else "Lax",
        secure=is_https,
    )


@app.context_processor
def inject_globals():
    def get_invite_url(_req=None):
        client_id = config.DISCORD_APP_ID or "1507250208495505478"
        return (
            f"https://discord.com/oauth2/authorize?client_id={client_id}"
            "&permissions=8&scope=bot%20applications.commands"
        )

    return dict(get_invite_url=get_invite_url)


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def load_telemetry() -> Dict[str, Any]:
    """Load awake telemetry from Supabase first so Render/Vercel containers don't serve stale disk cache."""
    try:
        resp = db.table("awake_telemetry").select("*").execute()
        if resp.data:
            data: Dict[str, Any] = {}
            for row in resp.data:
                data[row["node_url"]] = {
                    "node_url": row["node_url"],
                    "label": row.get("label") or "",
                    "last_seen": row.get("last_seen"),
                    "ping_count": row.get("ping_count", 0),
                    "peers": row.get("peers") or [],
                    "is_active": row.get("is_active", True),
                }
            try:
                with open(TELEMETRY_FILE, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
            except OSError:
                pass
            return data
    except Exception as exc:
        logger.warning(f"Could not load telemetry from Supabase: {exc}")

    if not os.getenv("VERCEL") and os.path.exists(TELEMETRY_FILE):
        try:
            with open(TELEMETRY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.error(f"Failed to read local telemetry file: {exc}")
    return {}


def save_telemetry(data: Dict[str, Any]) -> None:
    try:
        with open(TELEMETRY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass

    try:
        for node_url, info in data.items():
            db_payload = {
                "node_url": node_url,
                "label": info.get("label", ""),
                "last_seen": info.get("last_seen"),
                "ping_count": info.get("ping_count", 0),
                "peers": info.get("peers", []),
                "is_active": info.get("is_active", True),
            }
            db.table("awake_telemetry").upsert(db_payload).execute()
    except Exception as exc:
        logger.warning(f"Failed to sync telemetry to Supabase: {exc}")


def register_awake_heartbeat(node_url: str, peers_raw: Optional[str]) -> None:
    if not node_url:
        return
    node_url = node_url.strip().rstrip("/")
    if not node_url.startswith("http"):
        node_url = "https://" + node_url

    inbound_peers: List[str] = []
    if peers_raw:
        for p in peers_raw.split(","):
            p = p.strip().rstrip("/")
            if p:
                if not p.startswith("http"):
                    p = "https://" + p
                inbound_peers.append(p)

    registry = load_telemetry()
    now_iso = _utc_iso()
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
            "is_active": True,
        }

    for peer in inbound_peers:
        if peer not in registry:
            registry[peer] = {
                "node_url": peer,
                "label": "DISCOVERED PEER",
                "last_seen": None,
                "ping_count": 0,
                "peers": [],
                "is_active": True,
            }
    save_telemetry(registry)


def get_redirect_uri() -> str:
    if config.DISCORD_REDIRECT_URI:
        return config.DISCORD_REDIRECT_URI.rstrip("/")
    if config.HOST_URL:
        return config.HOST_URL.rstrip("/") + "/callback"
    return f"{request.scheme}://{request.host}/callback"


ALLOWED_COMMAND_CONFIG_FIELDS = {"enabled", "permission_level", "cooldown", "allowed_channels", "allowed_roles"}
_ADMIN_GUILDS_CACHE: Dict[str, Tuple[float, set]] = {}


def verify_session() -> bool:
    if config.BYPASS_DISCORD:
        return True
    data = unsign_session(request.cookies.get("session"))
    if not data:
        return False
    expires = data.get("expires")
    if not expires or time.time() > float(expires):
        return False
    return True


def _session_data() -> Dict[str, Any]:
    return unsign_session(request.cookies.get("session")) or {}


def _get_discord_token() -> Optional[str]:
    if config.BYPASS_DISCORD:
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
    if config.BYPASS_DISCORD:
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


def get_user_info(token: Optional[str]) -> Dict[str, Any]:
    if config.BYPASS_DISCORD:
        return {"id": "123456789012345678", "username": "BypassUser", "discriminator": "0000", "avatar": None}
    resp = httpx.get("https://discord.com/api/users/@me", headers={"Authorization": f"Bearer {token}"}, timeout=10)
    resp.raise_for_status()
    return resp.json()


def get_user_guilds(token: Optional[str]) -> List[Dict[str, Any]]:
    if config.BYPASS_DISCORD:
        guilds = []
        try:
            db_resp = db.table("guild_settings").select("guild_id").execute()
            for item in db_resp.data or []:
                gid = item.get("guild_id")
                guilds.append({"id": str(gid), "name": f"Kaizer Server {gid}", "icon": None, "permissions": "8"})
        except Exception:
            pass
        if not guilds:
            guilds.append({"id": "123456789012345678", "name": "Kaizer Mock Guild", "icon": None, "permissions": "8"})
        return guilds
    resp = httpx.get(
        "https://discord.com/api/users/@me/guilds",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


def get_session_guild_context():
    session_data = _session_data()
    guild_id = session_data.get("guild_id")
    if guild_id and not authorize_guild(str(guild_id)):
        return None, None
    guild_name = None
    if guild_id:
        guild = discord_rest.get_guild(str(guild_id))
        if guild:
            guild_name = guild.get("name")
    return guild_id, guild_name


def _get_remote_bot_status() -> Dict[str, Any]:
    """Read live Wispbyte bot heartbeat from `k_awake_telemetry` (`bot://wispbyte`)."""
    try:
        resp = db.table("awake_telemetry").select("*").eq("node_url", "bot://wispbyte").execute()
        if not resp.data:
            return {"status": "offline", "latency": "N/A", "guilds": 0, "users": 0}
        row = resp.data[0]
        last_seen_str = row.get("last_seen")
        online = False
        if last_seen_str and row.get("is_active", True):
            try:
                clean = last_seen_str.replace("Z", "+00:00")
                last_dt = datetime.datetime.fromisoformat(clean)
                age = (datetime.datetime.now(datetime.timezone.utc) - last_dt).total_seconds()
                online = age < 180
            except Exception:
                online = bool(row.get("is_active", False))

        metrics: Dict[str, str] = {}
        for item in row.get("peers") or []:
            if isinstance(item, str) and ":" in item:
                k, v = item.split(":", 1)
                metrics[k] = v

        return {
            "status": "online" if online else "offline",
            "latency": metrics.get("latency", "N/A"),
            "guilds": int(metrics.get("guilds", 0)) if str(metrics.get("guilds", "")).isdigit() else 0,
            "users": int(metrics.get("users", 0)) if str(metrics.get("users", "")).isdigit() else 0,
        }
    except Exception:
        return {"status": "offline", "latency": "N/A", "guilds": 0, "users": 0}


_STATIC_PREFIX_COMMANDS = [
    {
        "category": "Defense & Security",
        "commands": [
            {"name": "k4", "syntax": "k4 status", "desc": "Inspect and configure K4 Defence anti-nuke & automod.", "subcommands": []},
            {"name": "whitelist", "syntax": "whitelist <add|remove|list> <@user>", "desc": "Manage trusted staff immune to anti-nuke actions.", "subcommands": []},
        ],
    },
    {
        "category": "Moderation",
        "commands": [
            {"name": "ban", "syntax": "ban <@user> [reason]", "desc": "Ban a member from the server.", "subcommands": []},
            {"name": "kick", "syntax": "kick <@user> [reason]", "desc": "Kick a member from the server.", "subcommands": []},
            {"name": "mute", "syntax": "mute <@user> [duration]", "desc": "Mute a member.", "subcommands": []},
            {"name": "purge", "syntax": "purge <amount>", "desc": "Bulk delete recent messages.", "subcommands": []},
        ],
    },
    {
        "category": "Economy & Leveling",
        "commands": [
            {"name": "balance", "syntax": "balance [@user]", "desc": "View wallet and bank coins.", "subcommands": []},
            {"name": "daily", "syntax": "daily", "desc": "Claim daily economy reward.", "subcommands": []},
            {"name": "shop", "syntax": "shop", "desc": "View server shop items.", "subcommands": []},
            {"name": "rank", "syntax": "rank [@user]", "desc": "View current XP and level.", "subcommands": []},
        ],
    },
    {
        "category": "Utility & Community",
        "commands": [
            {"name": "giveaway", "syntax": "giveaway start <duration> <winners> <prize>", "desc": "Start and manage giveaways.", "subcommands": []},
            {"name": "vc", "syntax": "vc <lock|unlock|limit|claim>", "desc": "Manage your temporary voice channel.", "subcommands": []},
            {"name": "cc", "syntax": "cc <add|remove|list>", "desc": "Manage custom trigger commands.", "subcommands": []},
        ],
    },
]


# ---------------------------------------------------------------------------
# UI Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    user = None
    if verify_session():
        token = _get_discord_token()
        if token:
            try:
                user = get_user_info(token)
            except Exception as exc:
                logger.warning(f"Failed to get user info: {exc}")
    return render_template("index.html", user=user)


@app.route("/login")
def login():
    if config.BYPASS_DISCORD:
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
        return resp

    if not config.DISCORD_APP_ID or not config.DISCORD_CLIENT_SECRET or not _get_serializer():
        return "Control panel OAuth/session secrets are missing from k_config.", 500

    state = secrets.token_urlsafe(16)
    params = {
        "client_id": config.DISCORD_APP_ID,
        "redirect_uri": get_redirect_uri(),
        "response_type": "code",
        "scope": "identify guilds",
        "state": state,
    }
    resp = make_response(redirect(f"https://discord.com/api/oauth2/authorize?{urlencode(params)}"))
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
        return "Invalid or tampered state cookie", 400
    expires = payload.get("expires")
    if not expires or time.time() > float(expires):
        return "OAuth state expired", 400
    if payload.get("state") != state:
        return "State mismatch", 400

    data = {
        "client_id": config.DISCORD_APP_ID,
        "client_secret": config.DISCORD_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": get_redirect_uri(),
    }
    token_resp = httpx.post(
        "https://discord.com/api/oauth2/token",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    try:
        token_resp.raise_for_status()
    except httpx.HTTPStatusError:
        try:
            error_body = token_resp.json()
        except Exception:
            error_body = {}
        if error_body.get("error") == "invalid_client":
            logger.error("Discord rejected the configured OAuth client credentials.")
            secret = getpass.getpass("Enter the current Discord OAuth client secret for app "
                                      f"{config.DISCORD_APP_ID}: ").strip()
            if not secret:
                return "Discord OAuth client secret was not provided.", 400
            config._save_local_env({"DISCORD_CLIENT_SECRET": secret})
            try:
                config.get_supabase_client().table("k_config").upsert(
                    {"key": "DISCORD_CLIENT_SECRET", "value": secret},
                    on_conflict="key",
                ).execute()
            except Exception as exc:
                logger.warning(f"Could not update DISCORD_CLIENT_SECRET in Supabase: {exc}")
            config.DISCORD_CLIENT_SECRET = secret
            return "Discord OAuth client secret updated. Please retry Login with Discord.", 400
        return f"Discord API Error: {token_resp.text}", 400

    access_token = token_resp.json()["access_token"]
    user_id = ""
    admin_guilds: Optional[List[str]] = None
    admin_guilds_truncated = False
    try:
        user = get_user_info(access_token)
        user_id = str(user.get("id") or "")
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
        logger.warning(f"Failed fetching user/guilds during OAuth callback: {exc}")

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
    for cookie in ("session", "discord_token", "oauth_state"):
        _clear_cookie_flags(resp, cookie)
    return resp


@app.route("/dashboard")
def dashboard():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
        guilds = get_user_guilds(token)
        bot_guilds = discord_rest.get_bot_guild_ids()
        filtered_guilds = []
        for g in guilds:
            perms = int(g.get("permissions", 0))
            if (perms & 0x20) == 0x20 or (perms & 0x8) == 0x8:
                g["bot_in_guild"] = str(g["id"]) in bot_guilds
                filtered_guilds.append(g)
        user["guilds"] = filtered_guilds
    except Exception as exc:
        logger.error(f"Failed to fetch dashboard guilds: {exc}")
        return redirect("/login")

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
    except Exception as exc:
        logger.error(f"Failed to fetch user for server dashboard: {exc}")
        return redirect("/login")

    session_data = dict(_session_data() or {"expires": time.time() + SESSION_MAX_AGE})
    session_data["guild_id"] = str(guild_id)
    is_dev = config.is_developer(user.get("id"))
    resp = make_response(render_template("server.html", user=user, guild_id=guild_id, is_developer=is_dev))
    _set_cookie_flags(resp, "session", sign_session(session_data))
    return resp


@app.route("/logs")
def logs():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
    except Exception:
        return redirect("/login")
    guild_id, guild_name = get_session_guild_context()
    return render_template(
        "logs.html",
        user=user,
        guild_id=guild_id,
        guild_name=guild_name,
        is_developer=config.is_developer(user.get("id")),
    )


@app.route("/help")
def help_page():
    if not verify_session():
        return redirect("/login")
    token = _get_discord_token()
    try:
        user = get_user_info(token)
    except Exception:
        return redirect("/login")

    guild_id, guild_name = get_session_guild_context()
    guild_prefix = "k!"
    if guild_id:
        settings = db.get_guild_settings(guild_id)
        guild_prefix = str(settings.get("prefix", "k!"))
        if "," in guild_prefix:
            guild_prefix = guild_prefix.split(",")[0].strip()

    return render_template(
        "help.html",
        user=user,
        guild_id=guild_id,
        guild_name=guild_name,
        is_developer=config.is_developer(user.get("id")),
        prefix_commands=_STATIC_PREFIX_COMMANDS,
        slash_commands=[],
        guild_prefix=guild_prefix,
    )


# ---------------------------------------------------------------------------
# JSON API Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/me")
def api_me():
    if not verify_session():
        return jsonify({"error": "unauthorized"}), 401
    token = _get_discord_token()
    try:
        return jsonify(get_user_info(token))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/logs")
def api_guild_logs_id(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    try:
        resp = (
            db.table("protection_logs")
            .select("*")
            .eq("guild_id", guild_id)
            .order("created_at", desc=True)
            .limit(50)
            .execute()
        )
        return jsonify(resp.data or [])
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/me/guilds")
def api_me_guilds():
    if not verify_session():
        return jsonify({"error": "unauthorized"}), 401
    token = _get_discord_token()
    try:
        guilds = get_user_guilds(token)
        bot_guilds = discord_rest.get_bot_guild_ids()
        filtered_guilds = []
        for g in guilds:
            perms = int(g.get("permissions", 0))
            is_admin = (perms & 0x20) == 0x20 or (perms & 0x8) == 0x8
            if is_admin:
                g["is_admin"] = True
                g["bot_in_guild"] = str(g["id"]) in bot_guilds
                filtered_guilds.append(g)
        return jsonify(filtered_guilds)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/guild/<guild_id>")
def api_guild(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    resp = db.table("guild_configs").select("*").eq("guild_id", guild_id).execute()
    return jsonify(resp.data[0] if resp.data else {})


@app.route("/api/guild/<guild_id>/commands")
def api_guild_commands(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    resp = db.table("command_configs").select("*").eq("guild_id", guild_id).execute()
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
        resp = db.table("command_configs").select("*").eq("guild_id", guild_id).eq("command_name", command_name).execute()
        if resp.data:
            res = db.table("command_configs").update(filtered).eq("guild_id", guild_id).eq("command_name", command_name).execute()
        else:
            insert_row = {**filtered, "guild_id": guild_id, "command_name": command_name}
            res = db.table("command_configs").insert(insert_row).execute()
        db.clear_guild_cache(guild_id)
        return jsonify(res.data or []), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


def _deploy_ticket_panel_rest(guild_id: str, channel_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Lock the ticket panel channel via Discord REST and post a fresh Open Ticket button."""
    ch_id = str(channel_id)
    ch_info = discord_rest.get_channel(ch_id)
    overwrites = ch_info.get("permission_overwrites") or []

    SEND_MESSAGES = 0x800
    SEND_MESSAGES_IN_THREADS = 0x4000000000
    ADD_REACTIONS = 0x40
    VIEW_CHANNEL = 0x400
    READ_MESSAGE_HISTORY = 0x10000
    lock_deny = SEND_MESSAGES | SEND_MESSAGES_IN_THREADS | ADD_REACTIONS

    ev = next((o for o in overwrites if str(o.get("id")) == str(guild_id)), {})
    ev_allow = (int(ev.get("allow") or 0) & ~lock_deny) | VIEW_CHANNEL | READ_MESSAGE_HISTORY
    ev_deny = (int(ev.get("deny") or 0) | lock_deny) & ~(VIEW_CHANNEL | READ_MESSAGE_HISTORY)
    discord_rest.edit_channel_permissions(ch_id, str(guild_id), allow=ev_allow, deny=ev_deny, overwrite_type=0)

    support_role_id = str(settings.get("ticket_support_role") or "").strip()
    if support_role_id.isdigit():
        sr = next((o for o in overwrites if str(o.get("id")) == support_role_id), {})
        sr_allow = int(sr.get("allow") or 0) | VIEW_CHANNEL | READ_MESSAGE_HISTORY
        sr_deny = int(sr.get("deny") or 0) & ~(VIEW_CHANNEL | READ_MESSAGE_HISTORY)
        discord_rest.edit_channel_permissions(ch_id, support_role_id, allow=sr_allow, deny=sr_deny, overwrite_type=0)

    try:
        recent_msgs = discord_rest.get_channel_messages(ch_id, limit=25)
        for msg in recent_msgs:
            if not (msg.get("author") or {}).get("bot"):
                continue
            has_ticket_btn = any(
                comp.get("custom_id") == "create_ticket"
                for row in (msg.get("components") or [])
                for comp in (row.get("components") or [])
            )
            if has_ticket_btn:
                try:
                    discord_rest.delete_message(ch_id, str(msg["id"]))
                except Exception:
                    pass
    except Exception:
        pass

    color_hex = str(settings.get("embed_color") or "#0affe4").lstrip("#")
    try:
        color_val = int(color_hex, 16)
    except ValueError:
        color_val = 0x0AFFE4

    desc = str(settings.get("ticket_panel_message") or "").strip()
    if not desc:
        desc = "Need help from our team? Click **Open Ticket** below to start a private support thread."

    embed = {"title": "🎫 Support Tickets", "description": desc, "color": color_val}
    components = [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 1,
                    "label": "Open Ticket",
                    "custom_id": "create_ticket",
                }
            ],
        }
    ]
    sent = discord_rest.send_message(ch_id, embeds=[embed], components=components)
    return {"message_id": str(sent.get("id", "")), "channel_name": ch_info.get("name", ch_id)}


def _read_warn_thresholds(guild_id: str) -> Dict[str, Any]:
    resp = db.table("guild_settings").select("warn_thresholds").eq("guild_id", guild_id).execute()
    if not resp.data:
        return {}
    warn_th = resp.data[0].get("warn_thresholds") or {}
    if isinstance(warn_th, str):
        try:
            warn_th = json.loads(warn_th)
        except Exception:
            warn_th = {}
    return warn_th if isinstance(warn_th, dict) else {}


@app.route("/api/guild/<guild_id>/settings", methods=["GET", "PATCH"])
def api_guild_settings(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err

    if request.method == "GET":
        resp = db.table("guild_settings").select("*").eq("guild_id", guild_id).execute()
        data = db.unpack_settings(resp.data[0] if resp.data else {})
        data["tempvc_join_channel"] = data.get("temp_vc_lobby") or ""
        data["tempvc_category"] = data.get("temp_vc_category") or ""
        data["tempvc_name_template"] = data.get("temp_vc_name_format") or "{user}'s Channel"
        data["tempvc_default_limit"] = data.get("temp_vc_limit") or 0
        data["mod_mute_role"] = data.get("mute_role") or ""
        data["music_dj_role"] = data.get("dj_role") or ""
        data["stats_interval_val"] = data.get("counter_refresh_interval") or 10
        warn_th = data.get("warn_thresholds")
        if isinstance(warn_th, dict) and isinstance(warn_th.get("tempvc"), dict):
            data["tempvc_enabled"] = warn_th["tempvc"].get("tempvc_enabled", data.get("temp_vc_lobby") is not None)
        else:
            data["tempvc_enabled"] = data.get("temp_vc_lobby") is not None

        log_events = data.get("log_events") or []
        if isinstance(log_events, str):
            log_events = [e.strip().strip('"') for e in log_events.strip("{}[]").split(",") if e.strip()]
        data["log_msg_del"] = "message_delete" in log_events
        data["log_msg_edit"] = "message_edit" in log_events
        data["log_mem_join"] = ("member_join" in log_events or "member_leave" in log_events)
        data["log_role_upd"] = "role_update" in log_events
        data["economy_enabled"] = True
        return jsonify(data)

    payload = request.get_json()
    if not payload:
        return jsonify({"success": False, "error": "Missing JSON"}), 400
    category = payload.pop("category", None)

    eco_keys = ["economy_enabled", "economy_currency_name", "economy_currency_emoji", "economy_daily", "economy_work_min", "economy_work_max"]
    is_eco_change = category in ["economy_general", "economy_shop_add"] or any(k in payload for k in eco_keys) or any(k.startswith("shop_") for k in payload)
    if is_eco_change:
        try:
            user_id = get_user_info(_get_discord_token()).get("id")
        except Exception:
            user_id = None
        if not config.is_developer(user_id):
            return jsonify({"success": False, "error": "Only the developer can modify economy settings."}), 403

    if category == "economy_shop_add":
        name = payload.get("shop_item_name")
        item_type = payload.get("shop_item_type", "item")
        if not name:
            return jsonify({"success": False, "error": "Item Name is required."}), 400
        try:
            price = int(payload.get("shop_item_price"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Price must be a valid number."}), 400

        role_id = None
        if item_type == "role":
            try:
                match = next((r for r in discord_rest.get_guild_roles(guild_id) if r["name"] == name), None)
                if match:
                    role_id = match["id"]
            except Exception:
                pass
        if db.add_shop_item({"guild_id": str(guild_id), "name": name, "price": price, "type": item_type, "role_id": role_id}):
            return jsonify({"success": True, "message": f"Added shop item '{name}' successfully!"}), 200
        return jsonify({"success": False, "error": "Failed to add shop item to database."}), 500

    eco_data = {k: payload.pop(k) for k in eco_keys if k in payload}
    if eco_data or category == "economy_general":
        eco_data["economy_enabled"] = True
        existing = _read_warn_thresholds(guild_id)
        existing["economy"] = eco_data
        payload["warn_thresholds"] = existing

    if category == "logging" or any(k in payload for k in ["log_msg_del", "log_msg_edit", "log_mem_join", "log_role_upd"]):
        log_events = []
        if payload.pop("log_msg_del", False):
            log_events.append("message_delete")
        if payload.pop("log_msg_edit", False):
            log_events.append("message_edit")
        if payload.pop("log_mem_join", False):
            log_events.extend(["member_join", "member_leave"])
        if payload.pop("log_role_upd", False):
            log_events.append("role_update")
        payload["log_events"] = log_events

    if category == "tempvc_setup" or any(k in payload for k in ["tempvc_enabled", "tempvc_join_channel", "tempvc_category", "tempvc_name_template", "tempvc_default_limit"]):
        enabled = payload.pop("tempvc_enabled", True)
        lobby = payload.pop("tempvc_join_channel", None)
        cat_id = payload.pop("tempvc_category", None)
        name_fmt = payload.pop("tempvc_name_template", None)
        limit = payload.pop("tempvc_default_limit", None)
        if lobby is not None:
            payload["temp_vc_lobby"] = lobby
        if cat_id is not None:
            payload["temp_vc_category"] = cat_id
        if name_fmt is not None:
            payload["temp_vc_name_format"] = name_fmt
        if limit is not None:
            try:
                payload["temp_vc_limit"] = int(limit)
            except (ValueError, TypeError):
                payload["temp_vc_limit"] = 0
        existing = _read_warn_thresholds(guild_id)
        existing["tempvc"] = {"tempvc_enabled": enabled}
        payload["warn_thresholds"] = existing

    if "mod_mute_role" in payload:
        payload["mute_role"] = payload.pop("mod_mute_role")
    if "music_dj_role" in payload:
        payload["dj_role"] = payload.pop("music_dj_role")
    if "stats_interval_val" in payload:
        try:
            payload["counter_refresh_interval"] = int(payload.pop("stats_interval_val"))
        except (ValueError, TypeError):
            payload["counter_refresh_interval"] = 10
        try:
            db.enqueue_bot_task(guild_id, "stats_interval_val", {"interval": payload["counter_refresh_interval"]})
        except Exception:
            pass

    music_keys = [
        "music_channel", "music_voice_channel", "music_djmode", "music_autoplay",
        "music_announce", "music_default_volume", "music_bassboost_level",
        "music_max_queue", "music_max_duration", "music_voteskip_enabled", "music_voteskip_percent",
        "filter_8d", "filter_bassboost", "filter_nightcore", "filter_vaporwave",
        "filter_karaoke", "filter_tremolo", "filter_vibrato", "filter_chipmunk",
        "filter_slowed", "filter_echo",
    ]
    music_data = {k: payload.pop(k) for k in music_keys if k in payload}
    if music_data or category == "music_general" or (category and category.startswith("music_")):
        existing = _read_warn_thresholds(guild_id)
        if not isinstance(existing.get("music"), dict):
            existing["music"] = {}
        existing["music"].update(music_data)
        payload["warn_thresholds"] = existing

    automod_keys = [
        "antilink_enabled", "antilink_whitelist", "antilink_exempt_roles",
        "antispam_enabled", "antispam_threshold", "antispam_action",
        "badwords_enabled", "badwords_list",
        "caps_enabled", "caps_percent",
    ]
    automod_data = {k: payload.pop(k) for k in automod_keys if k in payload}
    if automod_data or (category and category.startswith("automod_")):
        existing = payload.get("warn_thresholds") if isinstance(payload.get("warn_thresholds"), dict) else _read_warn_thresholds(guild_id)
        if not isinstance(existing.get("automod"), dict):
            existing["automod"] = {}
        existing["automod"].update(automod_data)
        payload["warn_thresholds"] = existing

    has_ticket_panel_field = "ticket_panel_channel" in payload
    ticket_panel_channel = payload.pop("ticket_panel_channel", None) if has_ticket_panel_field else None
    if has_ticket_panel_field or category == "tickets":
        existing = payload.get("warn_thresholds") if isinstance(payload.get("warn_thresholds"), dict) else _read_warn_thresholds(guild_id)
        if not isinstance(existing.get("tickets"), dict):
            existing["tickets"] = {}
        if has_ticket_panel_field:
            existing["tickets"]["ticket_panel_channel"] = ticket_panel_channel or None
        payload["warn_thresholds"] = existing
        if "ticket_limit" in payload:
            try:
                payload["ticket_limit"] = max(1, int(payload["ticket_limit"]))
            except (TypeError, ValueError):
                payload["ticket_limit"] = 1

    for key in ["level_roles", "level_permissions", "automod_rules", "admin_roles", "mod_roles"]:
        if key in payload and isinstance(payload[key], str):
            try:
                payload[key] = json.loads(payload[key])
            except Exception:
                pass

    valid_cols = {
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
        "temp_vc_name_format", "temp_vc_limit", "temp_vc_locked",
    }
    db_payload = {k: v for k, v in payload.items() if k in valid_cols}
    try:
        resp = db.table("guild_settings").select("guild_id").eq("guild_id", guild_id).execute()
        if resp.data:
            db.table("guild_settings").update(db_payload).eq("guild_id", guild_id).execute()
        else:
            db_payload["guild_id"] = guild_id
            db.table("guild_settings").insert(db_payload).execute()
        db.clear_guild_cache(guild_id)

        if category == "tickets" or has_ticket_panel_field:
            merged_settings = db.get_guild_settings(guild_id)
            panel_ch_id = str(merged_settings.get("ticket_panel_channel") or "").strip()
            if panel_ch_id and merged_settings.get("ticket_enabled") is not False:
                try:
                    deploy_res = _deploy_ticket_panel_rest(guild_id, panel_ch_id, merged_settings)
                    return jsonify({
                        "success": True,
                        "ticket_panel_deployed": True,
                        "channel_id": panel_ch_id,
                        "message_id": deploy_res.get("message_id"),
                        "message": f"Ticket settings saved! Locked #{deploy_res.get('channel_name', panel_ch_id)} and posted Open Ticket button.",
                    }), 200
                except Exception as deploy_exc:
                    logger.warning(f"Direct REST ticket panel deploy failed, queuing remote task: {deploy_exc}")
                    db.enqueue_bot_task(guild_id, "deploy_ticket_panel", {"ticket_panel_channel": panel_ch_id})

        return jsonify({"success": True, "message": f"{category.capitalize() + ' s' if category else 'S'}ettings saved successfully!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/shop_items", methods=["GET"])
def api_guild_shop_items(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    return jsonify(db.get_shop_items(guild_id))


@app.route("/api/guild/<guild_id>/shop_items/<path:item_name>", methods=["DELETE"])
def api_guild_delete_shop_item(guild_id, item_name):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        user_id = get_user_info(_get_discord_token()).get("id")
    except Exception:
        user_id = None
    if not config.is_developer(user_id):
        return jsonify({"success": False, "error": "Only the developer can delete shop items."}), 403
    if db.remove_shop_item(guild_id, item_name):
        return jsonify({"success": True, "message": f"Shop item '{item_name}' removed successfully!"}), 200
    return jsonify({"success": False, "error": f"Failed to remove shop item '{item_name}'."}), 500


def _send_welcome_or_goodbye_test(guild_id: str, is_join: bool):
    try:
        user_info = get_user_info(_get_discord_token())
    except Exception as exc:
        return jsonify({"success": False, "error": f"Failed to authenticate user: {exc}"}), 400

    settings = db.get_guild_settings(guild_id)
    ch_key = "welcome_channel" if is_join else "goodbye_channel"
    msg_key = "welcome_message" if is_join else "goodbye_message"
    channel_id = settings.get(ch_key)
    if not channel_id:
        return jsonify({"success": False, "error": f"{ch_key} is not configured."}), 400

    guild = discord_rest.get_guild(guild_id) or {}
    text = (settings.get(msg_key) or ("Welcome {user} to {server}!" if is_join else "{user} left the server.")).format(
        user=f"<@{user_info['id']}>",
        server=guild.get("name", "this server"),
    )
    try:
        discord_rest.send_message(str(channel_id), embeds=[{"title": "Test Welcome" if is_join else "Test Goodbye", "description": text, "color": 0x0AFFE4}])
        return jsonify({"success": True, "message": f"Test {'Welcome' if is_join else 'Goodbye'} Alert triggered successfully!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/welcome/test", methods=["POST"])
def api_guild_welcome_test(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    return _send_welcome_or_goodbye_test(guild_id, is_join=True)


@app.route("/api/guild/<guild_id>/goodbye/test", methods=["POST"])
def api_guild_goodbye_test(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    return _send_welcome_or_goodbye_test(guild_id, is_join=False)


@app.route("/api/guild/<guild_id>/reaction_roles", methods=["GET", "PATCH"])
def api_guild_reaction_roles(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    if request.method == "GET":
        try:
            resp = db.table("reaction_roles").select("*").eq("guild_id", guild_id).order("created_at", desc=True).execute()
            return jsonify({"success": True, "items": resp.data or []}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    payload = request.get_json() or {}
    db_payload = {
        "guild_id": guild_id,
        "message_id": payload.get("rr_message_id"),
        "channel_id": payload.get("rr_channel_id"),
        "emoji": payload.get("rr_emoji"),
        "role_id": payload.get("rr_role_id"),
    }
    try:
        db.table("reaction_roles").insert(db_payload).execute()
        return jsonify({"success": True, "message": "Reaction role added successfully!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/reaction_roles/<entry_id>", methods=["DELETE"])
def api_guild_delete_reaction_role(guild_id, entry_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        db.table("reaction_roles").delete().eq("guild_id", guild_id).eq("id", entry_id).execute()
        return jsonify({"success": True, "message": "Self-role entry removed."}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/upload-image", methods=["POST"])
def api_upload_image():
    if not verify_session():
        return jsonify({"success": False, "error": "unauthorized"}), 401
    if "image" not in request.files:
        return jsonify({"success": False, "error": "No image file provided"}), 400
    file = request.files["image"]
    if not file.filename:
        return jsonify({"success": False, "error": "Empty filename"}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        return jsonify({"success": False, "error": "Invalid file extension"}), 400

    raw_bytes = file.read()
    filename = f"{uuid.uuid4()}{ext}"
    bucket = config.SUPABASE_STORAGE_BUCKET or "k-uploads"
    content_type = file.mimetype or "application/octet-stream"

    try:
        storage_bucket = db.supabase.storage.from_(bucket)
        storage_bucket.upload(filename, raw_bytes, file_options={"content-type": content_type})
        public_url = storage_bucket.get_public_url(filename)
        if isinstance(public_url, dict):
            public_url = public_url.get("publicUrl") or public_url.get("public_url")
        if public_url:
            return jsonify({"success": True, "url": str(public_url)}), 200
    except Exception as exc:
        logger.warning(f"Supabase Storage upload failed for bucket '{bucket}': {exc}")
        if config.is_cloud_runtime():
            return jsonify({
                "success": False,
                "error": f"Supabase Storage bucket '{bucket}' upload failed. Ensure the public bucket exists.",
            }), 503

    upload_dir = KSERVER_ROOT / "static" / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    with open(upload_dir / filename, "wb") as f:
        f.write(raw_bytes)
    return jsonify({"success": True, "url": f"/static/uploads/{filename}"}), 200


def _parse_button_emoji(raw: Any) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    custom_match = re.match(r"^<(a?):([^:]+):(\d+)>$", text)
    if custom_match:
        return {
            "name": custom_match.group(2),
            "id": custom_match.group(3),
            "animated": bool(custom_match.group(1)),
        }
    has_emoji_cp = any(
        (0x1F000 <= ord(ch) <= 0x1FAFF)
        or (0x2600 <= ord(ch) <= 0x27BF)
        or (0x2B00 <= ord(ch) <= 0x2BFF)
        or (0x2300 <= ord(ch) <= 0x23FF)
        or ord(ch) in (0xFE0F, 0x20E3)
        for ch in text
    )
    if has_emoji_cp and "◈" not in text:
        return {"name": text}
    return None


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

    color_hex = str(embed_data.get("color", "#0affe4")).lstrip("#")
    try:
        color_val = int(color_hex, 16)
    except ValueError:
        color_val = 0x0AFFE4

    embed: Dict[str, Any] = {"color": color_val}
    if embed_data.get("title"):
        embed["title"] = embed_data["title"]
    if embed_data.get("description"):
        embed["description"] = embed_data["description"]
    if embed_data.get("author_name"):
        embed["author"] = {
            "name": embed_data["author_name"],
            **({"icon_url": embed_data["author_icon_url"]} if embed_data.get("author_icon_url") else {}),
            **({"url": embed_data["author_link"]} if embed_data.get("author_link") else {}),
        }
    if embed_data.get("thumbnail_url"):
        embed["thumbnail"] = {"url": embed_data["thumbnail_url"]}
    if embed_data.get("image_url"):
        img_url = embed_data["image_url"]
        if img_url.startswith("/"):
            img_url = request.host_url.rstrip("/") + img_url
        embed["image"] = {"url": img_url}
    if embed_data.get("footer_text"):
        embed["footer"] = {
            "text": embed_data["footer_text"],
            **({"icon_url": embed_data["footer_icon_url"]} if embed_data.get("footer_icon_url") else {}),
        }

    style_map = {"primary": 1, "secondary": 2, "success": 3, "danger": 4, "link": 5, "accent": 3, "amber": 4}
    components = []
    stored_items = []
    if buttons:
        if picker_type == "select":
            seen_roles = set()
            options = []
            for idx, btn in enumerate(buttons):
                role_id = str(btn.get("role_id") or "").strip()
                if not role_id or role_id in seen_roles:
                    continue
                seen_roles.add(role_id)
                label = (str(btn.get("label") or "").strip() or f"Role {role_id}")[:100]
                opt: Dict[str, Any] = {"label": label, "value": role_id}
                emoji_obj = _parse_button_emoji(btn.get("emoji"))
                if emoji_obj:
                    opt["emoji"] = emoji_obj
                if btn.get("description"):
                    opt["description"] = str(btn["description"]).strip()[:100]
                options.append(opt)
                stored_items.append({"item": {**btn, "label": label, "idx": idx, "picker_type": "select"}, "prefix": "SELECT"})
                if len(options) >= 25:
                    break
            if not options:
                return jsonify({"success": False, "error": "Please select at least one role for the Role Picker dropdown."}), 400
            min_vals = max(0, min(len(options), int(payload.get("select_min") or 0)))
            raw_max = payload.get("select_max")
            max_vals = len(options) if raw_max in (None, "", 0, "0") else max(1, min(len(options), int(raw_max)))
            if max_vals < min_vals:
                max_vals = min_vals
            components.append({
                "type": 1,
                "components": [
                    {
                        "type": 3,
                        "custom_id": f"selfrole_select:{select_mode}:{guild_id}",
                        "placeholder": select_placeholder,
                        "min_values": min_vals,
                        "max_values": max_vals,
                        "options": options,
                    }
                ],
            })
        else:
            row_comps = []
            seen_custom_ids = set()
            for idx, btn in enumerate(buttons[:25]):
                s_key = str(btn.get("style", "primary")).lower()
                s_code = style_map.get(s_key, 1)
                comp: Dict[str, Any] = {"type": 2, "style": s_code}
                label = str(btn.get("label") or "").strip()
                emoji_obj = _parse_button_emoji(btn.get("emoji"))
                if emoji_obj:
                    comp["emoji"] = emoji_obj
                if s_code == 5:
                    comp["url"] = btn.get("url") or "https://discord.com"
                else:
                    role_id = str(btn.get("role_id") or "").strip()
                    if not role_id:
                        continue
                    base_cid = f"selfrole:{btn.get('mode', 'toggle')}:{role_id}"
                    cid = f"{base_cid}:{idx}" if base_cid in seen_custom_ids else base_cid
                    seen_custom_ids.add(cid)
                    comp["custom_id"] = cid
                    stored_items.append({"item": {**btn, "idx": idx}, "prefix": "BUTTON"})
                if not label and not emoji_obj:
                    label = "Open Link" if s_code == 5 else "Select Role"
                if label:
                    comp["label"] = label[:80]
                row_comps.append(comp)
                if len(row_comps) == 5:
                    components.append({"type": 1, "components": row_comps})
                    row_comps = []
            if row_comps:
                components.append({"type": 1, "components": row_comps})

    try:
        sent_msg = discord_rest.send_message(str(channel_id), embeds=[embed], components=components or None)
        msg_id = str(sent_msg["id"])
        for entry in stored_items:
            item = entry["item"]
            r_id = str(item.get("role_id") or "").strip()
            if not r_id:
                continue
            db.table("reaction_roles").insert({
                "guild_id": guild_id,
                "channel_id": channel_id,
                "message_id": msg_id,
                "role_id": r_id,
                "emoji": f"{entry['prefix']}:{json.dumps(item)}",
            }).execute()
        return jsonify({"success": True, "message": "Embed message sent successfully!", "message_id": msg_id}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/tempvcs", methods=["GET"])
def api_guild_tempvcs(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        res = db.table("temp_voice_channels").select("*").eq("guild_id", guild_id).execute()
        return jsonify({"success": True, "data": res.data or []}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/font-preview", methods=["POST"])
def api_font_preview():
    if not verify_session():
        return jsonify({"success": False, "error": "unauthorized"}), 401
    payload = request.get_json() or {}
    preview = fonts.apply_font_to_string(payload.get("text", "general chat"), payload.get("font_id"))
    return jsonify({"success": True, "preview": preview}), 200


@app.route("/api/guild/<guild_id>/task-progress/<task_id>", methods=["GET"])
def api_task_progress(guild_id, task_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        task = db.get_bot_task(guild_id, task_id)
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500
    if not task:
        return jsonify({"success": False, "error": "Task not found"}), 404
    return jsonify({"success": True, "task": task}), 200


@app.route("/api/guild/<guild_id>/server-action", methods=["POST"])
def api_guild_server_action(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    payload = request.get_json() or {}
    action = payload.get("action")

    if action == "server_audit":
        try:
            channels = discord_rest.get_guild_channels(guild_id)
            permission_issues = []
            duplicate_groups: Dict[Any, List[Dict[str, Any]]] = {}
            category_groups: Dict[str, List[Dict[str, Any]]] = {}
            cat_names = {c["id"]: c["name"] for c in channels if c["type"] == "category"}

            for ch in channels:
                overwrites = ch.get("permission_overwrites") or []
                everyone_ow = next((o for o in overwrites if str(o.get("id")) == str(guild_id)), None)
                deny_bits = int(everyone_ow.get("deny", 0)) if everyone_ow else 0
                if ch["type"] == "text" and (deny_bits & 0x400) and len(overwrites) <= 1:
                    permission_issues.append({
                        "id": ch["id"],
                        "name": ch["name"],
                        "type": "text",
                        "category": cat_names.get(ch.get("parent_id"), "None"),
                        "reason": "Completely hidden to @everyone with no role overrides.",
                    })
                elif ch["type"] == "voice" and (deny_bits & 0x100000) and len(overwrites) <= 1:
                    permission_issues.append({
                        "id": ch["id"],
                        "name": ch["name"],
                        "type": "voice",
                        "category": cat_names.get(ch.get("parent_id"), "None"),
                        "reason": "Completely locked to @everyone with no role overrides.",
                    })

                if ch["type"] == "category":
                    category_groups.setdefault(ch["name"].lower(), []).append(ch)
                else:
                    duplicate_groups.setdefault((ch["name"].lower(), ch["type"]), []).append(ch)

            duplicates = []
            for group in list(category_groups.values()) + list(duplicate_groups.values()):
                if len(group) > 1:
                    sorted_g = sorted(group, key=lambda c: int(c["id"]))
                    ch_type = sorted_g[0]["type"]
                    duplicates.append({
                        "name": sorted_g[0]["name"],
                        "type": ch_type,
                        "category": "N/A" if ch_type == "category" else " / ".join({cat_names.get(c.get("parent_id"), "None") for c in sorted_g}),
                        "channels": [
                            {
                                "id": c["id"],
                                "name": c["name"],
                                "created_at": "Unknown",
                                "recommendation": "Keep (Oldest)" if idx == 0 else "Duplicate (Newer)",
                                "keep": idx == 0,
                            }
                            for idx, c in enumerate(sorted_g)
                        ],
                    })
            return jsonify({"success": True, "results": {"permission_issues": permission_issues, "duplicates": duplicates}}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "server_export":
        try:
            guild = discord_rest.get_guild(guild_id) or {}
            channels = discord_rest.get_guild_channels(guild_id)
            roles = discord_rest.get_guild_roles(guild_id)
            data: Dict[str, Any] = {
                "name": guild.get("name", f"Guild {guild_id}"),
                "roles": [{"id": r["id"], "name": r["name"], "color": r["color"]} for r in roles if r["id"] != str(guild_id) and not r["managed"]],
                "categories": [],
            }
            uncat = [c for c in channels if c["type"] != "category" and not c.get("parent_id")]
            if uncat:
                data["categories"].append({"id": "none", "name": "Uncategorized", "channels": [{"id": c["id"], "name": c["name"], "type": c["type"]} for c in uncat]})
            for cat in [c for c in channels if c["type"] == "category"]:
                children = [c for c in channels if c.get("parent_id") == cat["id"]]
                data["categories"].append({"id": cat["id"], "name": cat["name"], "channels": [{"id": c["id"], "name": c["name"], "type": c["type"]} for c in children]})
            return jsonify({"success": True, "export_data": data}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "delete_channel":
        channel_id = payload.get("channel_id")
        if not channel_id:
            return jsonify({"success": False, "error": "Missing channel_id"}), 400
        try:
            discord_rest.delete_channel(str(channel_id))
            return jsonify({"success": True, "message": f"Successfully deleted channel {channel_id}"}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "create_role":
        role_name = payload.get("role_name")
        if not role_name:
            return jsonify({"success": False, "error": "Missing role_name"}), 400
        try:
            role_data = discord_rest.create_or_update_role(guild_id, role_name, payload.get("role_color"))
            return jsonify({"success": True, "role": role_data}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "create_mod_log_channel":
        try:
            channels = discord_rest.get_guild_channels(guild_id)
            existing = next((c for c in channels if c["type"] == "text" and c["name"] == "mod-logs"), None)
            if existing:
                ch_id, ch_name = existing["id"], existing["name"]
            else:
                overwrites = [{"id": str(guild_id), "type": 0, "allow": "0", "deny": str(0x400)}]
                created = discord_rest.create_channel(guild_id, "mod-logs", channel_type=0, permission_overwrites=overwrites)
                ch_id, ch_name = str(created["id"]), created["name"]
            db.upsert_guild_settings(guild_id, {"mod_log_channel": ch_id})
            return jsonify({"success": True, "channel": {"id": ch_id, "name": ch_name}}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "create_temp_vc_lobby":
        lobby_name = payload.get("lobby_name", "Join to Create")
        is_private = bool(payload.get("is_private", False))
        try:
            channels = discord_rest.get_guild_channels(guild_id)
            cat = next((c for c in channels if c["type"] == "category" and c["name"] == "Temporary Channels"), None)
            if cat:
                cat_id, cat_name = cat["id"], cat["name"]
            else:
                created_cat = discord_rest.create_channel(guild_id, "Temporary Channels", channel_type=4)
                cat_id, cat_name = str(created_cat["id"]), created_cat["name"]
            overwrites = [{"id": str(guild_id), "type": 0, "allow": "0", "deny": str(0x100000)}] if is_private else None
            vc = discord_rest.create_channel(guild_id, lobby_name, channel_type=2, parent_id=cat_id, permission_overwrites=overwrites)
            db.upsert_guild_settings(guild_id, {"temp_vc_lobby": str(vc["id"]), "temp_vc_category": cat_id})
            return jsonify({"success": True, "channel": {"id": str(vc["id"]), "name": vc["name"], "category_id": cat_id, "category_name": cat_name}}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "stats_add":
        stat_type = payload.get("stat_type")
        stat_format = payload.get("stat_format")
        voice_channel_id = payload.get("voice_channel_id")
        category_id = payload.get("category_id") or None
        if stat_type not in ("total", "online", "offline", "invc"):
            return jsonify({"success": False, "error": "Invalid stat type"}), 400
        if not stat_format or ("{value}" not in stat_format and "{count}" not in stat_format):
            return jsonify({"success": False, "error": "Format must contain {value} or {count}"}), 400
        try:
            guild = discord_rest.get_guild(guild_id) or {}
            total_members = int(guild.get("approximate_member_count") or 0)
            online_members = int(guild.get("approximate_presence_count") or 0)
            count_map = {
                "total": total_members,
                "online": online_members,
                "offline": max(0, total_members - online_members),
                "invc": 0,
            }
            ch_name = stat_format.replace("{value}", str(count_map[stat_type])).replace("{count}", str(count_map[stat_type]))
            if voice_channel_id == "new":
                if not category_id:
                    channels = discord_rest.get_guild_channels(guild_id)
                    cat = next((c for c in channels if c["type"] == "category" and c["name"].upper() in ("SERVER STATS", "STATS")), None)
                    category_id = cat["id"] if cat else str(discord_rest.create_channel(guild_id, "SERVER STATS", channel_type=4)["id"])
                overwrites = [{"id": str(guild_id), "type": 0, "allow": "0", "deny": str(0x100000)}]
                created = discord_rest.create_channel(guild_id, ch_name, channel_type=2, parent_id=category_id, permission_overwrites=overwrites)
                ch_id, ch_final_name = str(created["id"]), created["name"]
            else:
                discord_rest.edit_channel_name(str(voice_channel_id), ch_name)
                ch_id, ch_final_name = str(voice_channel_id), ch_name
            db.upsert_guild_settings(guild_id, {f"counter_{stat_type}_chan_id": ch_id, f"counter_{stat_type}_fmt": stat_format})
            return jsonify({"success": True, "channel": {"success": True, "channel_id": ch_id, "name": ch_final_name}}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action == "stats_remove":
        stat_type = payload.get("stat_type")
        if stat_type not in ("total", "online", "offline", "invc"):
            return jsonify({"success": False, "error": "Invalid stat type"}), 400
        try:
            db.upsert_guild_settings(guild_id, {f"counter_{stat_type}_chan_id": None, f"counter_{stat_type}_fmt": None})
            return jsonify({"success": True, "message": f"Successfully removed {stat_type} configuration."}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    elif action in ("server_bulkpermissions", "server_font_apply", "server_apply_layout", "server_template_apply", "stats_refresh_all", "create_mute_role"):
        if action == "server_bulkpermissions" and (not payload.get("role_id") or not payload.get("preset")):
            return jsonify({"success": False, "error": "Missing role_id or preset"}), 400
        try:
            task_id = db.enqueue_bot_task(guild_id, action, payload, message=f"Queued {action} for Wispbyte bot...")
            return jsonify({"success": True, "task_id": task_id}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    return jsonify({"success": False, "error": f"Unknown server action: {action}"}), 400


@app.route("/api/guild/<guild_id>/custom_commands", methods=["PATCH", "GET"])
def api_guild_custom_commands(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    if request.method == "GET":
        try:
            resp = db.table("custom_commands").select("*").eq("guild_id", guild_id).order("trigger_word").execute()
            return jsonify({"success": True, "commands": resp.data or []}), 200
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    payload = request.get_json() or {}
    trigger_word = str(payload.get("cc_trigger", "")).strip().lower()
    if not trigger_word:
        return jsonify({"success": False, "error": "Trigger word is required."}), 400
    db_payload = {
        "guild_id": guild_id,
        "trigger_word": trigger_word,
        "response_text": payload.get("cc_response", ""),
        "permission_level": payload.get("cc_permission", "Everyone"),
        "image_url": payload.get("cc_image") or None,
        "gif_url": payload.get("cc_gif") or None,
    }
    try:
        resp = db.table("custom_commands").select("*").eq("guild_id", guild_id).eq("trigger_word", trigger_word).execute()
        if resp.data:
            db.table("custom_commands").update(db_payload).eq("guild_id", guild_id).eq("trigger_word", trigger_word).execute()
        else:
            db.table("custom_commands").insert(db_payload).execute()
        db.clear_guild_cache(guild_id)
        return jsonify({"success": True, "message": "Custom command saved successfully!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/custom_commands/<path:trigger_word>", methods=["DELETE"])
def api_guild_delete_custom_command(guild_id, trigger_word):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    try:
        db.table("custom_commands").delete().eq("guild_id", guild_id).eq("trigger_word", trigger_word.strip().lower()).execute()
        db.clear_guild_cache(guild_id)
        return jsonify({"success": True, "message": f"Custom command '{trigger_word}' deleted successfully!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/giveaways", methods=["PATCH"])
def api_guild_giveaways(guild_id):
    err = _require_guild_access(guild_id, include_success=True)
    if err:
        return err
    payload = request.get_json() or {}
    user_id = "unknown"
    try:
        user_id = get_user_info(_get_discord_token()).get("id", "unknown")
    except Exception:
        pass

    start_time = None
    if payload.get("gw_use_dates"):
        start_str = payload.get("gw_start_time")
        end_str = payload.get("gw_end_time")
        if start_str:
            start_time = f"{start_str}:00Z" if ("T" in start_str and not start_str.endswith("Z") and "+" not in start_str) else start_str
        if end_str:
            end_time = f"{end_str}:00Z" if ("T" in end_str and not end_str.endswith("Z") and "+" not in end_str) else end_str
        else:
            hours = int(payload.get("gw_duration", 24))
            end_time = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    else:
        hours = int(payload.get("gw_duration", 24))
        end_time = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")

    allowed_roles = payload.get("gw_allowed_roles") or []
    if isinstance(allowed_roles, str):
        try:
            allowed_roles = json.loads(allowed_roles)
        except Exception:
            allowed_roles = []
    embed_config = payload.get("gw_embed_config") or {}
    if isinstance(embed_config, str):
        try:
            embed_config = json.loads(embed_config)
        except Exception:
            embed_config = {}
    if isinstance(embed_config, dict):
        embed_config["participants"] = []

    db_payload = {
        "id": str(uuid.uuid4()),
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
        "embed_config": embed_config,
    }
    try:
        db.table("giveaways").insert(db_payload).execute()
        return jsonify({"success": True, "message": "Giveaway saved and queued for bot launch!"}), 200
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/guild/<guild_id>/channels")
def api_guild_channels(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    try:
        return jsonify(discord_rest.get_guild_channels(guild_id))
    except Exception as exc:
        if config.BYPASS_DISCORD:
            return jsonify([
                {"id": "100000000000000001", "name": "welcome", "type": "text"},
                {"id": "100000000000000002", "name": "general", "type": "text"},
                {"id": "200000000000000001", "name": "Lounge", "type": "voice"},
                {"id": "300000000000000001", "name": "Information", "type": "category"},
            ])
        logger.warning(f"Failed fetching channels via REST for guild {guild_id}: {exc}")
        return jsonify([])


@app.route("/api/guild/<guild_id>/roles")
def api_guild_roles(guild_id):
    err = _require_guild_access(guild_id)
    if err:
        return err
    try:
        roles = discord_rest.get_guild_roles(guild_id)
        custom_roles = [r for r in roles if r["id"] != str(guild_id) and not r.get("managed")]
        return jsonify(custom_roles)
    except Exception as exc:
        if config.BYPASS_DISCORD:
            return jsonify([
                {"id": "900000000000000001", "name": "Admin", "color": "#ff2d55"},
                {"id": "900000000000000002", "name": "Moderator", "color": "#0affe4"},
            ])
        logger.warning(f"Failed fetching roles via REST for guild {guild_id}: {exc}")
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
    return jsonify({"logs": db.get_protection_logs(guild_id, limit=50)})


@app.route("/api/status")
def api_status():
    return jsonify(_get_remote_bot_status())


def get_telemetry_summary() -> Dict[str, Any]:
    uptime_sec = int(time.time() - START_TIME)
    h, rem = divmod(uptime_sec, 3600)
    m, s = divmod(rem, 60)
    registry = load_telemetry()
    total_pings = sum(info.get("ping_count", 0) for info in registry.values())
    nodes_list = []
    now = datetime.datetime.now(datetime.timezone.utc)
    active_count = 0
    for url, info in registry.items():
        status = "offline"
        last_seen_str = info.get("last_seen")
        if last_seen_str:
            try:
                last_dt = datetime.datetime.fromisoformat(last_seen_str.replace("Z", "+00:00"))
                if (now - last_dt).total_seconds() < 120:
                    status = "online"
                    active_count += 1
            except Exception:
                pass
        nodes_list.append({
            "node_url": url,
            "label": info.get("label", "NODE"),
            "last_seen": last_seen_str or "Never",
            "ping_count": info.get("ping_count", 0),
            "peers": info.get("peers", []),
            "status": status,
        })
    return {
        "uptime": f"{h:02d}h {m:02d}m {s:02d}s",
        "total_nodes": len(nodes_list),
        "active_nodes": active_count,
        "total_pings": total_pings,
        "nodes": nodes_list,
    }


def _background_ping_loop() -> None:
    time.sleep(15)
    while True:
        try:
            registry = load_telemetry()
            self_url = config.SELF_URL or config.AWAKE_URL
            active_peers = [u for u, info in registry.items() if info.get("is_active", True) and u.startswith("http")]
            headers: Dict[str, str] = {"User-Agent": "Kaizer-Telemetry-Node/2.0 (kserver)"}
            if self_url:
                headers["X-Awake-URL"] = self_url
            peers_list = [p for p in active_peers if p != self_url]
            if peers_list:
                headers["X-Peers"] = ",".join(peers_list)
            for url in active_peers:
                if self_url and url == self_url:
                    continue
                target = url + "/hook.html" if url.count("/") == 2 else url
                try:
                    httpx.get(target, headers=headers, timeout=10)
                except Exception:
                    pass
        except Exception as exc:
            logger.error(f"Error in background ping loop: {exc}")
        time.sleep(30)


if not os.getenv("VERCEL") and (config.SELF_URL or config.AWAKE_URL):
    threading.Thread(target=_background_ping_loop, daemon=True, name="TelemetryPingLoop").start()


@app.route("/hook.html", methods=["GET", "POST"])
@app.route("/hook", methods=["GET", "POST"])
@app.route("/api/hook", methods=["GET", "POST"])
def awake_hook():
    host = request.headers.get("Host")
    if host and not host.startswith(("localhost", "127.0.0.1")) and not config.SELF_URL and not config.AWAKE_URL:
        config.SELF_URL = f"{request.scheme or 'https'}://{host}"

    awake_url = request.headers.get("X-Awake-URL") or request.args.get("awake_url")
    peers_raw = request.headers.get("X-Peers") or request.args.get("peers")
    if awake_url:
        register_awake_heartbeat(awake_url, peers_raw)

    cors = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Awake-URL, X-Peers",
    }
    if request.method == "OPTIONS":
        resp = make_response("", 204)
        resp.headers.update(cors)
        return resp

    if awake_url is not None or request.headers.get("Accept") == "application/json" or request.args.get("format") == "json" or request.method == "POST":
        registry = load_telemetry()
        peers_list = [u for u, info in registry.items() if info.get("is_active", True) and u.startswith("http")]
        self_url = config.SELF_URL or config.AWAKE_URL or request.host_url.rstrip("/")
        if self_url not in peers_list:
            peers_list.append(self_url)
        resp = jsonify({"status": "pulse received", "node": "KAIZER-PULSE", "peers": peers_list})
        resp.headers.update(cors)
        return resp

    return render_template("hook.html", **get_telemetry_summary())


@app.route("/api/awake/status", methods=["GET"])
def awake_status_api():
    resp = jsonify(get_telemetry_summary())
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


@app.route("/health")
def health_check():
    bot_status = _get_remote_bot_status()
    return jsonify({"web": "healthy", "bot": bot_status["status"]})


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Kaizo Standalone Control Panel (kserver)")
    parser.add_argument("--host", default=None, help="Bind host override (default from k_config/env)")
    parser.add_argument("--port", type=int, default=None, help="Bind port override (default from k_config/env)")
    parser.add_argument(
        "--bypass",
        action="store_true",
        help="Local dev only: bypass Discord OAuth login for quick UI preview.",
    )
    cli_args = parser.parse_args()
    if cli_args.bypass:
        if config.is_cloud_runtime():
            logger.warning("Ignoring --bypass on cloud runtime.")
        else:
            config.BYPASS_DISCORD = True
            logger.info("Local BYPASS_DISCORD enabled via --bypass.")

    try:
        config.validate_web_config()
    except ValueError as exc:
        logger.error(f"[CONFIG ERROR] {exc}")
        logger.info("Tip: Seed keys with `scripts/seed_k_config.py --set KEY=VALUE`, or pass `--bypass` locally to preview the UI.")
        sys.exit(1)

    bind_host = cli_args.host or config.HOST
    bind_port = cli_args.port or config.PORT
    open_host = "127.0.0.1" if bind_host == "0.0.0.0" else bind_host
    dashboard_url = f"http://{open_host}:{bind_port}"
    print(f"Dashboard: {dashboard_url}", flush=True)
    print(f"Login with Discord: {dashboard_url}/login", flush=True)
    if config.DISCORD_APP_ID:
        invite_url = (
            "https://discord.com/oauth2/authorize"
            f"?client_id={config.DISCORD_APP_ID}&permissions=8&scope=bot%20applications.commands"
        )
        print(f"Administrator invite: {invite_url}", flush=True)
    else:
        print("Administrator invite: unavailable (DISCORD_APP_ID is missing)", flush=True)
    logger.info(f"Starting kserver control panel on http://{bind_host}:{bind_port} (open {dashboard_url})")
    app.run(host=bind_host, port=bind_port, debug=False)

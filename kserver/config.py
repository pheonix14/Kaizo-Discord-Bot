"""Standalone configuration loader for `kserver/` (Supabase bootstrap + `k_config`)."""

import getpass
import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx
from dotenv import load_dotenv
from supabase import Client, create_client
try:
    from supabase.lib.client_options import SyncClientOptions
except ImportError:  # pragma: no cover
    SyncClientOptions = None

logger = logging.getLogger("kaizo_kserver.config")

KSERVER_ROOT = Path(__file__).resolve().parent
ENV_PATH = KSERVER_ROOT / ".env"

_PLACEHOLDER_RE = re.compile(r"^(your_.+_here|<.+>|replace_me)$", re.IGNORECASE)

MANAGED_KEYS = (
    "DISCORD_APP_ID",
    "DISCORD_BOT_TOKEN",
    "DISCORD_CLIENT_SECRET",
    "FLASK_SECRET_KEY",
    "DEVELOPER_ID",
    "HOST",
    "PORT",
    "HOST_URL",
    "DISCORD_REDIRECT_URI",
    "SELF_URL",
    "AWAKE_URL",
    "SUPABASE_STORAGE_BUCKET",
)

_DEFAULTS: Dict[str, str] = {
    "HOST": "0.0.0.0",
    "PORT": "8000",
    "SUPABASE_STORAGE_BUCKET": "k-uploads",
}

_supabase_client: Optional[Client] = None
_supabase_creds: Optional[Tuple[str, str]] = None
_thread_local = threading.local()
_resolved_values: Dict[str, Any] = {}

SUPABASE_URL: Optional[str] = None
SUPABASE_SERVICE_ROLE_KEY: Optional[str] = None
SUPABASE_SECRET_KEY: Optional[str] = None

DISCORD_APP_ID: Optional[str] = None
DISCORD_BOT_TOKEN: Optional[str] = None
DISCORD_CLIENT_SECRET: Optional[str] = None
FLASK_SECRET_KEY: Optional[str] = None
DEVELOPER_ID: str = ""
HOST: str = "0.0.0.0"
PORT: int = 8000
HOST_URL: str = "http://127.0.0.1:8000"
DISCORD_REDIRECT_URI: Optional[str] = None
SELF_URL: Optional[str] = None
AWAKE_URL: Optional[str] = None
SUPABASE_STORAGE_BUCKET: str = "k-uploads"
BYPASS_DISCORD: bool = False


def is_placeholder(value: Optional[str]) -> bool:
    if value is None:
        return True
    stripped = str(value).strip()
    if not stripped:
        return True
    return bool(_PLACEHOLDER_RE.match(stripped))


def _clean_env(name: str) -> Optional[str]:
    val = os.getenv(name)
    if is_placeholder(val):
        return None
    return str(val).strip()


def is_cloud_runtime() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("RENDER"))


def get_bootstrap_supabase_creds() -> Tuple[Optional[str], Optional[str]]:
    url = _clean_env("SUPABASE_URL")
    key = _clean_env("SUPABASE_SERVICE_ROLE_KEY") or _clean_env("SUPABASE_SECRET_KEY")
    return url, key


def _build_supabase_client(url: str, key: str) -> Client:
    if SyncClientOptions is not None:
        options = SyncClientOptions(httpx_client=httpx.Client(http2=False, timeout=20.0))
        return create_client(url, key, options=options)
    return create_client(url, key)


def get_supabase_client(force_refresh: bool = False) -> Client:
    global _supabase_client, _supabase_creds
    url, key = get_bootstrap_supabase_creds()
    if not url or not key:
        raise ValueError(
            "Missing Supabase bootstrap credentials. Set SUPABASE_URL and "
            "SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_SECRET_KEY)."
        )
    if not url.startswith(("http://", "https://")):
        raise ValueError("Invalid SUPABASE_URL scheme: must start with http:// or https://")
    local_client = getattr(_thread_local, "client", None)
    local_creds = getattr(_thread_local, "creds", None)
    if force_refresh or local_client is None or local_creds != (url, key):
        local_client = _build_supabase_client(url, key)
        _thread_local.client = local_client
        _thread_local.creds = (url, key)
        _supabase_client = local_client
        _supabase_creds = (url, key)
    return local_client


def _fetch_k_config(client: Optional[Client] = None) -> Dict[str, str]:
    try:
        sb = client
        if sb is None:
            url, key = get_bootstrap_supabase_creds()
            if not url or not key or not url.startswith(("http://", "https://")):
                return {}
            sb = get_supabase_client()
        resp = sb.table("k_config").select("key, value").execute()
        result: Dict[str, str] = {}
        for row in resp.data or []:
            k = (row.get("key") or "").strip()
            v = row.get("value")
            if k and not is_placeholder(v):
                result[k] = str(v).strip()
        return result
    except Exception as exc:
        logger.warning(f"Could not load k_config from Supabase: {exc}")
        return {}


def _save_local_env(values: Dict[str, str]) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    for key, value in values.items():
        prefix = f"{key}="
        for index, line in enumerate(lines):
            if line.startswith(prefix):
                lines[index] = f"{prefix}{value}"
                break
        else:
            lines.append(f"{prefix}{value}")
    ENV_PATH.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _prompt_missing_local(resolved: Dict[str, Any]) -> None:
    if is_cloud_runtime() or not getattr(sys.stdin, "isatty", lambda: False)():
        return
    prompts = {
        "DISCORD_APP_ID": ("Discord application ID", input),
        "DISCORD_BOT_TOKEN": ("Discord bot token", getpass.getpass),
        "DISCORD_CLIENT_SECRET": ("Discord OAuth client secret", getpass.getpass),
        "FLASK_SECRET_KEY": ("Flask session secret", getpass.getpass),
        "DISCORD_REDIRECT_URI": ("Discord OAuth redirect URI [http://127.0.0.1:8000/callback]", input),
    }
    missing = {}
    for key, (label, reader) in prompts.items():
        if resolved.get(key):
            continue
        value = reader(f"{label}: ").strip()
        if key == "DISCORD_REDIRECT_URI" and not value:
            value = "http://127.0.0.1:8000/callback"
        if value:
            missing[key] = value
            resolved[key] = value
    if missing:
        _save_local_env(missing)
        logger.info("Saved missing local fallback value(s) to kserver/.env")


def reload_config(client: Optional[Client] = None) -> Dict[str, Any]:
    global SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_SECRET_KEY
    global DISCORD_APP_ID, DISCORD_BOT_TOKEN, DISCORD_CLIENT_SECRET
    global FLASK_SECRET_KEY, DEVELOPER_ID, HOST, PORT, HOST_URL
    global DISCORD_REDIRECT_URI, SELF_URL, AWAKE_URL, SUPABASE_STORAGE_BUCKET
    global BYPASS_DISCORD, _resolved_values

    for env_candidate in (ENV_PATH, KSERVER_ROOT.parent / ".env"):
        if env_candidate.exists():
            load_dotenv(dotenv_path=env_candidate, override=False)

    url, key = get_bootstrap_supabase_creds()
    SUPABASE_URL = url
    SUPABASE_SERVICE_ROLE_KEY = _clean_env("SUPABASE_SERVICE_ROLE_KEY") or key
    SUPABASE_SECRET_KEY = _clean_env("SUPABASE_SECRET_KEY")

    db_values = _fetch_k_config(client=client)
    resolved: Dict[str, Any] = {}
    for k in MANAGED_KEYS:
        env_val = _clean_env(k)
        if env_val is not None:
            resolved[k] = env_val
        elif k in db_values:
            resolved[k] = db_values[k]
        elif k in _DEFAULTS:
            resolved[k] = _DEFAULTS[k]
        else:
            resolved[k] = None

    _prompt_missing_local(resolved)

    HOST = str(resolved["HOST"] or "0.0.0.0")
    try:
        PORT = int(resolved["PORT"] or 8000)
    except (TypeError, ValueError):
        PORT = 8000
    resolved["PORT"] = PORT

    render_external_url = _clean_env("RENDER_EXTERNAL_URL")
    if render_external_url and _clean_env("HOST_URL") is None:
        resolved["HOST_URL"] = render_external_url.rstrip("/")
    if render_external_url and _clean_env("DISCORD_REDIRECT_URI") is None:
        resolved["DISCORD_REDIRECT_URI"] = f"{render_external_url.rstrip('/')}/callback"

    display_host = "127.0.0.1" if HOST == "0.0.0.0" else HOST
    if not resolved.get("HOST_URL"):
        resolved["HOST_URL"] = f"http://{display_host}:{PORT}"

    DISCORD_APP_ID = resolved["DISCORD_APP_ID"]
    DISCORD_BOT_TOKEN = resolved["DISCORD_BOT_TOKEN"]
    DISCORD_CLIENT_SECRET = resolved["DISCORD_CLIENT_SECRET"]
    FLASK_SECRET_KEY = resolved["FLASK_SECRET_KEY"]
    DEVELOPER_ID = str(resolved["DEVELOPER_ID"] or "").strip()
    HOST_URL = str(resolved["HOST_URL"])
    DISCORD_REDIRECT_URI = resolved["DISCORD_REDIRECT_URI"]
    SELF_URL = resolved["SELF_URL"]
    AWAKE_URL = resolved["AWAKE_URL"]
    SUPABASE_STORAGE_BUCKET = str(resolved["SUPABASE_STORAGE_BUCKET"] or "k-uploads")

    if is_cloud_runtime():
        BYPASS_DISCORD = False
    else:
        BYPASS_DISCORD = (_clean_env("BYPASS_DISCORD") or "").lower() in ("1", "true", "yes")

    resolved["BYPASS_DISCORD"] = BYPASS_DISCORD
    _resolved_values = resolved
    return dict(resolved)


def validate_web_config() -> None:
    url, key = get_bootstrap_supabase_creds()
    if not url or not key:
        raise ValueError("Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY / SUPABASE_SECRET_KEY.")
    required = ["FLASK_SECRET_KEY"]
    if not BYPASS_DISCORD:
        required.extend(["DISCORD_APP_ID", "DISCORD_CLIENT_SECRET"])
    missing = [k for k in required if not globals().get(k)]
    if missing:
        raise ValueError(
            f"Missing required kserver config key(s) in k_config/env: {', '.join(missing)}"
        )


def is_developer(user_id: Any) -> bool:
    if BYPASS_DISCORD and str(user_id) == "123456789012345678":
        return True
    if not user_id or not DEVELOPER_ID:
        return False
    dev_ids = [int(x.strip()) for x in DEVELOPER_ID.split(",") if x.strip().isdigit()]
    try:
        return int(user_id) in dev_ids
    except (TypeError, ValueError):
        return False


reload_config()

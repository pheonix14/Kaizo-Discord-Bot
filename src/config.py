import logging
import os
import re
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

from src.db.tables import table_name

logger = logging.getLogger("kaizo_bot.config")

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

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

SECRET_KEYS = frozenset({
    "DISCORD_BOT_TOKEN",
    "DISCORD_CLIENT_SECRET",
    "FLASK_SECRET_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_SECRET_KEY",
})

_DEFAULTS: Dict[str, str] = {
    "HOST": "127.0.0.1",
    "PORT": "8000",
    "SUPABASE_STORAGE_BUCKET": "k-uploads",
}

_supabase_client: Optional[Client] = None
_supabase_creds: Optional[Tuple[str, str]] = None
_thread_local = threading.local()
_resolved_values: Dict[str, Any] = {}

SUPABASE_URL: Optional[str] = None
SUPABASE_ANON_KEY: Optional[str] = None
SUPABASE_SERVICE_ROLE_KEY: Optional[str] = None
SUPABASE_SECRET_KEY: Optional[str] = None
SUPABASE_PUBLISHABLE_KEY: Optional[str] = None

DISCORD_APP_ID: Optional[str] = None
DISCORD_BOT_TOKEN: Optional[str] = None
DISCORD_CLIENT_SECRET: Optional[str] = None
FLASK_SECRET_KEY: Optional[str] = None
DEVELOPER_ID: str = ""
HOST: str = "127.0.0.1"
PORT: int = 8000
HOST_URL: str = "http://127.0.0.1:8000"
DISCORD_REDIRECT_URI: Optional[str] = None
SELF_URL: Optional[str] = None
AWAKE_URL: Optional[str] = None
SUPABASE_STORAGE_BUCKET: str = "k-uploads"
BYPASS_DISCORD: bool = False


def is_placeholder(value: Optional[str]) -> bool:
    """Return True if value is empty or an example placeholder string."""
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


def get_bootstrap_supabase_creds() -> Tuple[Optional[str], Optional[str]]:
    """Return validated (SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY_or_SECRET_KEY)."""
    url = _clean_env("SUPABASE_URL")
    key = _clean_env("SUPABASE_SERVICE_ROLE_KEY") or _clean_env("SUPABASE_SECRET_KEY")
    return url, key


def _build_supabase_client(url: str, key: str) -> Client:
    if SyncClientOptions is not None:
        options = SyncClientOptions(httpx_client=httpx.Client(http2=False, timeout=20.0))
        return create_client(url, key, options=options)
    return create_client(url, key)


def get_supabase_client(force_refresh: bool = False) -> Client:
    """Return a thread-local Supabase client initialized from bootstrap credentials."""
    global _supabase_client, _supabase_creds
    url, key = get_bootstrap_supabase_creds()
    if not url or not key:
        raise ValueError(
            "Missing Supabase bootstrap credentials. Set SUPABASE_URL and "
            "SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_SECRET_KEY) in .env or host env."
        )
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid SUPABASE_URL scheme: must start with http:// or https://")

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
    """Fetch key-value rows from Supabase `k_config`. Returns {} if unavailable."""
    try:
        sb = client
        if sb is None:
            url, key = get_bootstrap_supabase_creds()
            if not url or not key or not url.startswith(("http://", "https://")):
                return {}
            sb = get_supabase_client()
        resp = sb.table(table_name("config")).select("key, value").execute()
        rows = resp.data or []
        result: Dict[str, str] = {}
        for row in rows:
            k = (row.get("key") or "").strip()
            v = row.get("value")
            if k and not is_placeholder(v):
                result[k] = str(v).strip()
        return result
    except Exception as exc:
        logger.warning(f"Could not load k_config from Supabase: {exc}")
        return {}


def _is_cloud_runtime() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("RENDER"))


def reload_config(client: Optional[Client] = None) -> Dict[str, Any]:
    """Load `.env` bootstrap credentials and resolve managed keys (`env > k_config > default`)."""
    global SUPABASE_URL, SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY
    global SUPABASE_SECRET_KEY, SUPABASE_PUBLISHABLE_KEY
    global DISCORD_APP_ID, DISCORD_BOT_TOKEN, DISCORD_CLIENT_SECRET
    global FLASK_SECRET_KEY, DEVELOPER_ID, HOST, PORT, HOST_URL
    global DISCORD_REDIRECT_URI, SELF_URL, AWAKE_URL, SUPABASE_STORAGE_BUCKET
    global BYPASS_DISCORD, _resolved_values

    load_dotenv(dotenv_path=ENV_PATH, override=False)

    url, key = get_bootstrap_supabase_creds()
    SUPABASE_URL = url
    SUPABASE_SERVICE_ROLE_KEY = _clean_env("SUPABASE_SERVICE_ROLE_KEY") or key
    SUPABASE_SECRET_KEY = _clean_env("SUPABASE_SECRET_KEY")
    SUPABASE_ANON_KEY = _clean_env("SUPABASE_ANON_KEY")
    SUPABASE_PUBLISHABLE_KEY = _clean_env("SUPABASE_PUBLISHABLE_KEY")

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

    HOST = str(resolved["HOST"] or "127.0.0.1")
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

    # Security: never allow BYPASS_DISCORD from k_config or on Render/Vercel
    if _is_cloud_runtime():
        BYPASS_DISCORD = False
    else:
        raw_bypass = (_clean_env("BYPASS_DISCORD") or "").lower()
        BYPASS_DISCORD = raw_bypass in ("1", "true", "yes")

    resolved["BYPASS_DISCORD"] = BYPASS_DISCORD
    resolved["SUPABASE_URL"] = SUPABASE_URL
    resolved["SUPABASE_SERVICE_ROLE_KEY"] = SUPABASE_SERVICE_ROLE_KEY
    _resolved_values = resolved
    return dict(resolved)


def get(key: str, default: Any = None) -> Any:
    """Return resolved config value for `key`, falling back to `default`."""
    if key in _resolved_values and _resolved_values[key] is not None:
        return _resolved_values[key]
    env_val = _clean_env(key)
    if env_val is not None:
        return env_val
    return default


def validate_config(mode: str = "bot") -> None:
    """Validate required credentials for the requested runtime mode (`bot`, `web`, or `all`)."""
    url, key = get_bootstrap_supabase_creds()
    if not url or not key:
        raise ValueError(
            "Missing Supabase configuration. Set SUPABASE_URL and "
            "SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_SECRET_KEY) in .env or environment."
        )

    missing = []
    if mode in ("bot", "all") and not DISCORD_BOT_TOKEN:
        missing.append("DISCORD_BOT_TOKEN")
    if mode in ("web", "all"):
        required_web = ["FLASK_SECRET_KEY"]
        if not BYPASS_DISCORD:
            required_web.extend(["DISCORD_APP_ID", "DISCORD_CLIENT_SECRET"])
        for req in required_web:
            if not globals().get(req):
                missing.append(req)

    if missing:
        keys_str = ", ".join(missing)
        raise ValueError(
            f"Missing required {mode} config key(s): {keys_str}. "
            "Populate Supabase k_config via `python scripts/seed_k_config.py --set KEY=VALUE` or set them in environment."
        )


reload_config()

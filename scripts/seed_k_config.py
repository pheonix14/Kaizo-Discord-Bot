"""CLI tool to seed, inspect, or delete entries in Supabase `k_config`."""

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src import config as app_config  # noqa: E402
from src.db.tables import table_name  # noqa: E402

KEY_DESCRIPTIONS: Dict[str, str] = {
    "DISCORD_BOT_TOKEN": "Discord Bot Token (used by Wispbyte bot & kserver REST helper)",
    "DISCORD_APP_ID": "Discord Application / Client ID",
    "DISCORD_CLIENT_SECRET": "Discord OAuth2 Client Secret (used by kserver control panel)",
    "FLASK_SECRET_KEY": "Flask session signing secret key (required for kserver on Render/Vercel)",
    "DEVELOPER_ID": "Comma-separated Discord developer user IDs",
    "HOST": "Default bind host (Render sets 0.0.0.0 in container env)",
    "PORT": "Default web port (Render injects PORT automatically)",
    "HOST_URL": "Public base URL of kserver control panel (e.g. https://panel.example.com)",
    "DISCORD_REDIRECT_URI": "Explicit OAuth2 callback URL (e.g. https://panel.example.com/callback)",
    "SELF_URL": "Public URL of awake node for peer heartbeats",
    "AWAKE_URL": "Alias for SELF_URL",
    "SUPABASE_STORAGE_BUCKET": "Public Supabase Storage bucket name for uploaded images (default k-uploads)",
}


def build_upsert_rows(pairs: Iterable[str]) -> List[Dict[str, object]]:
    """Parse `KEY=VALUE` pairs into `k_config` upsert rows."""
    rows: List[Dict[str, object]] = []
    for raw in pairs:
        if "=" not in raw:
            raise ValueError(f"Expected KEY=VALUE format, got: {raw!r}")
        key, value = raw.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise ValueError("Config key cannot be empty.")
        if key.startswith("SUPABASE_") and key != "SUPABASE_STORAGE_BUCKET":
            raise ValueError(f"{key} belongs in .env bootstrap, not k_config.")
        if key == "BYPASS_DISCORD":
            raise ValueError("BYPASS_DISCORD is local-only and must not be stored in k_config.")
        if app_config.is_placeholder(value):
            raise ValueError(f"Refusing to write placeholder value for {key}.")
        rows.append(
            {
                "key": key,
                "value": value,
                "is_secret": key in app_config.SECRET_KEYS,
                "description": KEY_DESCRIPTIONS.get(key, ""),
            }
        )
    return rows


def collect_env_overrides() -> Dict[str, str]:
    """Collect non-placeholder managed config values from current environment."""
    collected: Dict[str, str] = {}
    for key in app_config.MANAGED_KEYS:
        raw = os.getenv(key)
        if not app_config.is_placeholder(raw):
            collected[key] = str(raw).strip()
    return collected


def mask_value(value: Optional[str], is_secret: bool) -> str:
    if value is None:
        return "<unset>"
    if not is_secret:
        return str(value)
    text = str(value)
    if len(text) <= 6:
        return "***"
    return f"***...{text[-4:]}"


def format_masked_rows(rows: List[Dict[str, object]]) -> str:
    """Format `k_config` rows for console output with secret values masked."""
    if not rows:
        return "(k_config is empty)"
    lines = []
    for row in sorted(rows, key=lambda r: str(r.get("key", ""))):
        k = str(row.get("key", ""))
        v = row.get("value")
        is_sec = bool(row.get("is_secret")) or (k in app_config.SECRET_KEYS)
        tag = "[secret]" if is_sec else "[plain]"
        lines.append(f"{k} {tag} = {mask_value(None if v is None else str(v), is_sec)}")
    return "\n".join(lines)


def _upsert_rows(rows: List[Dict[str, object]]) -> None:
    if not rows:
        print("No keys provided to upsert.")
        return
    client = app_config.get_supabase_client()
    client.table(table_name("config")).upsert(rows, on_conflict="key").execute()
    keys = ", ".join(str(r["key"]) for r in rows)
    print(f"[OK] Upserted {len(rows)} key(s) into k_config: {keys}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Manage Kaizo Bot configuration in Supabase k_config.")
    parser.add_argument("--set", dest="set_pairs", action="append", default=[], metavar="KEY=VALUE", help="Set a config key in k_config.")
    parser.add_argument("--from-env", action="store_true", help="Seed non-placeholder managed keys from environment/.env.")
    parser.add_argument("--list", action="store_true", help="List keys stored in k_config (secrets masked).")
    parser.add_argument("--delete", dest="delete_keys", action="append", default=[], metavar="KEY", help="Delete a key from k_config.")
    args = parser.parse_args(argv)

    if args.set_pairs:
        _upsert_rows(build_upsert_rows(args.set_pairs))
    if args.from_env:
        env_vals = collect_env_overrides()
        pairs = [f"{k}={v}" for k, v in env_vals.items()]
        _upsert_rows(build_upsert_rows(pairs))
    if args.delete_keys:
        client = app_config.get_supabase_client()
        for key in args.delete_keys:
            client.table(table_name("config")).delete().eq("key", key.strip()).execute()
            print(f"[OK] Deleted key: {key.strip()}")
    if args.list:
        client = app_config.get_supabase_client()
        resp = client.table(table_name("config")).select("key, value, is_secret").execute()
        print(format_masked_rows(resp.data or []))

    if not (args.set_pairs or args.from_env or args.list or args.delete_keys):
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

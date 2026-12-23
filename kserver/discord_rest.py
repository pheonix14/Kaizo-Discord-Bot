"""Lightweight Discord REST API v10 client for standalone `kserver/` (no discord.py required)."""

from typing import Any, Dict, List, Optional, Set
import httpx

import config

DISCORD_API_BASE = "https://discord.com/api/v10"

_CHANNEL_TYPE_NAMES = {
    0: "text",
    2: "voice",
    4: "category",
    5: "news",
    13: "stage",
    15: "forum",
}


def _bot_headers() -> Dict[str, str]:
    token = config.DISCORD_BOT_TOKEN
    if not token:
        raise RuntimeError("DISCORD_BOT_TOKEN is not configured in k_config or environment.")
    return {
        "Authorization": f"Bot {token}",
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, json_body: Optional[Dict[str, Any]] = None, timeout: int = 10) -> Any:
    resp = httpx.request(method, f"{DISCORD_API_BASE}{path}", headers=_bot_headers(), json=json_body, timeout=timeout)
    resp.raise_for_status()
    if resp.status_code == 204 or not resp.content:
        return None
    return resp.json()


def get_bot_guild_ids() -> Set[str]:
    """Return the set of guild IDs the bot currently belongs to."""
    if not config.DISCORD_BOT_TOKEN:
        return set()
    try:
        data = _request("GET", "/users/@me/guilds?limit=200") or []
        return {str(g["id"]) for g in data if "id" in g}
    except Exception:
        return set()


def get_guild(guild_id: str) -> Optional[Dict[str, Any]]:
    try:
        return _request("GET", f"/guilds/{guild_id}?with_counts=true")
    except Exception:
        return None


def get_guild_channels(guild_id: str) -> List[Dict[str, Any]]:
    raw = _request("GET", f"/guilds/{guild_id}/channels") or []
    channels = []
    for ch in raw:
        t_int = ch.get("type", 0)
        channels.append({
            "id": str(ch["id"]),
            "name": ch.get("name", ""),
            "type": _CHANNEL_TYPE_NAMES.get(t_int, str(t_int)),
            "type_id": t_int,
            "parent_id": str(ch["parent_id"]) if ch.get("parent_id") else None,
            "permission_overwrites": ch.get("permission_overwrites", []),
        })
    return channels


def get_guild_roles(guild_id: str) -> List[Dict[str, Any]]:
    raw = _request("GET", f"/guilds/{guild_id}/roles") or []
    roles = []
    for r in raw:
        color_val = int(r.get("color") or 0)
        roles.append({
            "id": str(r["id"]),
            "name": r.get("name", ""),
            "color": f"#{color_val:06x}" if color_val else "#000000",
            "managed": bool(r.get("managed", False)),
            "position": int(r.get("position", 0)),
        })
    roles.sort(key=lambda item: item["position"], reverse=True)
    return roles


def create_channel(guild_id: str, name: str, channel_type: int = 0, parent_id: Optional[str] = None, permission_overwrites: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"name": name, "type": channel_type}
    if parent_id:
        body["parent_id"] = str(parent_id)
    if permission_overwrites:
        body["permission_overwrites"] = permission_overwrites
    return _request("POST", f"/guilds/{guild_id}/channels", json_body=body)


def edit_channel_name(channel_id: str, name: str) -> Dict[str, Any]:
    return _request("PATCH", f"/channels/{channel_id}", json_body={"name": name})


def get_channel(channel_id: str) -> Dict[str, Any]:
    return _request("GET", f"/channels/{channel_id}")


def edit_channel_permissions(
    channel_id: str,
    target_id: str,
    allow: int = 0,
    deny: int = 0,
    overwrite_type: int = 0,
) -> None:
    _request(
        "PUT",
        f"/channels/{channel_id}/permissions/{target_id}",
        json_body={"allow": str(allow), "deny": str(deny), "type": overwrite_type},
    )


def get_channel_messages(channel_id: str, limit: int = 25) -> List[Dict[str, Any]]:
    return _request("GET", f"/channels/{channel_id}/messages?limit={limit}") or []


def delete_message(channel_id: str, message_id: str) -> None:
    _request("DELETE", f"/channels/{channel_id}/messages/{message_id}")


def delete_channel(channel_id: str) -> None:
    _request("DELETE", f"/channels/{channel_id}")


def create_or_update_role(guild_id: str, name: str, color_hex: Optional[str] = None) -> Dict[str, Any]:
    color_int = 0
    if color_hex:
        color_int = int(color_hex.lstrip("#"), 16)
    existing = next((r for r in get_guild_roles(guild_id) if r["name"] == name), None)
    if existing:
        if color_hex:
            updated = _request("PATCH", f"/guilds/{guild_id}/roles/{existing['id']}", json_body={"color": color_int})
            return {"id": str(updated["id"]), "name": updated["name"], "color": f"#{int(updated.get('color') or 0):06x}" if updated.get("color") else "#99aab5"}
        return existing
    created = _request("POST", f"/guilds/{guild_id}/roles", json_body={"name": name, "color": color_int})
    cval = int(created.get("color") or 0)
    return {"id": str(created["id"]), "name": created["name"], "color": f"#{cval:06x}" if cval else "#99aab5"}


def send_message(channel_id: str, content: Optional[str] = None, embeds: Optional[List[Dict[str, Any]]] = None, components: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if content:
        body["content"] = content
    if embeds:
        body["embeds"] = embeds
    if components:
        body["components"] = components
    return _request("POST", f"/channels/{channel_id}/messages", json_body=body)

import asyncio
import datetime
import logging
import math
from typing import Any, Dict, List, Optional

import discord
from discord.ext import commands, tasks

from src.bot.presence import refresh_bot_status, set_bot_activity
from src.db import client as db_client
from src.web import fonts

logger = logging.getLogger("kaizo_bot.remote_tasks")

SERVER_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "gaming": {
        "name": "Gaming Server",
        "categories": [
            {"name": "◈ ─ INFORMATION ─ ◈", "channels": [{"name": "-rules", "type": "text"}, {"name": "-announcements", "type": "text"}]},
            {"name": "⬪ ٫ CHAT HUB ‧", "channels": [{"name": "₊-general-chat", "type": "text"}, {"name": "₊-clips-and-highlights", "type": "text"}]},
            {"name": "┇ ٫ VOICE LOBBIES | ", "channels": [{"name": "Lobby (No Mic)", "type": "voice"}, {"name": "Squad Room 1", "type": "voice"}, {"name": "Squad Room 2", "type": "voice"}]},
        ],
    },
    "community": {
        "name": "Community Server",
        "categories": [
            {"name": " ─ WELCOME GATE ─ ", "channels": [{"name": "◈-rules-and-info", "type": "text"}, {"name": "◈-events-feed", "type": "text"}]},
            {"name": "⬪ ٫ HANGOUT ZONE ‧", "channels": [{"name": "⁕-general-chat", "type": "text"}, {"name": "⁕-memes-and-media", "type": "text"}, {"name": "⁕-hobbies", "type": "text"}]},
            {"name": "┇ ٫ CHILL VOICES | ", "channels": [{"name": "Acoustic Lounge", "type": "voice"}, {"name": "Coffee Shop VC", "type": "voice"}]},
        ],
    },
    "creator": {
        "name": "Creator Server",
        "categories": [
            {"name": "◈ ─ BROADCAST ─ ◈", "channels": [{"name": "▲-rules", "type": "text"}, {"name": "▲-stream-alerts", "type": "text"}, {"name": "▲-upload-feed", "type": "text"}]},
            {"name": "⬪ ٫ SUBSCRIBER ROOMS ‧", "channels": [{"name": "-sub-lounge", "type": "text"}, {"name": "-exclusive-media", "type": "text"}]},
            {"name": "┇ ٫ RECORDING ZONE | ", "channels": [{"name": "Waiting Room", "type": "voice"}, {"name": "Recording Booth", "type": "voice"}]},
        ],
    },
    "tech": {
        "name": "Tech/Dev Server",
        "categories": [
            {"name": " ─ DOCUMENTATION ─ ", "channels": [{"name": "◈-guidelines", "type": "text"}, {"name": "◈-github-updates", "type": "text"}]},
            {"name": "⬪ ٫ TERMINAL ‧", "channels": [{"name": "⁕-general-coding", "type": "text"}, {"name": "⁕-resources", "type": "text"}, {"name": "⁕-help-desk", "type": "text"}]},
            {"name": "┇ ٫ VOICE DISCUSSIONS | ", "channels": [{"name": "Daily Standup", "type": "voice"}, {"name": "Pair Programming", "type": "voice"}]},
        ],
    },
    "anime": {
        "name": "Anime & Manga",
        "categories": [
            {"name": " ─ ANIME DIRECTORY ─ ", "channels": [{"name": "◈-rules-and-news", "type": "text"}, {"name": "◈-weekly-schedule", "type": "text"}]},
            {"name": "⬪ ٫ DISCUSSIONS ‧", "channels": [{"name": "₊-general-chat", "type": "text"}, {"name": "₊-anime-media", "type": "text"}, {"name": "₊-cosplay-and-art", "type": "text"}, {"name": "₊-recommendations", "type": "text"}]},
            {"name": "┇ ٫ WATCH PARTIES | ", "channels": [{"name": "Stream Room 1", "type": "voice"}, {"name": "Stream Room 2", "type": "voice"}]},
        ],
    },
    "study": {
        "name": "Study & Productivity",
        "categories": [
            {"name": "◈ ─ RECEPTION ─ ◈", "channels": [{"name": "-announcements", "type": "text"}, {"name": "-focus-resources", "type": "text"}]},
            {"name": "⬪ ٫ STUDY HALL ‧", "channels": [{"name": "⁕-general-desk", "type": "text"}, {"name": "⁕-pomodoro-timer", "type": "text"}, {"name": "⁕-weekly-goals", "type": "text"}]},
            {"name": "┇ ٫ SILENT LIBRARY | ", "channels": [{"name": "Quiet Room (Muted)", "type": "voice"}, {"name": "Study Session A", "type": "voice"}, {"name": "Study Session B", "type": "voice"}]},
        ],
    },
    "music": {
        "name": "Music & Lounge",
        "categories": [
            {"name": " ─ STATION DETAILS ─ ", "channels": [{"name": "⬪-rules", "type": "text"}, {"name": "⬪-music-events", "type": "text"}]},
            {"name": "⬪ ٫ MUSIC DECK ‧", "channels": [{"name": "-general-lounge", "type": "text"}, {"name": "-song-requests", "type": "text"}, {"name": "-playlist-sharing", "type": "text"}]},
            {"name": "┇ ٫ AUDIO ROOMS | ", "channels": [{"name": "Chill Corner", "type": "voice"}, {"name": "Live Stage", "type": "voice"}, {"name": "Stage Backstage", "type": "voice"}]},
        ],
    },
    "crypto": {
        "name": "Web3 & Crypto",
        "categories": [
            {"name": "◈ ─ HUB TELEMETRY ─ ◈", "channels": [{"name": "▲-rules-and-signals", "type": "text"}, {"name": "▲-market-updates", "type": "text"}]},
            {"name": "⬪ ٫ TRADING TERMINAL ‧", "channels": [{"name": "-general-discussion", "type": "text"}, {"name": "-charts-analysis", "type": "text"}, {"name": "-nft-showroom", "type": "text"}]},
            {"name": "┇ ٫ ALPHA LOUNGES | ", "channels": [{"name": "Alpha Lounge", "type": "voice"}, {"name": "Trading Desk VC", "type": "voice"}]},
        ],
    },
    "artistic": {
        "name": "Artistic Studio",
        "categories": [
            {"name": "┋  ─ 𝔠𝔯𝔢𝔞𝔱𝔦𝔳𝔢 𝔷𝔬𝔫𝔢 ─  ┋", "channels": [{"name": "-gallery-showroom", "type": "text"}, {"name": "-design-critique", "type": "text"}, {"name": "-commissions", "type": "text"}]},
            {"name": "┋ ⬪ ٫ 𝔭𝔬𝔯𝔱𝔣𝔬𝔩𝔦𝔬𝔰 ‧ ┋", "channels": [{"name": "⁕-digital-art", "type": "text"}, {"name": "⁕-traditional-art", "type": "text"}, {"name": "⁕-resources", "type": "text"}]},
            {"name": "┋ ┇ ٫ 𝔩𝔦𝔳𝔢 𝔡𝔯𝔞𝔴𝔦𝔫𝔤 |  ┋", "channels": [{"name": "Co-Working Space", "type": "voice"}, {"name": "Sketch & Chat", "type": "voice"}]},
        ],
    },
    "roleplay": {
        "name": "Neon Roleplay",
        "categories": [
            {"name": "┋  ─ ɴᴇᴏ-ᴛᴏᴋʏᴏ ─  ┋", "channels": [{"name": "◣-archives-lore", "type": "text"}, {"name": "◣-rules-and-signup", "type": "text"}]},
            {"name": "┋ ⬪ ٫ ʀᴘ ᴅɪsᴛʀɪᴄᴛs ‧ ┋", "channels": [{"name": "▲-neon-alley-rp", "type": "text"}, {"name": "▲-underground-bar", "type": "text"}, {"name": "▲-corporate-sector", "type": "text"}]},
            {"name": "┋ ┇ ٫ ᴠᴏɪᴄᴇ ʀᴘ |  ┋", "channels": [{"name": "Tavern VC", "type": "voice"}, {"name": "Campfire Stories", "type": "voice"}]},
        ],
    },
    "esports": {
        "name": "Esports Arena",
        "categories": [
            {"name": "┋ [SETTINGS] ─ ᴛᴏᴜʀɴᴀᴍᴇɴᴛ ʜǫ ─ [SETTINGS] ┋", "channels": [{"name": "▲-news-and-updates", "type": "text"}, {"name": "▲-schedule-brackets", "type": "text"}]},
            {"name": "┋ ⬪ ٫ ᴡᴀʀ ʀᴏᴏᴍs ‧ ┋", "channels": [{"name": "-scrim-results", "type": "text"}, {"name": "-strategy-chat", "type": "text"}, {"name": "-vod-reviews", "type": "text"}]},
            {"name": "┋ ┇ ٫ ᴄᴏᴍᴘᴇᴛɪᴛɪᴠᴇ ᴠᴄs |  ┋", "channels": [{"name": "Team Alpha VC", "type": "voice"}, {"name": "Team Beta VC", "type": "voice"}, {"name": "Tournament Main", "type": "voice"}]},
        ],
    },
    "chill_cafe": {
        "name": "Cozy Cafe",
        "categories": [
            {"name": "┋  ─ 𝓒𝓪𝓯𝓮 𝓡𝓮𝓬𝓮𝓹𝓽𝓲𝓸𝓷 ─  ┋", "channels": [{"name": "◈-rules-and-menu", "type": "text"}, {"name": "◈-announcements", "type": "text"}]},
            {"name": "┋ ⬪ ٫ 𝓒𝓱𝓲𝓵𝓵 𝓣𝓪𝓫𝓵𝓮𝓼 ‧ ┋", "channels": [{"name": "⁕-fireside-chat", "type": "text"}, {"name": "⁕-media-sharing", "type": "text"}, {"name": "⁕-bot-commands", "type": "text"}]},
            {"name": "┋ ┇ ٫ 𝓒𝓸𝓯𝓯𝓮𝓮 𝓑𝓻𝓮𝓪𝓴𝓼 |  ┋", "channels": [{"name": "Cozy Fireplace", "type": "voice"}, {"name": "Lofi Bar", "type": "voice"}]},
        ],
    },
}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _format_channel_name(raw_name: str, font_id: str, pattern: Optional[str]) -> str:
    clean = fonts.clean_styled_string(raw_name.replace("-", " "))
    styled = fonts.apply_font_to_string(clean, font_id)
    if pattern:
        if "{word}" in pattern:
            styled = pattern.replace("{word}", styled)
        elif "{char}" in pattern:
            styled = "".join(pattern.replace("{char}", c) if c != " " else " " for c in styled)
    return styled


class RemoteTasksCog(commands.Cog, name="RemoteTasks"):
    """Polls Supabase `k_bot_tasks` for remote `kserver/` control-panel jobs and publishes bot heartbeats."""

    def __init__(self, bot: commands.Bot, start_loops: bool = True):
        self.bot = bot
        self._start_loops = start_loops
        self._in_flight: set[str] = set()
        self._heartbeat_count = 0

    async def cog_load(self):
        if self._start_loops:
            self.poll_tasks_loop.start()
            self.heartbeat_loop.start()

    def cog_unload(self):
        if self.poll_tasks_loop.is_running():
            self.poll_tasks_loop.cancel()
        if self.heartbeat_loop.is_running():
            self.heartbeat_loop.cancel()

    def _update_task(self, task_id: str, **fields: Any) -> None:
        fields["updated_at"] = _now_iso()
        try:
            db_client.table("bot_tasks").update(fields).eq("id", task_id).execute()
        except Exception as exc:
            logger.error(f"Failed updating k_bot_tasks row {task_id}: {exc}")

    @tasks.loop(seconds=10)
    async def poll_tasks_loop(self):
        if not self.bot.is_ready():
            return
        try:
            resp = await asyncio.to_thread(
                lambda: db_client.table("bot_tasks")
                .select("*")
                .eq("status", "pending")
                .order("created_at", desc=False)
                .limit(10)
                .execute()
            )
            for row in resp.data or []:
                tid = str(row.get("id") or "")
                if not tid or tid in self._in_flight:
                    continue
                self._in_flight.add(tid)
                try:
                    await self.process_task(row)
                finally:
                    self._in_flight.discard(tid)
        except Exception as exc:
            logger.error(f"Error polling k_bot_tasks: {exc}")

    @tasks.loop(seconds=45)
    async def heartbeat_loop(self):
        if self.bot.is_ready():
            await self.publish_heartbeat()

    @poll_tasks_loop.before_loop
    async def _before_poll_tasks(self):
        await self.bot.wait_until_ready()

    @heartbeat_loop.before_loop
    async def _before_heartbeat(self):
        await self.bot.wait_until_ready()

    async def publish_heartbeat(self) -> None:
        """Upsert live bot metrics into `k_awake_telemetry` for remote `kserver/` status checks."""
        try:
            ready = bool(self.bot.is_ready())
            latency = getattr(self.bot, "latency", None)
            latency_ms = "N/A"
            if ready and latency is not None and not math.isinf(latency):
                latency_ms = f"{round(latency * 1000)}ms"
            guilds_count = len(getattr(self.bot, "guilds", []) or [])
            users_count = len(getattr(self.bot, "users", []) or [])
            self._heartbeat_count += 1
            payload = {
                "node_url": "bot://wispbyte",
                "label": f"WISPBYTE BOT | guilds={guilds_count} users={users_count} latency={latency_ms}",
                "last_seen": _now_iso(),
                "ping_count": self._heartbeat_count,
                "peers": [f"guilds:{guilds_count}", f"users:{users_count}", f"latency:{latency_ms}"],
                "is_active": ready,
            }
            await asyncio.to_thread(lambda: db_client.table("awake_telemetry").upsert(payload).execute())
        except Exception as exc:
            logger.warning(f"Failed publishing bot heartbeat: {exc}")

    async def process_task(self, task: Dict[str, Any]) -> None:
        task_id = str(task["id"])
        guild_id = int(task["guild_id"])
        action = str(task.get("action") or "")
        payload = task.get("payload") or {}

        guild = self.bot.get_guild(guild_id)
        if not guild:
            await asyncio.to_thread(self._update_task, task_id, status="error", message="Guild not found")
            return

        handlers = {
            "server_font_apply": self._handle_font_apply,
            "server_bulkpermissions": self._handle_bulk_permissions,
            "server_apply_layout": self._handle_apply_layout,
            "server_template_apply": self._handle_template_apply,
            "stats_refresh_all": self._handle_stats_refresh,
            "create_mute_role": self._handle_create_mute_role,
            "stats_interval_val": self._handle_stats_interval,
            "deploy_ticket_panel": self._handle_deploy_ticket_panel,
        }
        handler = handlers.get(action)
        if not handler:
            await asyncio.to_thread(self._update_task, task_id, status="error", message=f"Unsupported action: {action}")
            return

        status_labels = {
            "server_font_apply": "Styling server channels...",
            "server_bulkpermissions": "Updating channel permissions...",
            "server_apply_layout": "Applying server layout...",
            "server_template_apply": f"Building {SERVER_TEMPLATES.get(str(payload.get('template_id') or ''), {}).get('name', 'server template')}...",
            "stats_refresh_all": "Refreshing server stats...",
            "create_mute_role": "Configuring mute role...",
            "stats_interval_val": "Updating stats interval...",
            "deploy_ticket_panel": "Locking ticket panel channel...",
        }
        try:
            await set_bot_activity(self.bot, status_labels[action], discord.ActivityType.playing)
            await handler(task_id, guild, payload)
        except Exception as exc:
            logger.error(f"Remote task {task_id} ({action}) failed: {exc}")
            await asyncio.to_thread(self._update_task, task_id, status="error", message=str(exc))
        finally:
            await refresh_bot_status(self.bot)

    async def _handle_font_apply(self, task_id: str, guild: discord.Guild, payload: Dict[str, Any]) -> None:
        font_id = str(payload.get("font_id") or "")
        target_channel_id = payload.get("channel_id")
        custom_name = payload.get("custom_name")
        affect_categories = bool(payload.get("affect_categories", False))
        pattern = payload.get("pattern")

        if target_channel_id and target_channel_id != "all":
            chan = guild.get_channel(int(target_channel_id))
            if not chan:
                await asyncio.to_thread(self._update_task, task_id, status="error", message="Channel not found")
                return
            base_name = custom_name if custom_name else chan.name
            new_name = _format_channel_name(base_name, font_id, pattern)
            if isinstance(chan, discord.TextChannel):
                new_name = new_name.replace(" ", "-")
            await chan.edit(name=new_name)
            await asyncio.to_thread(
                self._update_task,
                task_id,
                status="completed",
                progress=1,
                total=1,
                message=f"Successfully renamed channel to '{new_name}'!",
            )
            return

        cats = list(guild.categories) if affect_categories else []
        chans = [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)]
        total = len(cats) + len(chans)
        await asyncio.to_thread(
            self._update_task, task_id, status="running", progress=0, total=total, message="Starting font update..."
        )
        processed = 0
        for cat in cats:
            new_name = _format_channel_name(cat.name, font_id, pattern)
            if new_name != cat.name:
                await cat.edit(name=new_name)
                await asyncio.sleep(0.4)
            processed += 1
            await asyncio.to_thread(
                self._update_task, task_id, status="running", progress=processed, total=total, message=f"Renaming category: {cat.name}"
            )

        for chan in chans:
            new_name = _format_channel_name(chan.name, font_id, pattern)
            if isinstance(chan, discord.TextChannel):
                new_name = new_name.replace(" ", "-")
            if new_name != chan.name:
                await chan.edit(name=new_name)
                await asyncio.sleep(0.4)
            processed += 1
            await asyncio.to_thread(
                self._update_task, task_id, status="running", progress=processed, total=total, message=f"Renaming channel: {chan.name}"
            )

        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=total,
            total=total,
            message=f"Successfully applied font style '{font_id}'!",
        )

    async def _handle_bulk_permissions(self, task_id: str, guild: discord.Guild, payload: Dict[str, Any]) -> None:
        role_id = payload.get("role_id")
        preset = payload.get("preset")
        role = guild.get_role(int(role_id)) if role_id else None
        if not role or not preset:
            await asyncio.to_thread(self._update_task, task_id, status="error", message="Role or preset not found")
            return

        channels = [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)]
        total = len(channels)
        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="running",
            progress=0,
            total=total,
            message=f"Applying preset '{preset}' to {total} channels...",
        )

        ow = discord.PermissionOverwrite()
        if preset == "read_only":
            ow.read_messages, ow.send_messages, ow.connect, ow.speak = True, False, True, False
        elif preset == "member":
            ow.read_messages, ow.send_messages, ow.connect, ow.speak = True, True, True, True
        elif preset == "mod":
            ow.read_messages, ow.send_messages, ow.manage_messages = True, True, True
            ow.connect, ow.speak, ow.mute_members, ow.deafen_members, ow.move_members = True, True, True, True, True
        elif preset == "locked":
            ow.read_messages, ow.connect = False, False

        for idx, chan in enumerate(channels, start=1):
            overwrites = chan.overwrites
            overwrites[role] = ow
            await chan.edit(overwrites=overwrites)
            await asyncio.to_thread(
                self._update_task,
                task_id,
                status="running",
                progress=idx,
                total=total,
                message=f"Updating permissions for: {chan.name}",
            )
            await asyncio.sleep(0.4)

        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=total,
            total=total,
            message="Successfully applied bulk permissions to all channels!",
        )

    async def _handle_apply_layout(self, task_id: str, guild: discord.Guild, payload: Dict[str, Any]) -> None:
        chan_updates = (payload.get("layout") or {}).get("channels", {})
        total = len(chan_updates)
        await asyncio.to_thread(
            self._update_task, task_id, status="running", progress=0, total=total, message="Starting permission updates..."
        )
        for idx, (chan_id, chan_data) in enumerate(chan_updates.items(), start=1):
            chan = guild.get_channel(int(chan_id))
            if chan:
                overwrites = chan.overwrites
                if chan_data.get("public"):
                    if guild.default_role in overwrites:
                        overwrites[guild.default_role].read_messages = None
                else:
                    if guild.default_role not in overwrites:
                        overwrites[guild.default_role] = discord.PermissionOverwrite()
                    overwrites[guild.default_role].read_messages = False
                for r_id in chan_data.get("roles", []):
                    role = guild.get_role(int(r_id))
                    if role:
                        if role not in overwrites:
                            overwrites[role] = discord.PermissionOverwrite()
                        overwrites[role].read_messages = True
                await chan.edit(overwrites=overwrites)
                await asyncio.sleep(0.4)
            await asyncio.to_thread(
                self._update_task,
                task_id,
                status="running",
                progress=idx,
                total=total,
                message=f"Updated {idx}/{total} channels",
            )

        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=total,
            total=total,
            message="Server layout permissions successfully updated!",
        )

    async def _handle_template_apply(self, task_id: str, guild: discord.Guild, payload: Dict[str, Any]) -> None:
        template_id = str(payload.get("template_id") or "")
        tmpl = SERVER_TEMPLATES.get(template_id)
        if not tmpl:
            await asyncio.to_thread(self._update_task, task_id, status="error", message="Invalid template ID")
            return
        cats = tmpl["categories"]
        total = len(cats)
        await asyncio.to_thread(
            self._update_task, task_id, status="running", progress=0, total=total, message=f"Applying '{tmpl['name']}'..."
        )
        for idx, cat_data in enumerate(cats, start=1):
            cat = await guild.create_category(cat_data["name"])
            for chan in cat_data["channels"]:
                if chan["type"] == "text":
                    await guild.create_text_channel(chan["name"], category=cat)
                elif chan["type"] == "voice":
                    await guild.create_voice_channel(chan["name"], category=cat)
            await asyncio.to_thread(
                self._update_task, task_id, status="running", progress=idx, total=total, message=f"Created {cat_data['name']}"
            )
        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=total,
            total=total,
            message=f"Successfully applied '{tmpl['name']}' template!",
        )

    async def _handle_stats_refresh(self, task_id: str, guild: discord.Guild, _payload: Dict[str, Any]) -> None:
        settings = await asyncio.to_thread(db_client.get_guild_settings, str(guild.id))
        updated = 0
        checks = [
            ("counter_total_chan_id", "counter_total_fmt", "Total: {count}", lambda: guild.member_count),
            ("counter_online_chan_id", "counter_online_fmt", "Online: {count}", lambda: sum(1 for m in guild.members if m.status != discord.Status.offline)),
            ("counter_offline_chan_id", "counter_offline_fmt", "Offline: {count}", lambda: sum(1 for m in guild.members if m.status == discord.Status.offline)),
            ("counter_invc_chan_id", "counter_invc_fmt", "In VC: {count}", lambda: sum(1 for m in guild.members if m.voice)),
        ]
        for chan_key, fmt_key, default_fmt, counter_fn in checks:
            cid = settings.get(chan_key)
            if cid:
                chan = guild.get_channel(int(cid))
                if chan:
                    val = counter_fn()
                    fmt = settings.get(fmt_key) or default_fmt
                    new_name = fmt.replace("{count}", str(val)).replace("{value}", str(val))
                    if chan.name != new_name:
                        await chan.edit(name=new_name)
                        updated += 1
        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=1,
            total=1,
            message=f"Refreshed stats. Updated {updated} channels.",
        )

    async def _handle_create_mute_role(self, task_id: str, guild: discord.Guild, _payload: Dict[str, Any]) -> None:
        role = discord.utils.get(guild.roles, name="Muted") or discord.utils.get(guild.roles, name="Flagged")
        if not role:
            role = await guild.create_role(
                name="Muted",
                color=discord.Color.dark_grey(),
                reason="Mute/Flag role created via Dashboard",
            )
        tasks_list = []
        for ch in guild.channels:
            if isinstance(ch, discord.TextChannel):
                tasks_list.append(ch.set_permissions(role, send_messages=False, add_reactions=False, reason="Muted override set via Dashboard"))
            elif isinstance(ch, discord.VoiceChannel):
                tasks_list.append(ch.set_permissions(role, speak=False, reason="Muted override set via Dashboard"))
        if tasks_list:
            await asyncio.gather(*tasks_list, return_exceptions=True)

        await asyncio.to_thread(db_client.update_guild_settings, str(guild.id), {"mute_role": str(role.id)})
        db_client.clear_guild_cache(str(guild.id))
        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=1,
            total=1,
            message=f"Configured mute role '{role.name}' ({role.id}).",
        )

    async def _handle_stats_interval(self, task_id: str, _guild: discord.Guild, payload: Dict[str, Any]) -> None:
        raw_interval = int(payload.get("interval", 10))
        cog = self.bot.get_cog("Stats")
        if raw_interval <= 0:
            if cog and hasattr(cog, "stats_loop") and cog.stats_loop.is_running():
                cog.stats_loop.cancel()
            msg = "Disabled automatic stats refresh."
        else:
            interval = max(1, min(60, raw_interval))
            if cog and hasattr(cog, "stats_loop") and hasattr(cog.stats_loop, "change_interval"):
                cog.stats_loop.change_interval(minutes=interval)
                if hasattr(cog.stats_loop, "is_running") and not cog.stats_loop.is_running():
                    cog.stats_loop.start()
            msg = f"Updated stats refresh interval to {interval}m."
        await asyncio.to_thread(
            self._update_task,
            task_id,
            status="completed",
            progress=1,
            total=1,
            message=msg,
        )

    async def _handle_deploy_ticket_panel(self, task_id: str, guild: discord.Guild, payload: Dict[str, Any]) -> None:
        from src.bot.cogs.tickets import deploy_ticket_panel

        settings = await asyncio.to_thread(db_client.get_guild_settings, str(guild.id))
        merged = dict(settings)
        if isinstance(payload, dict):
            merged.update({k: v for k, v in payload.items() if v is not None})
        bot_id = getattr(getattr(self.bot, "user", None), "id", None)
        result = await deploy_ticket_panel(guild, merged, bot_user_id=bot_id)
        if result.get("success"):
            await asyncio.to_thread(
                self._update_task,
                task_id,
                status="completed",
                progress=1,
                total=1,
                message=f"Locked #{result.get('channel_name')} and posted Open Ticket button.",
            )
        else:
            await asyncio.to_thread(
                self._update_task,
                task_id,
                status="error",
                message=result.get("error") or "Failed to deploy ticket panel.",
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(RemoteTasksCog(bot))

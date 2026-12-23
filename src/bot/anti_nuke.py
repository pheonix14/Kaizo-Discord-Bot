import asyncio
import logging
import time
from typing import Dict, List, Optional, Tuple

import discord

from src.db import client as db_client

logger = logging.getLogger("kaizo_bot.anti_nuke")

_DANGEROUS_PERMS = (
    "administrator",
    "ban_members",
    "kick_members",
    "manage_channels",
    "manage_roles",
    "manage_guild",
    "manage_webhooks",
)


class AntiNukeEngine:
    """Enforces guild anti-nuke thresholds (bans, kicks, channel/role deletions, bot adds)."""

    def __init__(self, bot: discord.Client):
        self.bot = bot
        # (guild_id, executor_id, action_type) -> list of monotonic/wall timestamps
        self._events: Dict[Tuple[str, str, str], List[float]] = {}

    def _is_immune(self, guild: discord.Guild, executor_id: int, whitelist_ids: List[str]) -> bool:
        if self.bot.user and executor_id == self.bot.user.id:
            return True
        if executor_id == guild.owner_id:
            return True
        return str(executor_id) in whitelist_ids

    async def _find_recent_executor(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: Optional[int] = None,
    ) -> Optional[discord.abc.User]:
        try:
            async for entry in guild.audit_logs(limit=5, action=action):
                if target_id is None or (entry.target and getattr(entry.target, "id", None) == target_id):
                    return entry.user
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Unable to read audit logs for guild %s (%s): %s", guild.id, action, exc)
        return None

    async def _quarantine_executor(self, guild: discord.Guild, executor: discord.abc.User, reason: str) -> str:
        member = executor if isinstance(executor, discord.Member) else guild.get_member(executor.id)
        if member is None:
            try:
                member = await guild.fetch_member(executor.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

        if member is None:
            return "Logged (executor not in guild)"

        dangerous_roles = [
            r for r in getattr(member, "roles", [])
            if not r.is_default() and any(getattr(r.permissions, perm, False) for perm in _DANGEROUS_PERMS)
        ]
        if dangerous_roles:
            try:
                await member.remove_roles(*dangerous_roles, reason=reason)
                return f"Stripped {len(dangerous_roles)} privileged role(s)"
            except (discord.Forbidden, discord.HTTPException):
                pass

        try:
            await member.kick(reason=reason)
            return "Kicked executor"
        except (discord.Forbidden, discord.HTTPException):
            return "Blocked/Logged (insufficient permissions to punish executor)"

    async def _notify_modlog(self, guild: discord.Guild, settings: dict, title: str, description: str) -> None:
        modlog_id = settings.get("mod_log_channel") or settings.get("log_channel_id")
        if not modlog_id:
            return
        try:
            cid = int(str(modlog_id).strip())
        except ValueError:
            return
        channel = guild.get_channel(cid)
        if channel is None:
            return
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.red(),
            timestamp=discord.utils.utcnow(),
        )
        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

    async def _record_and_enforce(
        self,
        guild: discord.Guild,
        action_type: str,
        audit_action: discord.AuditLogAction,
        limit_key: str,
        window_key: str,
        default_limit: int,
        default_window: int,
        target_id: Optional[int] = None,
    ) -> None:
        guild_id = str(guild.id)
        settings = await asyncio.to_thread(db_client.get_guild_settings, guild_id, guild.name)
        if not settings.get("is_active", True):
            return

        executor = await self._find_recent_executor(guild, audit_action, target_id=target_id)
        if not executor:
            return

        whitelist_ids = await asyncio.to_thread(db_client.get_guild_whitelist, guild_id)
        if self._is_immune(guild, executor.id, whitelist_ids):
            return

        limit = max(1, int(settings.get(limit_key) or default_limit))
        window = max(1, int(settings.get(window_key) or default_window))
        now = time.time()

        key = (guild_id, str(executor.id), action_type)
        timestamps = [ts for ts in self._events.get(key, []) if ts >= now - window]
        timestamps.append(now)
        self._events[key] = timestamps

        if len(timestamps) < limit:
            return

        self._events[key] = []
        reason = f"Anti-Nuke ({action_type}): {len(timestamps)} actions in {window}s (limit: {limit})"
        action_taken = await self._quarantine_executor(guild, executor, reason)
        await asyncio.to_thread(
            db_client.log_protection_event,
            guild_id,
            f"anti_nuke_{action_type}",
            str(executor.id),
            str(executor),
            action_taken,
            reason,
        )
        await self._notify_modlog(
            guild,
            settings,
            "[Anti-Nuke] Protection Triggered",
            f"**Executor:** {executor} ({executor.id})\n**Event:** {action_type}\n**Action:** {action_taken}\n**Details:** {reason}",
        )

    async def handle_member_ban(self, guild: discord.Guild, user: discord.abc.User) -> None:
        await self._record_and_enforce(
            guild, "ban", discord.AuditLogAction.ban, "anti_ban_limit", "anti_ban_time_frame", 3, 60, target_id=user.id
        )

    async def handle_member_remove(self, member: discord.Member) -> None:
        await self._record_and_enforce(
            member.guild, "kick", discord.AuditLogAction.kick, "anti_kick_limit", "anti_kick_time_frame", 3, 60, target_id=member.id
        )

    async def handle_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self._record_and_enforce(
            channel.guild,
            "channel_delete",
            discord.AuditLogAction.channel_delete,
            "anti_channel_delete_limit",
            "anti_channel_delete_time_frame",
            2,
            60,
            target_id=channel.id,
        )

    async def handle_role_delete(self, role: discord.Role) -> None:
        await self._record_and_enforce(
            role.guild,
            "role_delete",
            discord.AuditLogAction.role_delete,
            "anti_role_delete_limit",
            "anti_role_delete_time_frame",
            2,
            60,
            target_id=role.id,
        )

    async def handle_member_join(self, member: discord.Member) -> None:
        if not member.bot:
            return
        guild = member.guild
        guild_id = str(guild.id)
        settings = await asyncio.to_thread(db_client.get_guild_settings, guild_id, guild.name)
        if not settings.get("is_active", True) or not settings.get("anti_bot_add", True):
            return

        inviter = await self._find_recent_executor(guild, discord.AuditLogAction.bot_add, target_id=member.id)
        whitelist_ids = await asyncio.to_thread(db_client.get_guild_whitelist, guild_id)
        if inviter and self._is_immune(guild, inviter.id, whitelist_ids):
            return

        reason = f"Anti-Bot Protection: unauthorized bot {member} ({member.id}) added"
        if inviter:
            reason += f" by {inviter} ({inviter.id})"
        try:
            await member.kick(reason=reason)
            action_taken = "Kicked unauthorized bot"
        except (discord.Forbidden, discord.HTTPException):
            action_taken = "Alerted (missing kick permissions)"

        executor_id = str(inviter.id) if inviter else str(member.id)
        executor_tag = str(inviter) if inviter else str(member)
        await asyncio.to_thread(
            db_client.log_protection_event,
            guild_id,
            "anti_bot_add",
            executor_id,
            executor_tag,
            action_taken,
            reason,
        )
        await self._notify_modlog(
            guild,
            settings,
            "[Anti-Nuke] Unauthorized Bot Blocked",
            f"**Bot:** {member} ({member.id})\n**Inviter:** {executor_tag}\n**Action:** {action_taken}",
        )

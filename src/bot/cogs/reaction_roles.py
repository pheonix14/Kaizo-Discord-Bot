import asyncio
import json
import logging
from typing import Any, Dict, List, Set

import discord
from discord import app_commands
from discord.ext import commands

from src.db import client as db_client

logger = logging.getLogger("kaizo_bot.reaction_roles")


def _extract_select_option_role_ids(message: Any, custom_id: str) -> Set[int]:
    role_ids: Set[int] = set()
    if not message:
        return role_ids
    for row in getattr(message, "components", None) or []:
        children = getattr(row, "children", None) or []
        for child in children:
            if getattr(child, "custom_id", None) == custom_id:
                for opt in getattr(child, "options", None) or []:
                    val = str(getattr(opt, "value", "") or "").strip()
                    if val.isdigit():
                        role_ids.add(int(val))
    return role_ids


class ReactionRolesCog(commands.Cog, name="Reaction Roles"):
    """Reaction role and self-role picker commands and listeners."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # Maps message_id -> { emoji: role_id }
        self.rr_data: Dict[int, Dict[str, int]] = {}

    async def cog_load(self):
        await self._load_reaction_roles_from_db()

    async def _load_reaction_roles_from_db(self) -> None:
        try:
            resp = await asyncio.to_thread(
                lambda: db_client.table("reaction_roles").select("*").execute()
            )
            loaded: Dict[int, Dict[str, int]] = {}
            for row in (getattr(resp, "data", None) or []):
                emoji_val = str(row.get("emoji") or "")
                if not emoji_val or emoji_val.startswith("BUTTON:") or emoji_val.startswith("SELECT:"):
                    continue
                msg_raw = str(row.get("message_id") or "").strip()
                role_raw = str(row.get("role_id") or "").strip()
                if not msg_raw.isdigit() or not role_raw.isdigit():
                    continue
                loaded.setdefault(int(msg_raw), {})[emoji_val] = int(role_raw)
            self.rr_data = loaded
        except Exception as exc:
            logger.warning(f"Failed loading reaction roles from DB: {exc}")

    @commands.hybrid_group(name="rr", description="Reaction roles system.", fallback="help")
    @commands.has_permissions(manage_roles=True)
    async def rr_group(self, ctx: commands.Context):
        if ctx.invoked_subcommand is None:
            embed = discord.Embed(
                title="🎭 Kaizo — Self & Reaction Roles",
                description="Manage emoji reaction roles or deploy interactive button/dropdown role pickers via the Dashboard.",
                color=0x0AFFE4,
            )
            embed.add_field(
                name="• rr add <message_id> <emoji> <role>",
                value="Attach a reaction role to an existing message in this channel.",
                inline=False,
            )
            embed.add_field(
                name="• rr remove <message_id> <emoji>",
                value="Remove an emoji reaction role from a message.",
                inline=False,
            )
            embed.add_field(
                name="• rr list",
                value="List configured reaction roles and self-role pickers for this server.",
                inline=False,
            )
            await ctx.send(embed=embed)

    @rr_group.command(name="add", description="Add a reaction role to a message.")
    @app_commands.describe(message_id="The message ID", emoji="The emoji to react with", role="The role to give")
    @commands.has_permissions(manage_roles=True)
    async def rr_add(self, ctx: commands.Context, message_id: str, emoji: str, role: discord.Role):
        try:
            msg = await ctx.channel.fetch_message(int(message_id))
        except (ValueError, discord.NotFound):
            return await ctx.send("❌ Could not find that message in this channel.")

        if role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
            return await ctx.send("❌ You cannot assign a role higher or equal to your own.")
        if role >= ctx.guild.me.top_role:
            return await ctx.send("❌ I cannot assign a role higher or equal to my own.")

        await msg.add_reaction(emoji)

        msg_id = msg.id
        if msg_id not in self.rr_data:
            self.rr_data[msg_id] = {}
        self.rr_data[msg_id][emoji] = role.id

        try:
            row = {
                "guild_id": str(ctx.guild.id),
                "message_id": str(msg_id),
                "channel_id": str(ctx.channel.id),
                "emoji": emoji,
                "role_id": str(role.id),
            }
            await asyncio.to_thread(
                lambda: db_client.table("reaction_roles")
                .upsert(row, on_conflict="guild_id,message_id,emoji")
                .execute()
            )
        except Exception as exc:
            logger.warning(f"Failed saving reaction role to DB: {exc}")

        await ctx.send(
            embed=discord.Embed(
                description=f"✅ Added {role.mention} for reaction {emoji} on message `{msg_id}`.",
                color=discord.Color.green(),
            )
        )

    @rr_group.command(name="remove", description="Remove a reaction role from a message.")
    @app_commands.describe(message_id="The message ID", emoji="The emoji to remove")
    @commands.has_permissions(manage_roles=True)
    async def rr_remove(self, ctx: commands.Context, message_id: str, emoji: str):
        try:
            msg_id = int(message_id)
        except ValueError:
            return await ctx.send("❌ Invalid message ID.")

        removed = False
        if msg_id in self.rr_data and emoji in self.rr_data[msg_id]:
            del self.rr_data[msg_id][emoji]
            if not self.rr_data[msg_id]:
                del self.rr_data[msg_id]
            removed = True

        try:
            resp = await asyncio.to_thread(
                lambda: db_client.table("reaction_roles")
                .delete()
                .eq("guild_id", str(ctx.guild.id))
                .eq("message_id", str(msg_id))
                .eq("emoji", emoji)
                .execute()
            )
            if getattr(resp, "data", None):
                removed = True
        except Exception as exc:
            logger.warning(f"Failed removing reaction role from DB: {exc}")

        if removed:
            await ctx.send(
                embed=discord.Embed(
                    description=f"✅ Removed reaction role for {emoji} on message `{msg_id}`.",
                    color=discord.Color.green(),
                )
            )
        else:
            await ctx.send("❌ No reaction role found for that emoji on that message.")

    @rr_group.command(name="list", description="List active reaction and self-role pickers for this server.")
    @commands.has_permissions(manage_roles=True)
    async def rr_list(self, ctx: commands.Context):
        try:
            resp = await asyncio.to_thread(
                lambda: db_client.table("reaction_roles")
                .select("*")
                .eq("guild_id", str(ctx.guild.id))
                .execute()
            )
            rows = getattr(resp, "data", None) or []
        except Exception as exc:
            return await ctx.send(f"❌ Failed to query reaction roles: {exc}")

        if not rows:
            return await ctx.send("No reaction roles or self-role pickers are configured yet.")

        lines: List[str] = []
        for row in rows[:20]:
            emoji_raw = str(row.get("emoji") or "")
            role_id = str(row.get("role_id") or "")
            ch_id = str(row.get("channel_id") or "")
            msg_id = str(row.get("message_id") or "")
            role_mention = f"<@&{role_id}>" if role_id.isdigit() else role_id
            if emoji_raw.startswith("BUTTON:") or emoji_raw.startswith("SELECT:"):
                kind = "Dropdown" if emoji_raw.startswith("SELECT:") else "Button"
                try:
                    cfg = json.loads(emoji_raw.split(":", 1)[1])
                    label = cfg.get("label") or role_id
                except Exception:
                    label = role_id
                lines.append(f"• **{kind}** `{label}` → {role_mention} (<#{ch_id}> / `{msg_id}`)")
            else:
                lines.append(f"• **Reaction** {emoji_raw} → {role_mention} (<#{ch_id}> / `{msg_id}`)")

        embed = discord.Embed(
            title="🎭 Configured Self & Reaction Roles",
            description="\n".join(lines),
            color=0x0AFFE4,
        )
        await ctx.send(embed=embed)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if self.bot.user and payload.user_id == self.bot.user.id:
            return

        if payload.message_id in self.rr_data:
            emoji_str = str(payload.emoji)
            if emoji_str in self.rr_data[payload.message_id]:
                guild = self.bot.get_guild(payload.guild_id)
                if not guild:
                    return
                role = guild.get_role(self.rr_data[payload.message_id][emoji_str])
                member = guild.get_member(payload.user_id)
                if role and member:
                    try:
                        await member.add_roles(role, reason="Reaction Role")
                    except discord.Forbidden:
                        pass

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if self.bot.user and payload.user_id == self.bot.user.id:
            return

        if payload.message_id in self.rr_data:
            emoji_str = str(payload.emoji)
            if emoji_str in self.rr_data[payload.message_id]:
                guild = self.bot.get_guild(payload.guild_id)
                if not guild:
                    return
                role = guild.get_role(self.rr_data[payload.message_id][emoji_str])
                member = guild.get_member(payload.user_id)
                if role and member:
                    try:
                        await member.remove_roles(role, reason="Reaction Role Removal")
                    except discord.Forbidden:
                        pass

    async def _handle_button_selfrole(self, interaction: discord.Interaction, custom_id: str) -> None:
        parts = custom_id.split(":")
        if len(parts) < 3:
            return

        mode, role_id_str = parts[1], parts[2]
        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild
        if not guild:
            return
        if not guild.me.guild_permissions.manage_roles:
            return await interaction.followup.send(
                "❌ I am missing the `Manage Roles` permission on this server.",
                ephemeral=True,
            )

        try:
            role_id = int(role_id_str)
        except ValueError:
            return await interaction.followup.send("❌ Invalid role configuration.", ephemeral=True)

        role = guild.get_role(role_id)
        if not role:
            return await interaction.followup.send("❌ Role not found on this server.", ephemeral=True)

        if role >= guild.me.top_role:
            return await interaction.followup.send(
                f"❌ I cannot manage **{role.name}** because it is above or equal to my highest role.",
                ephemeral=True,
            )

        member = interaction.user
        if not isinstance(member, discord.Member):
            return

        has_role = any(r.id == role.id for r in member.roles)
        try:
            if mode == "toggle":
                if has_role:
                    await member.remove_roles(role, reason="Self role removal via button click")
                    await interaction.followup.send(f"➖ Removed role **{role.name}**.", ephemeral=True)
                else:
                    await member.add_roles(role, reason="Self role addition via button click")
                    await interaction.followup.send(f"➕ Added role **{role.name}**.", ephemeral=True)
            elif mode == "add":
                if has_role:
                    await interaction.followup.send(f"✅ You already have the **{role.name}** role.", ephemeral=True)
                else:
                    await member.add_roles(role, reason="Self role addition via button click")
                    await interaction.followup.send(f"➕ Added role **{role.name}**.", ephemeral=True)
            elif mode == "remove":
                if not has_role:
                    await interaction.followup.send(f"ℹ️ You do not have the **{role.name}** role.", ephemeral=True)
                else:
                    await member.remove_roles(role, reason="Self role removal via button click")
                    await interaction.followup.send(f"➖ Removed role **{role.name}**.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I lack permissions to manage roles. Please check my role hierarchy.",
                ephemeral=True,
            )
        except Exception as exc:
            await interaction.followup.send(f"❌ Error occurred: {exc}", ephemeral=True)

    async def _handle_select_selfrole(self, interaction: discord.Interaction, custom_id: str) -> None:
        parts = custom_id.split(":")
        mode = parts[1] if len(parts) >= 2 else "sync"

        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return

        if not guild.me.guild_permissions.manage_roles:
            return await interaction.followup.send(
                "❌ I am missing the `Manage Roles` permission on this server.",
                ephemeral=True,
            )

        data = interaction.data or {}
        selected_ids = {int(v) for v in (data.get("values") or []) if str(v).isdigit()}
        managed_ids = _extract_select_option_role_ids(getattr(interaction, "message", None), custom_id)
        if not managed_ids:
            managed_ids = set(selected_ids)

        current_role_ids = {r.id for r in member.roles}
        added: List[str] = []
        removed: List[str] = []
        skipped: List[str] = []

        target_add = selected_ids if mode in ("sync", "toggle", "add") else set()
        target_remove = (
            (managed_ids - selected_ids) if mode in ("sync", "toggle") else (selected_ids if mode == "remove" else set())
        )

        for rid in target_add:
            if rid in current_role_ids:
                continue
            role = guild.get_role(rid)
            if not role:
                continue
            if role >= guild.me.top_role:
                skipped.append(role.name)
                continue
            try:
                await member.add_roles(role, reason="Self role picker selection")
                added.append(role.name)
            except discord.Forbidden:
                skipped.append(role.name)

        for rid in target_remove:
            if rid not in current_role_ids:
                continue
            role = guild.get_role(rid)
            if not role:
                continue
            if role >= guild.me.top_role:
                skipped.append(role.name)
                continue
            try:
                await member.remove_roles(role, reason="Self role picker deselection")
                removed.append(role.name)
            except discord.Forbidden:
                skipped.append(role.name)

        summary: List[str] = []
        if added:
            summary.append(f"➕ **Added:** {', '.join(added)}")
        if removed:
            summary.append(f"➖ **Removed:** {', '.join(removed)}")
        if skipped:
            summary.append(f"⚠️ **Skipped (role above bot):** {', '.join(skipped)}")
        if not summary:
            summary.append("No role changes were needed.")

        await interaction.followup.send("\n".join(summary), ephemeral=True)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return

        data = interaction.data or {}
        custom_id = str(data.get("custom_id") or "")
        if custom_id.startswith("selfrole:"):
            await self._handle_button_selfrole(interaction, custom_id)
        elif custom_id.startswith("selfrole_select:"):
            await self._handle_select_selfrole(interaction, custom_id)


async def setup(bot: commands.Bot):
    await bot.add_cog(ReactionRolesCog(bot))

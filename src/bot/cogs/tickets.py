import asyncio
import io
import logging
import re
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import app_commands
from discord.ext import commands

from src.db import client as db_client

logger = logging.getLogger("kaizo_bot.tickets")


def _safe_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    text = str(val).strip()
    if not text.isdigit():
        return None
    return int(text)


def _parse_hex_color(raw: Any, default: int = 0x0AFFE4) -> int:
    if not raw:
        return default
    text = str(raw).strip().lstrip("#")
    try:
        return int(text, 16)
    except (TypeError, ValueError):
        return default


def _sanitize_ticket_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:40].strip("-")
    return slug or "user"


def _is_ticket_channel(channel: Any) -> bool:
    topic = getattr(channel, "topic", None) or ""
    name = getattr(channel, "name", "") or ""
    return "ticket-owner:" in topic or name.startswith("ticket-")


def _extract_ticket_owner_id(channel: Any) -> Optional[int]:
    topic = getattr(channel, "topic", None) or ""
    match = re.search(r"ticket-owner:(\d+)", topic)
    return int(match.group(1)) if match else None


def _is_ticket_authorized(
    member: Any,
    channel: Any,
    settings: Optional[Dict[str, Any]] = None,
) -> bool:
    if not member:
        return False
    owner_id = _extract_ticket_owner_id(channel)
    if owner_id is not None and getattr(member, "id", None) == owner_id:
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_channels", False)):
        return True
    support_role_id = _safe_int((settings or {}).get("ticket_support_role"))
    if support_role_id is not None:
        if any(getattr(r, "id", None) == support_role_id for r in (getattr(member, "roles", None) or [])):
            return True
    return False


def _get_open_user_tickets(guild: discord.Guild, user_id: int, safe_slug: str) -> List[discord.TextChannel]:
    matches: List[discord.TextChannel] = []
    prefix_exact = f"ticket-{safe_slug}"
    for ch in getattr(guild, "text_channels", None) or []:
        topic = getattr(ch, "topic", None) or ""
        name = getattr(ch, "name", "") or ""
        if f"ticket-owner:{user_id}" in topic or name == prefix_exact or name.startswith(f"{prefix_exact}-"):
            matches.append(ch)
    return matches


def _build_ticket_panel_embed(guild: discord.Guild, settings: Dict[str, Any]) -> discord.Embed:
    description = str(settings.get("ticket_panel_message") or "").strip()
    if not description:
        description = (
            "Need help from our team? Click **Open Ticket** below to start a private support thread."
        )
    embed = discord.Embed(
        title="🎫 Support Tickets",
        description=description,
        color=_parse_hex_color(settings.get("embed_color"), default=0x0AFFE4),
    )
    if getattr(guild, "name", None):
        embed.set_footer(text=f"{guild.name} • Support Desk")
    return embed


async def _resolve_channel(guild: discord.Guild, channel_id: int) -> Optional[discord.abc.GuildChannel]:
    channel = guild.get_channel(channel_id)
    if channel is None and hasattr(guild, "fetch_channel"):
        try:
            channel = await guild.fetch_channel(channel_id)
        except Exception:
            channel = None
    return channel


async def lock_ticket_panel_channel(
    channel: discord.TextChannel,
    guild: discord.Guild,
    support_role: Optional[discord.Role] = None,
) -> None:
    """Lock the ticket panel channel so members can read & press Open Ticket but cannot chat."""
    ev_ow = channel.overwrites_for(guild.default_role)
    ev_ow.read_messages = True
    ev_ow.read_message_history = True
    ev_ow.send_messages = False
    ev_ow.send_messages_in_threads = False
    ev_ow.add_reactions = False
    await channel.set_permissions(
        guild.default_role,
        overwrite=ev_ow,
        reason="Kaizo Ticket System: lock panel channel for Open Ticket button",
    )

    if getattr(guild, "me", None) is not None:
        me_ow = channel.overwrites_for(guild.me)
        me_ow.read_messages = True
        me_ow.send_messages = True
        me_ow.embed_links = True
        me_ow.read_message_history = True
        me_ow.manage_channels = True
        me_ow.manage_messages = True
        await channel.set_permissions(
            guild.me,
            overwrite=me_ow,
            reason="Kaizo Ticket System: ensure bot access to locked panel channel",
        )

    if support_role is not None:
        sr_ow = channel.overwrites_for(support_role)
        sr_ow.read_messages = True
        sr_ow.read_message_history = True
        await channel.set_permissions(
            support_role,
            overwrite=sr_ow,
            reason="Kaizo Ticket System: ensure support role can view panel channel",
        )


async def deploy_ticket_panel(
    guild: discord.Guild,
    settings: Dict[str, Any],
    bot_user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Lock the configured ticket panel channel and post/refresh the Open Ticket button panel."""
    channel_id = _safe_int(settings.get("ticket_panel_channel"))
    if channel_id is None:
        return {"success": False, "error": "No ticket panel channel selected."}

    channel = await _resolve_channel(guild, channel_id)
    if channel is None or not isinstance(channel, discord.TextChannel):
        return {"success": False, "error": "Configured ticket panel channel was not found or is not a text channel."}

    support_role_id = _safe_int(settings.get("ticket_support_role"))
    support_role = guild.get_role(support_role_id) if support_role_id else None

    await lock_ticket_panel_channel(channel, guild, support_role=support_role)

    target_bot_id = bot_user_id or getattr(getattr(guild, "me", None), "id", None)
    try:
        async for msg in channel.history(limit=25):
            if target_bot_id and getattr(msg.author, "id", None) != target_bot_id:
                continue
            has_ticket_btn = any(
                getattr(child, "custom_id", None) == "create_ticket"
                for row in (getattr(msg, "components", None) or [])
                for child in (getattr(row, "children", None) or [])
            )
            if has_ticket_btn:
                try:
                    await msg.delete()
                except discord.HTTPException:
                    pass
    except Exception as exc:
        logger.debug(f"Could not scan old ticket panels in channel {channel.id}: {exc}")

    embed = _build_ticket_panel_embed(guild, settings)
    view = TicketPanel()
    sent_msg = await channel.send(embed=embed, view=view)
    return {
        "success": True,
        "channel_id": str(channel.id),
        "channel_name": channel.name,
        "message_id": str(sent_msg.id),
        "locked": True,
    }


async def _log_ticket_event(
    guild: discord.Guild,
    settings: Dict[str, Any],
    embed: discord.Embed,
    file: Optional[discord.File] = None,
) -> None:
    log_channel_id = _safe_int(settings.get("ticket_log_channel"))
    if log_channel_id is None:
        return
    log_channel = await _resolve_channel(guild, log_channel_id)
    if log_channel is None:
        return
    try:
        if file is not None:
            await log_channel.send(embed=embed, file=file)
        else:
            await log_channel.send(embed=embed)
    except Exception as exc:
        logger.warning(f"Failed to send ticket log in guild {guild.id}: {exc}")


async def _build_ticket_transcript(channel: discord.TextChannel, limit: int = 100) -> Optional[discord.File]:
    try:
        messages = [msg async for msg in channel.history(limit=limit, oldest_first=True)]
    except Exception:
        messages = []
    if not messages:
        return None
    lines = []
    for m in messages:
        ts = m.created_at.strftime("%Y-%m-%d %H:%M:%S") if getattr(m, "created_at", None) else "00:00:00"
        lines.append(f"[{ts}] {m.author}: {m.content}")
    content = "\n".join(lines)
    return discord.File(io.BytesIO(content.encode("utf-8")), filename=f"transcript-{channel.name}.txt")


async def _close_and_delete_ticket(
    channel: discord.TextChannel,
    guild: discord.Guild,
    actor: Any,
    settings: Dict[str, Any],
    send_notice: Callable[[str], Any],
) -> None:
    await send_notice("🔒 Closing ticket in 5 seconds...")
    transcript_file = await _build_ticket_transcript(channel, limit=100)
    log_embed = discord.Embed(
        title="🔒 Ticket Closed",
        description=(
            f"**Channel:** `#{channel.name}`\n"
            f"**Closed by:** {getattr(actor, 'mention', str(actor))}"
        ),
        color=0xEF4444,
    )
    owner_id = _extract_ticket_owner_id(channel)
    if owner_id:
        log_embed.add_field(name="Ticket Owner", value=f"<@{owner_id}>", inline=True)
    await _log_ticket_event(guild, settings, log_embed, file=transcript_file)
    await asyncio.sleep(5)
    try:
        await channel.delete(reason=f"Ticket closed by {actor}.")
    except discord.Forbidden:
        logger.warning(f"Missing permission to delete ticket channel {channel.id} in guild {guild.id}")


class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.red, custom_id="close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        channel = interaction.channel
        if not guild or not channel:
            return
        if not _is_ticket_channel(channel):
            return await interaction.response.send_message(
                "❌ This button can only close a ticket channel.",
                ephemeral=True,
            )

        settings = await asyncio.to_thread(db_client.get_guild_settings, str(guild.id))
        if not _is_ticket_authorized(interaction.user, channel, settings):
            return await interaction.response.send_message(
                "❌ Only the ticket creator, Support Staff, or moderators can close this ticket.",
                ephemeral=True,
            )

        await _close_and_delete_ticket(
            channel=channel,
            guild=guild,
            actor=interaction.user,
            settings=settings,
            send_notice=lambda msg: interaction.response.send_message(msg, ephemeral=False),
        )


class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", style=discord.ButtonStyle.blurple, custom_id="create_ticket")
    async def create_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        if not guild:
            return
        await interaction.response.defer(ephemeral=True)

        settings = await asyncio.to_thread(db_client.get_guild_settings, str(guild.id))
        if settings.get("ticket_enabled") is False:
            return await interaction.followup.send(
                "❌ The ticket system is currently disabled on this server.",
                ephemeral=True,
            )

        safe_slug = _sanitize_ticket_slug(getattr(interaction.user, "name", "user"))
        ticket_limit = max(1, int(settings.get("ticket_limit") or 1))
        open_tickets = _get_open_user_tickets(guild, interaction.user.id, safe_slug)
        if len(open_tickets) >= ticket_limit:
            mentions = ", ".join(ch.mention for ch in open_tickets[:3])
            return await interaction.followup.send(
                f"❌ You already reached your open ticket limit ({ticket_limit}): {mentions}",
                ephemeral=True,
            )

        category = None
        category_id = _safe_int(settings.get("ticket_category"))
        if category_id is not None:
            resolved_cat = await _resolve_channel(guild, category_id)
            if isinstance(resolved_cat, discord.CategoryChannel):
                category = resolved_cat
        if category is None:
            category = discord.utils.get(guild.categories, name="Tickets")
        if category is None:
            try:
                category = await guild.create_category("Tickets", reason="Kaizo Ticket System category")
            except discord.Forbidden:
                return await interaction.followup.send(
                    "❌ I need `Manage Channels` permission to create a Tickets category.",
                    ephemeral=True,
                )

        support_role_id = _safe_int(settings.get("ticket_support_role"))
        support_role = guild.get_role(support_role_id) if support_role_id else None

        existing_names = {getattr(ch, "name", "") for ch in (getattr(guild, "text_channels", None) or [])}
        channel_name = f"ticket-{safe_slug}"
        if channel_name in existing_names:
            idx = 2
            while f"{channel_name}-{idx}" in existing_names:
                idx += 1
            channel_name = f"{channel_name}-{idx}"

        overwrites: Dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            interaction.user: discord.PermissionOverwrite(
                read_messages=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True,
            ),
            guild.me: discord.PermissionOverwrite(
                read_messages=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
                read_message_history=True,
                embed_links=True,
            ),
        }
        if support_role is not None:
            overwrites[support_role] = discord.PermissionOverwrite(
                read_messages=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True,
                manage_messages=True,
            )

        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=category,
                overwrites=overwrites,
                topic=f"ticket-owner:{interaction.user.id}",
                reason=f"Ticket opened by {interaction.user}",
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ I lack permissions to create the private ticket channel.",
                ephemeral=True,
            )

        await interaction.followup.send(f"✅ Ticket created: {channel.mention}", ephemeral=True)

        embed = discord.Embed(
            title="🎫 Ticket Support",
            description="Please describe your issue here. Support staff will be with you shortly.",
            color=_parse_hex_color(settings.get("embed_color"), default=0x3498DB),
        )
        welcome_ping = f"Welcome {interaction.user.mention}!"
        if support_role is not None:
            welcome_ping += f" ({support_role.mention})"
        await channel.send(welcome_ping, embed=embed, view=TicketView())

        log_embed = discord.Embed(
            title="🎫 Ticket Opened",
            description=(
                f"**Ticket:** {channel.mention} (`#{channel.name}`)\n"
                f"**Opened by:** {interaction.user.mention}"
            ),
            color=0x10B981,
        )
        await _log_ticket_event(guild, settings, log_embed)


class TicketHelpView(discord.ui.View):
    def __init__(self, author_id: int):
        super().__init__(timeout=60.0)
        self.author_id = author_id
        self.current_page = 0

        self.pages = [
            # Page 1
            {
                "title": "[TICKET] Kaizo - Tickets Overview & Setup (Page 1/2)",
                "description": "Create locked support ticket panels with an Open Ticket button.",
                "fields": [
                    {
                        "name": "• ticket setup [#channel]",
                        "value": "Locks the ticket panel channel and posts the **Open Ticket** button.\n*Permissions Required:* `Manage Channels`\n*Usage:* `.ticket setup` or `/ticket setup`",
                    },
                    {
                        "name": "• Panel Button: Open Ticket",
                        "value": "Members click **Open Ticket** in the locked channel to open a private `#ticket-<username>` channel under the configured category.",
                    },
                ],
            },
            # Page 2
            {
                "title": "[TOOL] Kaizo - Ticket Management (Page 2/2)",
                "description": "Manage access, export, or close the active ticket.",
                "fields": [
                    {
                        "name": "• ticket add <member>",
                        "value": "Add a user to the current ticket channel overrides.\n*Permissions Required:* `Manage Channels`\n*Usage:* `.ticket add @Member`",
                    },
                    {
                        "name": "• ticket remove <member>",
                        "value": "Remove a user from the ticket overrides.\n*Permissions Required:* `Manage Channels`\n*Usage:* `.ticket remove @Member`",
                    },
                    {
                        "name": "• ticket transcript",
                        "value": "Generate a text file transcript of the last 500 ticket chat logs.\n*Permissions Required:* `Manage Messages`\n*Usage:* `.ticket transcript`",
                    },
                    {
                        "name": "• ticket close",
                        "value": "Permanently close and delete the ticket channel.\n*Usage:* `.ticket close` or click the red **Close Ticket** button.",
                    },
                ],
            },
        ]

    def make_embed(self) -> discord.Embed:
        page_data = self.pages[self.current_page]
        embed = discord.Embed(
            title=page_data["title"],
            description=page_data["description"],
            color=0x3498DB,
        )
        for f in page_data["fields"]:
            embed.add_field(name=f["name"], value=f["value"], inline=False)
        embed.set_footer(text="Kaizo • Use the buttons below to navigate pages")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the person who ran the command can use these buttons.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        try:
            if hasattr(self, "message") and self.message:
                await self.message.edit(view=self)
        except Exception:
            pass

    @discord.ui.button(label="[<] Previous", style=discord.ButtonStyle.primary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.current_page > 0:
            self.current_page -= 1
        else:
            self.current_page = len(self.pages) - 1
        await interaction.response.edit_message(embed=self.make_embed(), view=self)

    @discord.ui.button(label="Next [>]", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.current_page < len(self.pages) - 1:
            self.current_page += 1
        else:
            self.current_page = 0
        await interaction.response.edit_message(embed=self.make_embed(), view=self)


class TicketsCog(commands.Cog, name="Tickets"):
    """Ticket system commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(TicketPanel())
        self.bot.add_view(TicketView())

    @commands.hybrid_group(name="ticket", description="Ticket system commands.", fallback="help")
    async def ticket_group(self, ctx: commands.Context):
        if ctx.invoked_subcommand is None:
            view = TicketHelpView(ctx.author.id)
            msg = await ctx.send(embed=view.make_embed(), view=view)
            view.message = msg

    @commands.hybrid_command(name="tickets", description="Show ticket help paginated list.")
    async def tickets_command(self, ctx: commands.Context):
        view = TicketHelpView(ctx.author.id)
        msg = await ctx.send(embed=view.make_embed(), view=view)
        view.message = msg

    @ticket_group.command(name="setup", description="Lock a channel and post the Open Ticket panel button.")
    @app_commands.describe(channel="Text channel to lock and host the Open Ticket button (defaults to current channel)")
    @commands.has_permissions(manage_channels=True)
    async def ticket_setup(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None):
        target_channel = channel or ctx.channel
        if not isinstance(target_channel, discord.TextChannel):
            return await ctx.send("❌ Please pick a valid text channel.")

        settings = await asyncio.to_thread(db_client.get_guild_settings, str(ctx.guild.id))
        merged = dict(settings)
        merged["ticket_enabled"] = True
        merged["ticket_panel_channel"] = str(target_channel.id)

        try:
            warn_th = merged.get("warn_thresholds") or {}
            if not isinstance(warn_th, dict):
                warn_th = {}
            tickets_sub = warn_th.get("tickets") if isinstance(warn_th.get("tickets"), dict) else {}
            tickets_sub["ticket_panel_channel"] = str(target_channel.id)
            warn_th["tickets"] = tickets_sub
            await asyncio.to_thread(
                db_client.update_guild_settings,
                str(ctx.guild.id),
                {"ticket_enabled": True, "warn_thresholds": warn_th},
            )
        except Exception as exc:
            logger.debug(f"Could not persist ticket panel channel during /ticket setup: {exc}")

        bot_id = getattr(getattr(self.bot, "user", None), "id", None)
        res = await deploy_ticket_panel(ctx.guild, merged, bot_user_id=bot_id)
        if not res.get("success"):
            return await ctx.send(f"❌ {res.get('error', 'Failed to deploy ticket panel.')}")

        notice = f"✅ Locked {target_channel.mention} and posted the **Open Ticket** button!"
        if getattr(ctx, "interaction", None):
            await ctx.send(notice, ephemeral=True)
        elif target_channel.id != ctx.channel.id:
            await ctx.send(notice)

    @ticket_group.command(name="add", description="Add a user to the current ticket.")
    @commands.has_permissions(manage_channels=True)
    async def ticket_add(self, ctx: commands.Context, member: discord.Member):
        if not _is_ticket_channel(ctx.channel):
            return await ctx.send("This command can only be used in a ticket channel.")
        await ctx.channel.set_permissions(member, read_messages=True, send_messages=True, read_message_history=True)
        await ctx.send(embed=discord.Embed(description=f"[OK] Added {member.mention} to the ticket.", color=discord.Color.green()))

    @ticket_group.command(name="remove", description="Remove a user from the current ticket.")
    @commands.has_permissions(manage_channels=True)
    async def ticket_remove(self, ctx: commands.Context, member: discord.Member):
        if not _is_ticket_channel(ctx.channel):
            return await ctx.send("This command can only be used in a ticket channel.")
        await ctx.channel.set_permissions(member, overwrite=None)
        await ctx.send(embed=discord.Embed(description=f"[OK] Removed {member.mention} from the ticket.", color=discord.Color.green()))

    @ticket_group.command(name="close", description="Close the current ticket.")
    async def ticket_close(self, ctx: commands.Context):
        if not _is_ticket_channel(ctx.channel):
            return await ctx.send("This command can only be used in a ticket channel.")
        settings = await asyncio.to_thread(db_client.get_guild_settings, str(ctx.guild.id))
        if not _is_ticket_authorized(ctx.author, ctx.channel, settings):
            return await ctx.send("❌ Only the ticket creator, Support Staff, or moderators can close this ticket.")
        await _close_and_delete_ticket(
            channel=ctx.channel,
            guild=ctx.guild,
            actor=ctx.author,
            settings=settings,
            send_notice=lambda msg: ctx.send(msg),
        )

    @ticket_group.command(name="transcript", description="Generate a transcript for the current ticket.")
    @commands.has_permissions(manage_messages=True)
    async def ticket_transcript(self, ctx: commands.Context):
        if not _is_ticket_channel(ctx.channel):
            return await ctx.send("This command can only be used in a ticket channel.")

        file = await _build_ticket_transcript(ctx.channel, limit=500)
        if file is None:
            return await ctx.send("No messages found to include in transcript.")
        await ctx.send(file=file)


async def setup(bot: commands.Bot):
    await bot.add_cog(TicketsCog(bot))

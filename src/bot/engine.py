import asyncio
import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from src import config
from src.bot.interactions import defer_if_needed
from src.bot.voice_dave_fix import apply_dave_voice_patch
from src.db import client as db_client

apply_dave_voice_patch()

# Configure Logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("kaizo_bot.engine")
logging.getLogger("httpx").setLevel(logging.WARNING)

_EPHEMERAL_HYBRID_COMMANDS = frozenset({
    "giveaway start",
    "vc lock",
    "vc unlock",
    "vc name",
    "vc limit",
    "vc kick",
    "vc hide",
    "vc unhide",
    "vc ban",
    "vc unban",
    "vc invite",
    "vc claim",
})


def _resolve_guild_prefixes(prefix_val, raw_content: str = "") -> list[str]:
    if isinstance(prefix_val, list):
        prefixes = [str(p).strip() for p in prefix_val if str(p).strip()]
    elif isinstance(prefix_val, str):
        prefixes = [p.strip() for p in prefix_val.split(",") if p.strip()]
    else:
        prefixes = ["k!", "!", "."]
    if prefix_val == "k!, !":
        for default_prefix in (".", "kai "):
            if default_prefix not in prefixes:
                prefixes.append(default_prefix)
    if raw_content:
        lowered = raw_content.lower()
        for candidate in list(prefixes):
            if lowered.startswith(candidate.lower()):
                matched_case = raw_content[: len(candidate)]
                if matched_case not in prefixes:
                    prefixes.append(matched_case)
    return prefixes or ["k!", "!", ".", "kai "]


async def get_dynamic_prefix(bot, message):
    raw_content = getattr(message, "content", "") or ""
    if not message.guild:
        prefixes = _resolve_guild_prefixes("k!, !", raw_content=raw_content)
        if "/" not in prefixes:
            prefixes.append("/")
    else:
        settings = await asyncio.to_thread(db_client.get_guild_settings, message.guild.id)
        prefixes = _resolve_guild_prefixes(settings.get("prefix", "k!, !"), raw_content=raw_content)
    return commands.when_mentioned_or(*prefixes)(bot, message)


async def _send_interaction_reply(interaction: discord.Interaction, content: str, *, ephemeral: bool = True) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(content, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(content, ephemeral=ephemeral)
    except (discord.HTTPException, discord.NotFound):
        pass


class KaizoCommandTree(app_commands.CommandTree):
    """Custom CommandTree that properly enforces global checks and reports slash errors."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not interaction.command:
            return True

        kaizo_bot = self.client
        if getattr(kaizo_bot, "maintenance_mode", False) and not await kaizo_bot.is_owner(interaction.user):
            await _send_interaction_reply(interaction, "Bot is currently in maintenance mode.", ephemeral=True)
            return False

        if interaction.user.id in getattr(kaizo_bot, "global_blacklist", ()):
            await _send_interaction_reply(interaction, "You have been globally blacklisted from using this bot.", ephemeral=True)
            return False

        try:
            has_access = await asyncio.wait_for(
                check_command_access(interaction.guild.id, interaction.command.qualified_name, interaction.user),
                timeout=1.0,
            )
        except asyncio.TimeoutError:
            logger.warning("Timed out checking command access for %s; failing open to avoid 3s timeout.", interaction.command.qualified_name)
            return True

        if not has_access:
            await _send_interaction_reply(
                interaction,
                f"The command `{interaction.command.qualified_name}` is disabled or you lack permission.",
                ephemeral=True,
            )
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        if isinstance(error, (app_commands.MissingPermissions, commands.MissingPermissions)) or isinstance(
            original, commands.MissingPermissions
        ):
            msg = "You do not have permission to use this command."
        elif isinstance(error, (app_commands.BotMissingPermissions, commands.BotMissingPermissions)) or isinstance(
            original, (commands.BotMissingPermissions, discord.Forbidden)
        ):
            msg = "I do not have the required permissions to run that command."
        elif isinstance(error, (app_commands.CommandOnCooldown, commands.CommandOnCooldown)) or isinstance(
            original, commands.CommandOnCooldown
        ):
            retry = getattr(original, "retry_after", getattr(error, "retry_after", 0))
            msg = f"This command is on cooldown. Try again in {max(1, int(retry))}s."
        elif isinstance(error, (app_commands.CheckFailure, commands.CheckFailure)) or isinstance(
            original, commands.CheckFailure
        ):
            msg = str(original) or "You cannot use this command here."
        else:
            logger.exception("Slash command error in %s", getattr(interaction.command, "qualified_name", "unknown"), exc_info=original)
            msg = f"Command failed: {original}"

        await _send_interaction_reply(interaction, msg, ephemeral=True)


class KaizoBot(commands.Bot):
    def __init__(self):
        # All intents are required for anti-nuke audit log and event checks
        intents = discord.Intents.all()
        super().__init__(
            command_prefix=get_dynamic_prefix,
            intents=intents,
            application_id=int_or_none(config.DISCORD_APP_ID),
            tree_cls=KaizoCommandTree,
            strip_after_prefix=True,
            case_insensitive=True,
        )
        self.help_command = None
        self.maintenance_mode = False
        self.global_blacklist = []

    async def set_activity_status(
        self,
        text: str,
        activity_type: discord.ActivityType = discord.ActivityType.playing,
    ) -> None:
        if not text:
            return
        try:
            await self.change_presence(
                status=discord.Status.online,
                activity=discord.Activity(type=activity_type, name=str(text)[:128]),
            )
        except Exception as exc:
            logger.debug("Could not update presence: %s", exc)

    async def refresh_status(self) -> None:
        music_cog = self.get_cog("Music")
        for vc in getattr(self, "voice_clients", ()) or ():
            if not getattr(vc, "is_connected", lambda: False)():
                continue
            playing = getattr(vc, "is_playing", lambda: False)()
            paused = getattr(vc, "is_paused", lambda: False)()
            if (playing or paused) and music_cog and getattr(vc, "guild", None):
                player = music_cog.get_player(vc.guild.id)
                current = getattr(player, "current", None) or {}
                title = current.get("title")
                if title:
                    label = f"Paused: {title}" if paused and not playing else title
                    await self.set_activity_status(label, discord.ActivityType.listening)
                    return

        guild_count = len(getattr(self, "guilds", ()) or ())
        noun = "server" if guild_count == 1 else "servers"
        await self.set_activity_status(f"{guild_count} {noun} | /help", discord.ActivityType.watching)

    async def setup_hook(self):
        cookies_file = os.getenv("YOUTUBE_COOKIES_FILE")
        if cookies_file:
            if Path(cookies_file).expanduser().is_file():
                logger.info("YouTube cookies file configured; anonymous download will also be attempted.")
            else:
                logger.warning("YOUTUBE_COOKIES_FILE points to a missing file; continuing with anonymous download.")

        cogs_dir = os.path.join(os.path.dirname(__file__), "cogs")
        if not os.path.exists(cogs_dir):
            os.makedirs(cogs_dir)

        for filename in sorted(os.listdir(cogs_dir)):
            if filename.endswith(".py") and filename != "__init__.py":
                cog_path = f"src.bot.cogs.{filename[:-3]}"
                try:
                    await self.load_extension(cog_path)
                    logger.info(f"Loaded cog: {cog_path}")
                except Exception as e:
                    logger.error(f"Failed to load cog {cog_path}: {e}")

        existing_names = {c.name for c in self.tree.get_commands()}
        registered_hybrid = 0
        for cog in list(self.cogs.values()):
            for command in getattr(cog, "__cog_commands__", ()):
                if command.parent is not None or command.name in existing_names:
                    continue
                if isinstance(command, (commands.HybridCommand, commands.HybridGroup)):
                    app_command = getattr(command, "__discord_app_commands_unwrap__", None)
                    if app_command is not None:
                        try:
                            self.tree.add_command(app_command)
                            existing_names.add(command.name)
                            registered_hybrid += 1
                        except Exception as exc:
                            logger.debug(f"Could not register hybrid app command {command.name}: {exc}")
        if registered_hybrid:
            logger.info(f"Registered {registered_hybrid} hybrid application command groups/commands.")

        try:
            logger.info(f"Application command tree contains {len(self.tree.get_commands())} root commands before sync.")
            synced = await self.tree.sync()
            logger.info(f"Synced {len(synced)} application commands globally in setup_hook.")
        except Exception as e:
            logger.error(f"Failed to sync command tree in setup_hook: {e}")

    async def on_ready(self):
        logger.info(f"Kaizo Engine connected to Discord as: {self.user} (ID: {self.user.id})")
        await self.refresh_status()

        for guild in self.guilds:
            try:
                await asyncio.to_thread(db_client.get_guild_settings, guild.id, guild.name)
                await asyncio.to_thread(db_client.get_guild_command_configs, str(guild.id))
                logger.info(f"Synced guild settings for {guild.name} (ID: {guild.id})")
            except Exception as e:
                logger.error(f"Failed to sync guild {guild.name}: {e}")


def int_or_none(val):
    try:
        return int(val) if val else None
    except ValueError:
        return None


# Create the bot instance
bot = KaizoBot()


# --- Global Command Checks (Supabase Sync) ---
async def check_command_access(guild_id: int, command_name: str, author: discord.Member) -> bool:
    """Checks if a command is enabled and if the user has permission to use it."""
    cmd_cfg = await asyncio.to_thread(db_client.get_command_config, str(guild_id), command_name)
    if not cmd_cfg:
        return True  # Default to enabled if not found

    if not cmd_cfg.get("enabled", True):
        return False

    perm_level = cmd_cfg.get("permission_level", "Everyone")
    if perm_level == "Owner" and author.id != author.guild.owner_id:
        return False
    if perm_level == "Admin" and not author.guild_permissions.administrator:
        return False
    if perm_level == "Mod" and not (author.guild_permissions.manage_messages or author.guild_permissions.manage_guild):
        return False

    allowed_roles = cmd_cfg.get("allowed_roles", [])
    if allowed_roles and not author.guild_permissions.administrator:
        has_role = any(str(role.id) in allowed_roles for role in author.roles)
        if not has_role:
            return False

    return True


@bot.before_invoke
async def auto_defer_hybrid(ctx: commands.Context):
    qname = ctx.command.qualified_name if getattr(ctx, "command", None) else ""
    await defer_if_needed(ctx, ephemeral=qname in _EPHEMERAL_HYBRID_COMMANDS)


@bot.listen("on_message")
async def handle_bare_mention(message: discord.Message) -> None:
    if getattr(message.author, "bot", False) or not bot.user:
        return
    cleaned = (getattr(message, "content", "") or "").strip()
    if cleaned not in (f"<@{bot.user.id}>", f"<@!{bot.user.id}>"):
        return

    if message.guild:
        settings = await asyncio.to_thread(db_client.get_guild_settings, message.guild.id)
        prefixes = _resolve_guild_prefixes(settings.get("prefix", "k!, !"))
    else:
        prefixes = ["k!", "!", ".", "kai "]

    prefix_hint = ", ".join(f"`{p.strip()}`" for p in prefixes if p.strip())
    try:
        await message.channel.send(
            f"Hi! My prefixes here are {prefix_hint} or {bot.user.mention}. Try `/help` or `/play <song>`!"
        )
    except discord.HTTPException:
        pass


@bot.check
async def global_prefix_check(ctx: commands.Context):
    if not ctx.guild or not ctx.command:
        return True

    if bot.maintenance_mode and not await bot.is_owner(ctx.author):
        raise commands.CheckFailure("Bot is currently in maintenance mode.")

    if ctx.author.id in bot.global_blacklist:
        raise commands.CheckFailure("You have been globally blacklisted from using this bot.")

    has_access = await check_command_access(ctx.guild.id, ctx.command.qualified_name, ctx.author)
    if not has_access:
        raise commands.CheckFailure(f"The command `{ctx.command.qualified_name}` is disabled or you lack permission.")
    return True


@bot.event
async def on_command_error(ctx: commands.Context, error: Exception):
    original = getattr(error, "original", error)
    if isinstance(error, commands.CheckFailure):
        await ctx.send(str(error))
    elif isinstance(error, commands.MissingPermissions) or isinstance(original, commands.MissingPermissions):
        await ctx.send("You do not have permission to use this command.")
    elif isinstance(error, commands.BotMissingPermissions) or isinstance(
        original, (commands.BotMissingPermissions, discord.Forbidden)
    ):
        await ctx.send("I do not have the required permissions to run that command.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Missing argument. Usage: `{ctx.prefix}{ctx.command.qualified_name} {ctx.command.signature}`")
    elif isinstance(error, commands.CommandNotFound):
        me = getattr(ctx, "me", None)
        msg = getattr(ctx, "message", None)
        if me and msg and me in getattr(msg, "mentions", ()):
            content = (getattr(msg, "content", "") or "").lstrip()
            if content.startswith((f"<@{me.id}>", f"<@!{me.id}>")):
                await ctx.send("Unknown command. Try `/help`, `/play <song>`, or `k!help`.")
    else:
        logger.error("Command Error: %s", original, exc_info=original)
        await ctx.send("An error occurred while executing that command.")

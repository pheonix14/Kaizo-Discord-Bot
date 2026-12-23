import asyncio
import discord
from discord import app_commands
from discord.ext import commands

from src.bot.presence import refresh_bot_status, set_bot_activity
from src.web.fonts import apply_font_to_string, clean_styled_string

THEME_STYLES = {
    "cyberpunk": {"category": "FN-25", "channel": "FN-81", "samples": ("terminal", "settings", "bot-commands")},
    "minimalist": {"category": "FN-46", "channel": "FN-34", "samples": ("chat", "commands", "voice")},
    "anime": {"category": "FN-35", "channel": "FN-94", "samples": ("general", "media", "voice")},
    "gaming": {"category": "FN-27", "channel": "FN-39", "samples": ("rules", "general-chat", "squad-vc")},
    "chill": {"category": "FN-26", "channel": "FN-36", "samples": ("lounge", "music", "fireplace")},
    "cafe": {"category": "FN-37", "channel": "FN-36", "samples": ("cafe-menu", "fireside-chat", "lofi-bar")},
}

VALID_THEMES = tuple(THEME_STYLES.keys())


def _format_channel_name(raw_name: str, style_id: str, *, is_text: bool) -> str:
    base = clean_styled_string(raw_name) or raw_name
    styled = apply_font_to_string(base, style_id)
    if is_text:
        styled = styled.replace(" ", "-")
    return styled[:100] or raw_name[:100]


class DecorationCog(commands.Cog, name="Decoration"):
    """Server decoration and design theme commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _build_help_embed(self, prefix: str) -> discord.Embed:
        themes_list = ", ".join(f"`{t}`" for t in VALID_THEMES)
        embed = discord.Embed(
            title="Server Design & Decoration",
            description=(
                f"Stylize your server channels and categories with aesthetic Unicode themes.\n\n"
                f"**Available Themes:** {themes_list}"
            ),
            color=0x3498DB,
        )
        embed.add_field(
            name="Apply Theme",
            value=f"`{prefix}design apply <theme>` or `/design apply theme:<theme>`\n*(Shortcut: `{prefix}design gaming`)*",
            inline=False,
        )
        embed.add_field(
            name="Preview Theme",
            value=f"`{prefix}design preview <theme>` or `/design preview theme:<theme>`",
            inline=False,
        )
        return embed

    async def _preview_theme(self, ctx: commands.Context, theme: str) -> None:
        key = theme.lower().strip()
        cfg = THEME_STYLES.get(key)
        if not cfg:
            return await ctx.send(f"Invalid theme `{theme}`. Available themes: {', '.join(VALID_THEMES)}")

        lines = [
            f"Category: {_format_channel_name('community hub', cfg['category'], is_text=False)}",
            *(
                f"#{_format_channel_name(sample, cfg['channel'], is_text=True)}"
                for sample in cfg["samples"]
            ),
        ]
        embed = discord.Embed(
            title=f"Theme Preview: {key.title()}",
            description="```\n" + "\n".join(lines) + "\n```",
            color=0x3498DB,
        )
        await ctx.send(embed=embed)

    async def _apply_theme(self, ctx: commands.Context, theme: str) -> None:
        key = theme.lower().strip()
        cfg = THEME_STYLES.get(key)
        if not cfg:
            return await ctx.send(f"Invalid theme `{theme}`. Available themes: {', '.join(VALID_THEMES)}")
        if not ctx.guild:
            return await ctx.send("This command can only be used inside a server.")

        await ctx.send(f"[ART] Applying the **{key.title()}** theme to categories and channels...")
        await set_bot_activity(self.bot, f"Designing server ({key})...", discord.ActivityType.playing)

        updated = 0
        skipped = 0
        try:
            for channel in list(ctx.guild.channels):
                is_category = isinstance(channel, discord.CategoryChannel)
                is_text = isinstance(channel, discord.TextChannel)
                style_id = cfg["category"] if is_category else cfg["channel"]
                new_name = _format_channel_name(channel.name, style_id, is_text=is_text)
                if new_name == channel.name:
                    continue
                try:
                    await channel.edit(name=new_name, reason=f"Applied {key} server design theme")
                    updated += 1
                    await asyncio.sleep(0.25)
                except (discord.Forbidden, discord.HTTPException):
                    skipped += 1
        finally:
            await refresh_bot_status(self.bot)

        embed = discord.Embed(
            description=(
                f"[OK] Applied **{key.title()}** theme to **{updated}** channels"
                + (f" ({skipped} skipped due to permissions/rate limits)." if skipped else ".")
            ),
            color=discord.Color.green(),
        )
        await ctx.send(embed=embed)

    async def _handle_group_root(self, ctx: commands.Context) -> None:
        if ctx.invoked_subcommand is not None:
            return
        passed = (getattr(ctx, "subcommand_passed", None) or "").strip().lower()
        if passed in THEME_STYLES:
            await self._apply_theme(ctx, passed)
            return
        await ctx.send(embed=self._build_help_embed(ctx.prefix or "."))

    # ── Primary /design commands ──────────────────────────────────────────────

    @commands.hybrid_group(name="design", description="Design server channels with aesthetic themes.", fallback="help")
    @commands.has_permissions(administrator=True)
    async def design_group(self, ctx: commands.Context):
        await self._handle_group_root(ctx)

    @design_group.command(name="apply", description="Apply an aesthetic theme to server channels.")
    @app_commands.describe(theme="Theme: cyberpunk, minimalist, anime, gaming, chill, cafe")
    @commands.has_permissions(administrator=True)
    async def design_apply(self, ctx: commands.Context, theme: str):
        await self._apply_theme(ctx, theme)

    @design_group.command(name="preview", description="Preview an aesthetic theme.")
    @app_commands.describe(theme="Theme: cyberpunk, minimalist, anime, gaming, chill, cafe")
    async def design_preview(self, ctx: commands.Context, theme: str):
        await self._preview_theme(ctx, theme)

    # ── Existing /decorate alias commands ─────────────────────────────────────

    @commands.hybrid_group(name="decorate", description="Server decoration management.", fallback="help")
    @commands.has_permissions(administrator=True)
    async def decorate_group(self, ctx: commands.Context):
        await self._handle_group_root(ctx)

    @decorate_group.command(name="apply", description="Apply an aesthetic theme to server channels.")
    @app_commands.describe(theme="Theme: cyberpunk, minimalist, anime, gaming, chill, cafe")
    @commands.has_permissions(administrator=True)
    async def decorate_apply(self, ctx: commands.Context, theme: str):
        await self._apply_theme(ctx, theme)

    @decorate_group.command(name="preview", description="Preview an aesthetic theme.")
    @app_commands.describe(theme="Theme: cyberpunk, minimalist, anime, gaming, chill, cafe")
    async def decorate_preview(self, ctx: commands.Context, theme: str):
        await self._preview_theme(ctx, theme)


async def setup(bot: commands.Bot):
    await bot.add_cog(DecorationCog(bot))

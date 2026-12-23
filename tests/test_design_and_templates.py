import pathlib
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class TestDesignCommandAndTemplatesUI(unittest.IsolatedAsyncioTestCase):
    async def test_design_and_decorate_commands_exist_and_help_replies(self):
        from src.bot.engine import KaizoBot
        from src.bot.cogs.decoration import DecorationCog

        b = KaizoBot()
        await b.add_cog(DecorationCog(b))

        self.assertIsNotNone(b.get_command("design"))
        self.assertIsNotNone(b.get_command("decorate"))
        for root in ("design", "decorate"):
            grp = b.get_command(root)
            sub_names = {c.name for c in grp.commands}
            self.assertTrue({"preview", "apply"}.issubset(sub_names))
            self.assertEqual(grp.fallback, "help")
            self.assertTrue({"help", "preview", "apply"}.issubset({c.name for c in grp.app_command.commands}))

        ctx = MagicMock()
        ctx.prefix = "."
        ctx.invoked_subcommand = None
        ctx.subcommand_passed = None
        ctx.send = AsyncMock()
        cog = b.get_cog("Decoration")
        await cog.design_group.callback(cog, ctx)
        ctx.send.assert_awaited_once()
        embed = ctx.send.call_args.kwargs.get("embed")
        self.assertIsNotNone(embed)
        self.assertIn("cyberpunk", (embed.description or "").lower())

    async def test_design_apply_and_shortcut_rename_channels_safely(self):
        from src.bot.cogs.decoration import DecorationCog

        bot = MagicMock()
        bot.change_presence = AsyncMock()
        cog = DecorationCog(bot)

        cat = MagicMock(spec=discord.CategoryChannel)
        cat.name = "◈ Rules ◈"
        cat.edit = AsyncMock()

        text_ch = MagicMock(spec=discord.TextChannel)
        text_ch.name = "general-chat"
        text_ch.edit = AsyncMock()

        locked_ch = MagicMock(spec=discord.TextChannel)
        locked_ch.name = "mod-logs"
        locked_ch.edit = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "Missing Permissions"))

        guild = MagicMock(spec=discord.Guild)
        guild.channels = [cat, text_ch, locked_ch]

        ctx = MagicMock()
        ctx.guild = guild
        ctx.prefix = "."
        ctx.invoked_subcommand = None
        ctx.subcommand_passed = "gaming"
        ctx.send = AsyncMock()

        with patch("src.bot.cogs.decoration.asyncio.sleep", new=AsyncMock()):
            await cog.design_group.callback(cog, ctx)

        cat.edit.assert_awaited_once()
        text_ch.edit.assert_awaited_once()
        self.assertEqual(cat.edit.call_args.kwargs["name"].count("◈"), 0)
        self.assertTrue(ctx.send.await_count >= 2)

    def test_server_html_has_top_and_bottom_apply_buttons_and_matches_kserver(self):
        main_tpl = (REPO_ROOT / "templates" / "server.html").read_text(encoding="utf-8")
        kserver_tpl = (REPO_ROOT / "kserver" / "templates" / "server.html").read_text(encoding="utf-8")
        self.assertEqual(main_tpl, kserver_tpl)
        self.assertIn('id="apply-template-btn"', main_tpl)
        self.assertIn('id="apply-template-top-btn"', main_tpl)
        self.assertIn("chill_cafe", main_tpl)
        self.assertIn("gaming", main_tpl)


if __name__ == "__main__":
    unittest.main()

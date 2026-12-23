import pathlib
import unittest
from unittest.mock import AsyncMock, MagicMock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _make_text_channel(ch_id: int, name: str):
    import discord

    ch = MagicMock(spec=discord.TextChannel)
    ch.id = ch_id
    ch.name = name
    ch.mention = f"<#{ch_id}>"
    ch.overwrites_for.side_effect = lambda _t: discord.PermissionOverwrite()
    ch.set_permissions = AsyncMock()
    return ch


def _make_forum_channel(ch_id: int, name: str):
    import discord

    ch = MagicMock(spec=discord.ForumChannel)
    ch.id = ch_id
    ch.name = name
    ch.mention = f"<#{ch_id}>"
    ch.overwrites_for.side_effect = lambda _t: discord.PermissionOverwrite()
    ch.set_permissions = AsyncMock()
    return ch


class TestThreadsCommand(unittest.IsolatedAsyncioTestCase):
    async def test_threads_off_all_updates_all_text_and_forum_channels(self):
        import discord
        from src.bot.cogs.moderation import ModerationCog

        bot = MagicMock()
        cog = ModerationCog(bot)

        ch1 = _make_text_channel(101, "general")
        ch2 = _make_text_channel(102, "memes")
        forum = _make_forum_channel(103, "help-forum")

        guild = MagicMock(spec=discord.Guild)
        guild.default_role = MagicMock(spec=discord.Role)
        guild.me = MagicMock(spec=discord.Member)
        guild.me.guild_permissions = discord.Permissions(manage_channels=True)
        guild.text_channels = [ch1, ch2]
        guild.forums = [forum]
        guild.channels = [ch1, ch2, forum]

        ctx = MagicMock()
        ctx.guild = guild
        ctx.channel = ch1
        ctx.interaction = None
        ctx.send = AsyncMock()

        await cog.threads_cmd.callback(cog, ctx, "off", target="all")

        for ch in (ch1, ch2, forum):
            ch.set_permissions.assert_awaited_once()
            ow = ch.set_permissions.await_args.kwargs["overwrite"]
            self.assertFalse(ow.create_public_threads)
            self.assertFalse(ow.create_private_threads)
            self.assertFalse(ow.send_messages_in_threads)
        ctx.send.assert_awaited_once()
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertIn("3", embed.description)

    async def test_threads_resolves_channel_by_id_name_or_mention_and_handles_on_reset(self):
        import discord
        from src.bot.cogs.moderation import ModerationCog

        cog = ModerationCog(MagicMock())
        ch1 = _make_text_channel(101, "general-chat")
        ch2 = _make_text_channel(202, "◈-rules-and-menu")

        guild = MagicMock(spec=discord.Guild)
        guild.default_role = MagicMock(spec=discord.Role)
        guild.me = MagicMock(spec=discord.Member)
        guild.me.guild_permissions = discord.Permissions(manage_channels=True)
        guild.text_channels = [ch1, ch2]
        guild.forums = []
        guild.channels = [ch1, ch2]
        guild.get_channel.side_effect = lambda cid: {101: ch1, 202: ch2}.get(cid)

        ctx = MagicMock()
        ctx.guild = guild
        ctx.channel = ch1
        ctx.interaction = None
        ctx.send = AsyncMock()

        # By numeric ID -> off
        await cog.threads_cmd.callback(cog, ctx, "off", target="202")
        ow2 = ch2.set_permissions.await_args.kwargs["overwrite"]
        self.assertFalse(ow2.create_public_threads)
        self.assertFalse(ow2.create_private_threads)
        self.assertFalse(ow2.send_messages_in_threads)
        ch1.set_permissions.assert_not_awaited()

        # By channel name (exact or partial case-insensitive) -> on
        ch1.set_permissions.reset_mock()
        await cog.threads_cmd.callback(cog, ctx, "on", target="general-chat")
        ow1 = ch1.set_permissions.await_args.kwargs["overwrite"]
        self.assertTrue(ow1.create_public_threads)
        self.assertTrue(ow1.create_private_threads)
        self.assertTrue(ow1.send_messages_in_threads)

        # By mention -> reset (inherits None)
        ch2.set_permissions.reset_mock()
        await cog.threads_cmd.callback(cog, ctx, "reset", target="<#202>")
        ow2_reset = ch2.set_permissions.await_args.kwargs["overwrite"]
        self.assertIsNone(ow2_reset.create_public_threads)
        self.assertIsNone(ow2_reset.create_private_threads)
        self.assertIsNone(ow2_reset.send_messages_in_threads)

        # Unknown channel -> clean message, no mutation
        ch1.set_permissions.reset_mock()
        ch2.set_permissions.reset_mock()
        await cog.threads_cmd.callback(cog, ctx, "off", target="nonexistent-xyz-999")
        ch1.set_permissions.assert_not_awaited()
        ch2.set_permissions.assert_not_awaited()

    async def test_threads_command_registered_with_alias_and_in_catalog(self):
        from src.bot.cogs.moderation import ModerationCog, ModerationHelpView

        cog = ModerationCog(MagicMock())
        self.assertEqual(cog.threads_cmd.name, "threads")
        self.assertIn("thread", cog.threads_cmd.aliases)
        help_text = " ".join(f["name"] for p in ModerationHelpView(1).pages for f in p["fields"])
        self.assertIn("threads", help_text)

        main_html = (REPO_ROOT / "templates" / "server.html").read_text(encoding="utf-8")
        kserver_html = (REPO_ROOT / "kserver" / "templates" / "server.html").read_text(encoding="utf-8")
        self.assertIn("name:'threads'", main_html)
        self.assertEqual(main_html, kserver_html)


if __name__ == "__main__":
    unittest.main()

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord import app_commands


class TestSlashCommandsAndPresence(unittest.IsolatedAsyncioTestCase):
    def test_bot_tree_has_custom_interaction_check_and_error_handler_without_unawaited_coro(self):
        from src.bot import engine

        self.assertFalse(asyncio.iscoroutine(getattr(engine, "global_slash_check", None)))
        self.assertIsInstance(engine.bot.tree, engine.KaizoCommandTree)
        self.assertNotEqual(type(engine.bot.tree).on_error, app_commands.CommandTree.on_error)
        self.assertNotEqual(type(engine.bot.tree).interaction_check, app_commands.CommandTree.interaction_check)

    async def test_tree_on_error_always_responds_to_interaction(self):
        from src.bot import engine

        tree = engine.bot.tree

        # 1. Initial response not done -> uses interaction.response.send_message(..., ephemeral=True)
        interaction = MagicMock(spec=discord.Interaction)
        interaction.response = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        interaction.followup = MagicMock()
        interaction.followup.send = AsyncMock()

        await tree.on_error(interaction, app_commands.MissingPermissions(["administrator"]))
        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(interaction.response.send_message.call_args.kwargs.get("ephemeral"))

        # 2. Already deferred -> uses interaction.followup.send(..., ephemeral=True)
        interaction2 = MagicMock(spec=discord.Interaction)
        interaction2.response = MagicMock()
        interaction2.response.is_done.return_value = True
        interaction2.followup = MagicMock()
        interaction2.followup.send = AsyncMock()

        err = app_commands.CommandInvokeError(MagicMock(), RuntimeError("boom"))
        await tree.on_error(interaction2, err)
        interaction2.followup.send.assert_awaited_once()
        self.assertTrue(interaction2.followup.send.call_args.kwargs.get("ephemeral"))

    async def test_tree_interaction_check_timeout_does_not_stall(self):
        from src.bot import engine

        interaction = MagicMock(spec=discord.Interaction)
        interaction.guild = MagicMock(id=123)
        interaction.command = MagicMock(qualified_name="help")
        interaction.user = MagicMock(id=456)

        async def slow_check(*_a, **_kw):
            await asyncio.sleep(2.0)
            return True

        with patch("src.bot.engine.check_command_access", side_effect=slow_check):
            ok = await asyncio.wait_for(engine.bot.tree.interaction_check(interaction), timeout=1.8)
        self.assertTrue(ok)

    async def test_before_invoke_auto_defers_hybrid_interaction(self):
        from src.bot import engine

        interaction = MagicMock(spec=discord.Interaction)
        interaction.response = MagicMock()
        interaction.response.is_done.return_value = False

        ctx = MagicMock()
        ctx.interaction = interaction
        ctx.command = MagicMock(qualified_name="vc setup")
        ctx.defer = AsyncMock()

        await engine.auto_defer_hybrid(ctx)
        ctx.defer.assert_awaited_once_with(ephemeral=False)

        ctx2 = MagicMock()
        ctx2.interaction = interaction
        ctx2.command = MagicMock(qualified_name="vc lock")
        ctx2.defer = AsyncMock()
        await engine.auto_defer_hybrid(ctx2)
        ctx2.defer.assert_awaited_once_with(ephemeral=True)

    async def test_presence_reflects_music_playback_and_idle(self):
        from src.bot import engine

        fake_vc = MagicMock()
        fake_vc.is_connected.return_value = True
        fake_vc.is_playing.return_value = True
        fake_vc.is_paused.return_value = False

        fake_player = MagicMock()
        fake_player.current = {"title": "Angel of the Morning"}

        music_cog = MagicMock()
        music_cog.get_player.return_value = fake_player

        with patch.object(engine.bot, "change_presence", new=AsyncMock()) as mock_presence, patch.object(
            engine.bot, "get_cog", side_effect=lambda name: music_cog if name == "Music" else None
        ), patch.object(type(engine.bot), "voice_clients", new=[fake_vc]), patch.object(
            type(engine.bot), "guilds", new=[MagicMock()]
        ):
            fake_vc.guild = MagicMock(id=1)
            await engine.bot.refresh_status()
            act = mock_presence.call_args.kwargs["activity"]
            self.assertEqual(act.type, discord.ActivityType.listening)
            self.assertIn("Angel of the Morning", act.name)

            # When nothing playing, falls back to Watching server count
            fake_vc.is_playing.return_value = False
            await engine.bot.refresh_status()
            act2 = mock_presence.call_args.kwargs["activity"]
            self.assertEqual(act2.type, discord.ActivityType.watching)
            self.assertIn("1 server", act2.name)

    async def test_play_and_tempvc_setup_commands_exist_and_dynamic_prefix_includes_dot(self):
        from src.bot import engine
        from src.bot.cogs.music import MusicCog
        from src.bot.cogs.temp_vc import TempVCCog

        mcog = MusicCog(MagicMock())
        self.assertTrue(any(c.name == "play" for c in mcog.__cog_commands__ if c.parent is None))

        tcog = TempVCCog(MagicMock())
        tempvc_grp = next(c for c in tcog.__cog_commands__ if c.name == "tempvc")
        self.assertIn("setup", [sub.name for sub in tempvc_grp.commands])

        msg = MagicMock()
        msg.guild = MagicMock(id=123)
        with patch.object(type(engine.bot), "user", new=MagicMock(id=999)), patch(
            "src.bot.engine.db_client.get_guild_settings", return_value={"prefix": "k!, !"}
        ):
            prefixes = await engine.get_dynamic_prefix(engine.bot, msg)
        self.assertIn(".", prefixes)
        self.assertIn("k!", prefixes)
        self.assertIn("!", prefixes)

    async def test_mention_unknown_command_replies_helpfully(self):
        from src.bot import engine

        ctx = MagicMock()
        ctx.me = MagicMock(id=999)
        ctx.message = MagicMock()
        ctx.message.mentions = [ctx.me]
        ctx.message.content = "<@999> somethingunknown"
        ctx.send = AsyncMock()

        from discord.ext import commands
        await engine.on_command_error(ctx, commands.CommandNotFound())
        ctx.send.assert_awaited_once()

    async def test_mention_with_extra_spaces_resolves_command(self):
        from src.bot.engine import KaizoBot
        from src.bot.cogs.music import MusicCog

        b = KaizoBot()
        await b.add_cog(MusicCog(b))
        b._connection.user = MagicMock(id=1584901486205206612)

        for text, expected_cmd in [
            ("<@1584901486205206612>  music play angel of th morning", "music"),
            ("<@1584901486205206612>   play angel of th morning", "play"),
            (". vc setup", "vc"),
        ]:
            if expected_cmd == "vc":
                from src.bot.cogs.temp_vc import TempVCCog
                await b.add_cog(TempVCCog(b))
            msg = MagicMock(spec=discord.Message)
            msg.content = text
            msg.guild = MagicMock(id=1580095357411663995)
            msg.author = MagicMock(id=42)
            with patch("src.bot.engine.db_client.get_guild_settings", return_value={"prefix": "k!, !"}):
                ctx = await b.get_context(msg)
            self.assertTrue(ctx.valid, f"Expected valid context for {text!r}, got invoked_with={ctx.invoked_with!r}")
            self.assertEqual(ctx.command.name, expected_cmd)

    async def test_bare_mention_replies_with_help_hint(self):
        from src.bot import engine

        msg = MagicMock(spec=discord.Message)
        msg.author = MagicMock(bot=False)
        msg.content = "<@1584901486205206612>"
        msg.guild = MagicMock(id=123)
        msg.channel = MagicMock()
        msg.channel.send = AsyncMock()

        with patch.object(type(engine.bot), "user", new=MagicMock(id=1584901486205206612)), patch(
            "src.bot.engine.db_client.get_guild_settings", return_value={"prefix": "k!, !"}
        ):
            await engine.handle_bare_mention(msg)

        msg.channel.send.assert_awaited_once()
        reply = msg.channel.send.call_args.args[0]
        self.assertIn("/help", reply)

    async def test_defer_helpers_do_not_double_defer_after_before_invoke(self):
        from src.bot import engine
        from src.bot.cogs import automod, giveaways, k4_defence, music

        interaction = MagicMock(spec=discord.Interaction)
        state = {"done": False}

        async def mock_defer(ephemeral=False):
            if state["done"]:
                raise discord.InteractionResponded(interaction)
            state["done"] = True

        interaction.response = MagicMock()
        interaction.response.is_done = lambda: state["done"]

        ctx = MagicMock()
        ctx.interaction = interaction
        ctx.command = MagicMock(qualified_name="play")
        ctx.defer = AsyncMock(side_effect=mock_defer)

        await engine.auto_defer_hybrid(ctx)
        self.assertTrue(state["done"])
        self.assertEqual(ctx.defer.await_count, 1)

        for mod in (music, automod, k4_defence, giveaways):
            await mod._defer_if_interaction(ctx)
        self.assertEqual(ctx.defer.await_count, 1)

    async def test_kai_and_case_insensitive_text_commands_resolve(self):
        from src.bot.engine import KaizoBot
        from src.bot.cogs.help import HelpCog
        from src.bot.cogs.music import MusicCog

        b = KaizoBot()
        await b.add_cog(HelpCog(b))
        await b.add_cog(MusicCog(b))
        b._connection.user = MagicMock(id=1584901486205206612)

        for text, expected_cmd in [
            ("kai help", "help"),
            ("Kai help", "help"),
            ("K!Help", "help"),
            ("kai play angel of th morning", "play"),
            ("<@1584901486205206612> Music play angel of th morning", "music"),
        ]:
            msg = MagicMock(spec=discord.Message)
            msg.content = text
            msg.guild = MagicMock(id=1580095357411663995)
            msg.author = MagicMock(id=42)
            with patch("src.bot.engine.db_client.get_guild_settings", return_value={"prefix": "k!, !"}):
                ctx = await b.get_context(msg)
            self.assertTrue(ctx.valid, f"Expected valid context for {text!r}, got prefix={ctx.prefix!r} invoked_with={ctx.invoked_with!r}")
            self.assertEqual(ctx.command.name, expected_cmd)

        # Normal English starting with "kai " should not match a command
        chat_msg = MagicMock(spec=discord.Message)
        chat_msg.content = "kai is awesome"
        chat_msg.guild = MagicMock(id=1580095357411663995)
        chat_msg.author = MagicMock(id=42)
        with patch("src.bot.engine.db_client.get_guild_settings", return_value={"prefix": "k!, !"}):
            chat_ctx = await b.get_context(chat_msg)
        self.assertFalse(chat_ctx.valid)

    async def test_botinfo_handles_nan_latency_and_none_member_count(self):
        from src.bot.cogs.help import HelpCog

        fake_bot = MagicMock()
        fake_bot.latency = float("nan")
        fake_bot.guilds = [MagicMock(member_count=None)]
        fake_bot.user = MagicMock(display_avatar=MagicMock(url="https://example.com/a.png"))
        cog = HelpCog(fake_bot)

        ctx = MagicMock()
        ctx.send = AsyncMock()
        await cog.botinfo.callback(cog, ctx)
        ctx.send.assert_awaited_once()
        embed = ctx.send.call_args.kwargs["embed"]
        ping_field = next(f for f in embed.fields if f.name == "Ping")
        self.assertEqual(ping_field.value, "N/A")


if __name__ == "__main__":
    unittest.main()

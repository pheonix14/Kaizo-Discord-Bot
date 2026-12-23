import asyncio
import datetime
import pathlib
import re
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestGiveawayFixes(unittest.IsolatedAsyncioTestCase):
    def test_giveaway_button_has_no_invalid_placeholder_emoji(self):
        from src.bot.cogs.giveaways import GiveawayView

        bot = MagicMock()
        view = GiveawayView("gw-1", bot)
        component = view.enter_button.to_component_dict()
        self.assertNotIn("emoji", component)

    async def test_start_dashboard_giveaway_handles_naive_end_invalid_color_bad_urls_and_fetch_channel(self):
        import discord
        from src.bot.cogs.giveaways import GiveawaysCog

        sent = {}

        async def fake_send(*, embed, view):
            sent["embed"] = embed
            sent["view"] = view
            msg = MagicMock()
            msg.id = 999888777
            return msg

        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock(side_effect=fake_send)

        guild = MagicMock()
        guild.get_channel.return_value = None
        guild.get_channel_or_thread.return_value = None
        guild.fetch_channel = AsyncMock(return_value=channel)

        bot = MagicMock()
        bot.get_guild.return_value = guild
        bot.add_view = MagicMock()

        cog = GiveawaysCog(bot)
        row = {
            "id": "gw-safe",
            "guild_id": "123",
            "channel_id": "456",
            "message_id": "pending",
            "host_id": "789",
            "prize": "Nitro",
            "winners_count": 1,
            "end_time": (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).replace(tzinfo=None).isoformat(),
            "embed_config": {
                "color": "not-a-hex-color",
                "thumbnail": "notaurl",
                "image": "",
                "footer": "Footer",
                "footer_icon": "ftp://invalid",
            },
        }

        with patch("src.bot.cogs.giveaways.db_client") as mock_db, patch.object(
            cog, "_end_giveaway_persistent", new=AsyncMock()
        ):
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[row])
            mock_db.table.return_value.update.return_value.eq.return_value.execute.return_value = MagicMock(data=[row])
            ok = await cog.start_dashboard_giveaway("gw-safe")
            await asyncio.sleep(0)

        self.assertTrue(ok)
        guild.fetch_channel.assert_awaited_once_with(456)
        channel.send.assert_awaited_once()
        embed = sent["embed"]
        self.assertIsInstance(embed.color.value, int)
        self.assertIsNone(embed.thumbnail.url)
        self.assertIsNone(embed.image.url)
        self.assertIsNone(embed.footer.icon_url)
        self.assertNotIn("emoji", sent["view"].enter_button.to_component_dict())

    async def test_start_dashboard_giveaway_skips_ended_and_prevents_duplicate_direct_send(self):
        from src.bot.cogs.giveaways import GiveawaysCog

        bot = MagicMock()
        cog = GiveawaysCog(bot)
        ended_row = {
            "id": "gw-ended",
            "guild_id": "123",
            "channel_id": "456",
            "message_id": "pending",
            "host_id": "789",
            "prize": "Nitro",
            "winners_count": 1,
            "end_time": "2099-01-01T00:00:00Z",
            "embed_config": {"ended": True},
        }

        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[ended_row])
            ok = await cog.start_dashboard_giveaway("gw-ended")

        self.assertFalse(ok)
        self.assertNotIn("gw-ended", cog._starting_pending)

        # Two concurrent direct calls must send only one Discord message
        import discord

        gate = asyncio.Event()

        async def slow_send(*, embed, view):
            await gate.wait()
            msg = MagicMock()
            msg.id = 111222333
            return msg

        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock(side_effect=slow_send)
        guild = MagicMock()
        guild.get_channel.return_value = channel
        bot.get_guild.return_value = guild
        bot.add_view = MagicMock()

        inflight_row = {
            "id": "gw-inflight",
            "guild_id": "123",
            "channel_id": "456",
            "message_id": "pending",
            "host_id": "789",
            "prize": "Nitro",
            "winners_count": 1,
            "end_time": "2099-01-01T00:00:00Z",
            "embed_config": {"participants": []},
        }
        with patch("src.bot.cogs.giveaways.db_client") as mock_db, patch.object(
            cog, "_end_giveaway_persistent", new=AsyncMock()
        ):
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[inflight_row])
            mock_db.table.return_value.update.return_value.eq.return_value.execute.return_value = MagicMock(data=[inflight_row])
            t1 = asyncio.create_task(cog.start_dashboard_giveaway("gw-inflight"))
            await asyncio.sleep(0)
            ok2 = await cog.start_dashboard_giveaway("gw-inflight")
            gate.set()
            ok1 = await t1
            await asyncio.sleep(0)

        self.assertTrue(ok1)
        self.assertFalse(ok2)
        channel.send.assert_awaited_once()

    async def test_enter_giveaway_callback_defers_first_and_uses_followup(self):
        import discord
        from src.bot.cogs.giveaways import GiveawayView

        view = GiveawayView("gw-enter", MagicMock())
        events = []

        interaction = MagicMock()
        interaction.response = MagicMock()
        interaction.response.is_done = MagicMock(return_value=True)
        interaction.response.defer = AsyncMock(side_effect=lambda **kw: events.append(("defer", kw)))
        interaction.followup = MagicMock()
        interaction.followup.send = AsyncMock(side_effect=lambda *a, **kw: events.append(("followup", a, kw)))
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.id = 4242
        interaction.message = MagicMock()
        interaction.message.edit = AsyncMock()

        row = {
            "id": "gw-enter",
            "prize": "Nitro",
            "winners_count": 1,
            "host_id": "111",
            "end_time": "2099-01-01T00:00:00Z",
            "restrict_roles_enabled": False,
            "embed_config": {"participants": []},
        }

        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.eq.return_value.execute.side_effect = (
                lambda: events.append(("db_select",)) or MagicMock(data=[row])
            )
            mock_db.table.return_value.update.return_value.eq.return_value.execute.return_value = MagicMock(data=[row])
            await view.enter_giveaway_callback(interaction)

        self.assertEqual(events[0], ("defer", {"ephemeral": True}))
        self.assertEqual(events[1], ("db_select",))
        self.assertTrue(any(ev[0] == "followup" for ev in events))
        interaction.message.edit.assert_awaited_once()


class TestMusicFixes(unittest.IsolatedAsyncioTestCase):
    def test_clean_error_message_strips_ansi_and_prefixes(self):
        from src.bot.cogs.music import clean_error_message

        raw = "\x1b[0;31mERROR:\x1b[0m [youtube] dQw4w9WgXcQ: Video unavailable"
        cleaned = clean_error_message(raw)
        self.assertNotIn("\x1b", cleaned)
        self.assertFalse(cleaned.lower().startswith("error:"))
        self.assertIn("Video unavailable", cleaned)

    def test_requirements_pin_dave_compatible_discord_py(self):
        reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(reqs, r"(?m)^davey\b")
        match = re.search(r"(?m)^discord\.py>=(\d+)\.(\d+)\.(\d+)", reqs)
        self.assertIsNotNone(match)
        major, minor, _patch = map(int, match.groups())
        self.assertGreaterEqual((major, minor), (2, 7))

    def test_ytdl_options_enables_available_js_runtime(self):
        from src.bot.cogs import music

        with patch("src.bot.cogs.music.shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "node" else None):
            runtimes = music._detect_js_runtimes()
        self.assertIn("node", runtimes)
        self.assertEqual(runtimes["node"]["path"], "/usr/bin/node")
        self.assertNotIn("referer", music.ytdl_format_options)
        if music.js_runtimes:
            self.assertIn("ejs:github", music.ytdl_format_options.get("remote_components") or ())

    def test_build_ffmpeg_options_separates_stream_and_local_files(self):
        from src.bot.cogs import music

        stream_opts = music._build_ffmpeg_options(
            "https://rr1.googlevideo.com/videoplayback?id=1",
            stream=True,
            filters="bass=g=5",
            http_headers={"User-Agent": "TestAgent/1.0", "Referer": "https://www.youtube.com/"},
        )
        self.assertIn("-reconnect 1", stream_opts["before_options"])
        self.assertIn("TestAgent/1.0", stream_opts["before_options"])
        self.assertIn('-af "bass=g=5"', stream_opts["options"])

        local_opts = music._build_ffmpeg_options("/tmp/song.webm", stream=False, filters=None, http_headers={"User-Agent": "X"})
        self.assertNotIn("-reconnect", local_opts.get("before_options", ""))
        self.assertNotIn("headers", local_opts.get("before_options", ""))

    async def test_play_next_uses_threadsafe_after_and_breaks_song_loop_on_error(self):
        from src.bot.cogs.music import MusicCog

        bot = MagicMock()
        bot.loop = asyncio.get_running_loop()
        cog = MusicCog(bot)

        vc = MagicMock()
        vc.is_connected.return_value = True
        captured = {}

        def fake_play(source, after=None):
            captured["after"] = after

        vc.play = MagicMock(side_effect=fake_play)

        ctx = MagicMock()
        ctx.guild.id = 1
        ctx.voice_client = vc
        ctx.send = AsyncMock()

        fake_source = MagicMock()
        fake_source.title = "Song A"
        fake_source.requester = "Tester"
        fake_source.data = {"_kaizo_filename": None}

        player = cog.get_player(1)
        player.queue.append({"url": "https://youtube.com/watch?v=1", "title": "Song A", "requester": "Tester"})

        with patch("src.bot.cogs.music.YTDLSource.from_url", new=AsyncMock(return_value=fake_source)):
            await cog.play_next(ctx)

        self.assertIn("after", captured)
        with patch("src.bot.cogs.music.asyncio.run_coroutine_threadsafe") as mock_rcts:
            captured["after"](RuntimeError("boom"))
            # Should schedule error notification and play_next without calling loop.create_task
            self.assertEqual(mock_rcts.call_count, 2)
            for call in mock_rcts.call_args_list:
                call.args[0].close()

        # Song loop failure must not recurse infinitely
        player.loop_mode = "song"
        player.current = {"url": "https://youtube.com/watch?v=bad", "title": "Bad", "requester": "Tester"}
        calls = 0

        async def always_fail(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 3:
                raise AssertionError("Infinite retry loop detected")
            raise RuntimeError("ERROR: [youtube] unavailable")

        with patch("src.bot.cogs.music.YTDLSource.from_url", new=AsyncMock(side_effect=always_fail)):
            await cog.play_next(ctx)

        self.assertEqual(calls, 1)
        self.assertIsNone(player.current)

    async def test_play_next_skips_when_voice_client_disconnected(self):
        from src.bot.cogs.music import MusicCog

        bot = MagicMock()
        bot.loop = asyncio.get_running_loop()
        cog = MusicCog(bot)

        vc = MagicMock()
        vc.is_connected.return_value = False
        vc.play = MagicMock()

        ctx = MagicMock()
        ctx.guild.id = 2
        ctx.voice_client = vc
        ctx.send = AsyncMock()

        player = cog.get_player(2)
        player.queue.append({"url": "https://youtube.com/watch?v=2", "title": "Song B", "requester": "Tester"})

        with patch("src.bot.cogs.music.YTDLSource.from_url", new=AsyncMock(return_value=MagicMock())):
            await cog.play_next(ctx)

        vc.play.assert_not_called()
        self.assertIsNone(player.current)

    async def test_play_does_not_restart_when_paused_and_reuses_fresh_data(self):
        from src.bot.cogs.music import MusicCog

        bot = MagicMock()
        bot.loop = asyncio.get_running_loop()
        cog = MusicCog(bot)

        vc = MagicMock()
        vc.is_playing.return_value = False
        vc.is_paused.return_value = True
        vc.is_connected.return_value = True

        msg = MagicMock()
        msg.edit = AsyncMock()

        import discord
        ctx = MagicMock()
        ctx.guild.id = 3
        ctx.author = "Tester"
        ctx.voice_client = vc
        ctx.interaction = MagicMock(spec=discord.Interaction)
        ctx.defer = AsyncMock()
        ctx.send = AsyncMock(return_value=msg)

        cog.play_next = AsyncMock()
        extracted = {
            "entries": [
                {
                    "title": "Lofi",
                    "webpage_url": "https://youtube.com/watch?v=abc",
                    "url": "https://rr1.googlevideo.com/stream",
                }
            ]
        }

        with patch("src.bot.cogs.music.ytdl.extract_info", return_value=extracted):
            await cog.play.callback(cog, ctx, query="lofi")

        cog.play_next.assert_not_awaited()
        ctx.defer.assert_awaited_once()
        self.assertIn("_fresh_data", cog.get_player(3).queue[0])


class TestServerTemplateApplyButton(unittest.TestCase):
    def _check_template_file(self, path: pathlib.Path):
        html = path.read_text(encoding="utf-8")
        defs = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", html))
        uses = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", html))
        missing = sorted(uses - defs)
        self.assertEqual(missing, [], f"{path} has undefined CSS variables: {missing}")
        self.assertIn('id="apply-template-btn"', html)
        self.assertIn("chill_cafe", html)

    def test_server_html_defines_all_css_variables_and_matches_kserver_copy(self):
        main_tpl = REPO_ROOT / "templates" / "server.html"
        kserver_tpl = REPO_ROOT / "kserver" / "templates" / "server.html"
        self._check_template_file(main_tpl)
        self._check_template_file(kserver_tpl)
        self.assertEqual(main_tpl.read_bytes(), kserver_tpl.read_bytes())


if __name__ == "__main__":
    unittest.main()

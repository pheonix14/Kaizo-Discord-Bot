import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class TestRemoteTasksCog(unittest.IsolatedAsyncioTestCase):
    async def test_process_task_missing_guild_marks_error(self):
        from src.bot.cogs.remote_tasks import RemoteTasksCog

        bot = MagicMock()
        bot.get_guild.return_value = None
        cog = RemoteTasksCog(bot, start_loops=False)

        with patch("src.bot.cogs.remote_tasks.db_client") as mock_db:
            await cog.process_task({
                "id": "t-1",
                "guild_id": "999",
                "action": "stats_refresh_all",
                "payload": {},
            })

        mock_db.table.assert_called_with("bot_tasks")
        update_calls = mock_db.table.return_value.update.call_args_list
        self.assertTrue(any(c.args[0].get("status") == "error" for c in update_calls))

    async def test_process_task_single_channel_font_completes(self):
        import discord
        from src.bot.cogs.remote_tasks import RemoteTasksCog

        channel = MagicMock(spec=discord.TextChannel)
        channel.name = "general-chat"
        channel.edit = AsyncMock()

        guild = MagicMock()
        guild.get_channel.return_value = channel

        bot = MagicMock()
        bot.get_guild.return_value = guild
        cog = RemoteTasksCog(bot, start_loops=False)

        with patch("src.bot.cogs.remote_tasks.db_client") as mock_db:
            await cog.process_task({
                "id": "t-2",
                "guild_id": "123",
                "action": "server_font_apply",
                "payload": {
                    "font_id": "small_caps",
                    "channel_id": "456",
                    "custom_name": "rules",
                },
            })

        channel.edit.assert_awaited_once()
        update_calls = mock_db.table.return_value.update.call_args_list
        self.assertTrue(any(c.args[0].get("status") == "completed" for c in update_calls))

    async def test_publish_heartbeat_writes_bot_wispbyte_row(self):
        from src.bot.cogs.remote_tasks import RemoteTasksCog

        bot = MagicMock()
        bot.is_ready.return_value = True
        bot.latency = 0.042
        bot.guilds = [MagicMock(), MagicMock()]
        bot.users = [MagicMock(), MagicMock(), MagicMock()]
        cog = RemoteTasksCog(bot, start_loops=False)

        with patch("src.bot.cogs.remote_tasks.db_client") as mock_db:
            await cog.publish_heartbeat()

        mock_db.table.assert_called_with("awake_telemetry")
        upsert_payload = mock_db.table.return_value.upsert.call_args.args[0]
        self.assertEqual(upsert_payload["node_url"], "bot://wispbyte")
        self.assertTrue(upsert_payload["is_active"])
        self.assertIn("guilds=2", upsert_payload["label"])

    async def test_giveaways_poll_pending_deduplicates_inflight(self):
        from src.bot.cogs.giveaways import GiveawaysCog

        bot = MagicMock()
        bot.wait_until_ready = AsyncMock()
        cog = GiveawaysCog(bot)
        cog.start_dashboard_giveaway = AsyncMock()

        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
                data=[{"id": "gw-1", "message_id": "pending", "embed_config": {}}]
            )
            await cog._poll_pending_giveaways()
            await cog._poll_pending_giveaways()

        cog.start_dashboard_giveaway.assert_awaited_once_with("gw-1")

    async def test_giveaways_transient_missing_guild_releases_pending_claim(self):
        from src.bot.cogs.giveaways import GiveawaysCog

        bot = MagicMock()
        bot.get_guild.return_value = None
        cog = GiveawaysCog(bot)

        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
                data=[{"id": "gw-retry", "guild_id": "123", "channel_id": "456", "message_id": "pending", "embed_config": {}}]
            )
            await cog._poll_pending_giveaways()

        # Because guild wasn't available yet, gw-retry must NOT stay permanently locked out
        self.assertNotIn("gw-retry", cog._starting_pending)

    async def test_giveaways_startup_load_marks_pending_claim_before_poller(self):
        from src.bot.cogs.giveaways import GiveawaysCog

        bot = MagicMock()
        bot.wait_until_ready = AsyncMock()
        cog = GiveawaysCog(bot)
        cog.start_dashboard_giveaway = AsyncMock(return_value=True)

        future_row = {
            "id": "gw-race",
            "message_id": "pending",
            "end_time": "2099-01-01T00:00:00Z",
            "embed_config": {"ended": False},
        }
        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.execute.return_value = MagicMock(data=[future_row])
            await cog._load_active_giveaways()
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
                data=[future_row]
            )
            await cog._poll_pending_giveaways()

        self.assertIn("gw-race", cog._starting_pending)
        # Allow any spawned startup task to run cleanly
        import asyncio
        await asyncio.sleep(0)
        self.assertEqual(cog.start_dashboard_giveaway.await_count, 1)

    async def test_stats_refresh_handles_none_format_and_interval_zero_cancels_loop(self):
        from src.bot.cogs.remote_tasks import RemoteTasksCog

        channel = MagicMock()
        channel.name = "Old Name"
        channel.edit = AsyncMock()
        guild = MagicMock()
        guild.member_count = 42
        guild.members = []
        guild.get_channel.return_value = channel

        stats_cog = MagicMock()
        stats_cog.stats_loop = MagicMock()
        stats_cog.stats_loop.is_running.return_value = True

        bot = MagicMock()
        bot.get_cog.return_value = stats_cog
        cog = RemoteTasksCog(bot, start_loops=False)

        with patch("src.bot.cogs.remote_tasks.db_client") as mock_db:
            mock_db.get_guild_settings.return_value = {
                "counter_total_chan_id": "777",
                "counter_total_fmt": None,
            }
            await cog._handle_stats_refresh("t-fmt", guild, {})
            channel.edit.assert_awaited_once_with(name="Total: 42")

            await cog._handle_stats_interval("t-int", guild, {"interval": 0})
            stats_cog.stats_loop.cancel.assert_called_once()
            stats_cog.stats_loop.change_interval.assert_not_called()

    async def test_remote_tasks_loops_wait_until_ready_before_first_tick(self):
        from src.bot.cogs.remote_tasks import RemoteTasksCog

        bot = MagicMock()
        bot.wait_until_ready = AsyncMock()
        cog = RemoteTasksCog(bot, start_loops=False)
        await cog._before_poll_tasks()
        await cog._before_heartbeat()
        self.assertEqual(bot.wait_until_ready.await_count, 2)


if __name__ == "__main__":
    unittest.main()

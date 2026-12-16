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
        cog = GiveawaysCog(bot)
        cog.start_dashboard_giveaway = AsyncMock()

        with patch("src.bot.cogs.giveaways.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
                data=[{"id": "gw-1", "message_id": "pending", "embed_config": {}}]
            )
            await cog._poll_pending_giveaways()
            await cog._poll_pending_giveaways()

        cog.start_dashboard_giveaway.assert_awaited_once_with("gw-1")


if __name__ == "__main__":
    unittest.main()

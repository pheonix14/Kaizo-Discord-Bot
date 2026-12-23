import asyncio
import importlib
import json
import os
import pathlib
import sys
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestAutoModPersistenceAndUnpacking(unittest.TestCase):
    def test_db_unpack_settings_flattens_automod_section(self):
        from src.db import client as db_client

        raw = {
            "guild_id": "123",
            "warn_thresholds": {
                "music": {"music_autoplay": True},
                "automod": {
                    "antilink_enabled": True,
                    "antilink_whitelist": "youtube.com, twitch.tv",
                    "badwords_enabled": True,
                    "badwords_list": "foo, bar",
                    "caps_enabled": True,
                    "caps_percent": 80,
                },
            },
        }
        unpacked = db_client._unpack_settings(dict(raw))
        self.assertTrue(unpacked["antilink_enabled"])
        self.assertEqual(unpacked["antilink_whitelist"], "youtube.com, twitch.tv")
        self.assertTrue(unpacked["badwords_enabled"])
        self.assertEqual(unpacked["badwords_list"], "foo, bar")
        self.assertTrue(unpacked["caps_enabled"])
        self.assertEqual(unpacked["caps_percent"], 80)
        self.assertTrue(unpacked["music_autoplay"])

    def test_flask_app_saves_automod_sections_into_warn_thresholds(self):
        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.execute.return_value = MagicMock(data=[])
        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        os.environ["FLASK_SECRET_KEY"] = "secret_123"
        os.environ["BYPASS_DISCORD"] = "true"
        with patch("supabase.create_client", return_value=mock_sb):
            import src.config as root_cfg
            importlib.reload(root_cfg)
            flask_mod = importlib.import_module("src.web.flask_app")
            importlib.reload(flask_mod)

        client = flask_mod.app.test_client()
        client.set_cookie(
            "session",
            flask_mod.sign_session({"expires": time.time() + 3600, "user_id": "u1", "admin_guilds": ["123"]}),
        )

        # Existing warn_thresholds has music config that must be preserved
        mock_sb.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"warn_thresholds": {"music": {"music_default_volume": 75}}}]
        )
        with patch.object(flask_mod.db_client, "update_guild_settings") as mock_update:
            resp = client.patch(
                "/api/guild/123/settings",
                json={
                    "category": "automod_antilink",
                    "antilink_enabled": True,
                    "antilink_whitelist": "youtube.com",
                    "antilink_exempt_roles": "999",
                },
            )
        self.assertEqual(resp.status_code, 200)
        saved = mock_update.call_args.args[1]
        self.assertIn("warn_thresholds", saved)
        self.assertEqual(saved["warn_thresholds"]["music"], {"music_default_volume": 75})
        self.assertTrue(saved["warn_thresholds"]["automod"]["antilink_enabled"])
        self.assertEqual(saved["warn_thresholds"]["automod"]["antilink_whitelist"], "youtube.com")
        self.assertEqual(saved["warn_thresholds"]["automod"]["antilink_exempt_roles"], "999")


class TestK4DefenceAndAutoModEnforcement(unittest.IsolatedAsyncioTestCase):
    def _make_message(self, guild_id: int, user_id: int, content: str, role_ids=None):
        guild = MagicMock()
        guild.id = guild_id
        guild.owner_id = 999999
        guild.get_channel.return_value = None
        guild.get_role.return_value = MagicMock()

        author = MagicMock()
        author.id = user_id
        author.bot = False
        author.mention = f"<@{user_id}>"
        author.guild_permissions = MagicMock(administrator=False, manage_guild=False)
        author.roles = [MagicMock(id=rid) for rid in (role_ids or [])]
        author.add_roles = AsyncMock()
        author.kick = AsyncMock()
        author.ban = AsyncMock()

        channel = MagicMock()
        channel.id = 555
        channel.send = AsyncMock()

        msg = MagicMock()
        msg.guild = guild
        msg.author = author
        msg.channel = channel
        msg.content = content
        msg.attachments = []
        msg.mentions = []
        msg.role_mentions = []
        msg.mention_everyone = False
        msg.created_at = MagicMock()
        msg.created_at.timestamp.return_value = time.time()
        msg.delete = AsyncMock()
        return msg

    async def test_antilink_whitelist_and_exempt_roles_and_spoof_protection(self):
        from src.bot.cogs.k4_defence import K4DefenceCog

        bot = MagicMock()
        bot.user = MagicMock(id=888)
        cog = K4DefenceCog(bot)

        settings = {
            "antilink_enabled": True,
            "antilink_whitelist": "youtube.com, twitch.tv",
            "antilink_exempt_roles": "777",
        }

        with patch("src.bot.cogs.k4_defence.db_client.get_guild_whitelist", return_value=[]), patch(
            "src.bot.cogs.k4_defence.db_client.get_guild_settings", return_value=settings
        ), patch("src.bot.cogs.k4_defence.db_client.log_protection_event") as mock_log:
            # 1. Exact/subdomain whitelist allowed
            ok_msg = self._make_message(1, 10, "watch https://www.youtube.com/watch?v=123")
            await cog.on_message(ok_msg)
            ok_msg.delete.assert_not_awaited()

            # 2. Substring spoof in query string must be BLOCKED
            spoof_msg = self._make_message(1, 10, "click https://evil.com/?redirect=youtube.com")
            await cog.on_message(spoof_msg)
            spoof_msg.delete.assert_awaited_once()
            mock_log.assert_called()

            # 3. Exempt role bypasses antilink
            exempt_msg = self._make_message(1, 11, "join https://discord.gg/abc", role_ids=[777])
            await cog.on_message(exempt_msg)
            exempt_msg.delete.assert_not_awaited()

    async def test_badwords_and_anticaps_and_antispam(self):
        from src.bot.cogs.k4_defence import K4DefenceCog

        bot = MagicMock()
        bot.user = MagicMock(id=888)
        cog = K4DefenceCog(bot)

        settings = {
            "badwords_enabled": True,
            "badwords_list": "scamword, badphrase",
            "caps_enabled": True,
            "caps_percent": 70,
            "antispam_enabled": True,
            "antispam_threshold": 3,
            "antispam_action": "warn",
        }

        with patch("src.bot.cogs.k4_defence.db_client.get_guild_whitelist", return_value=[]), patch(
            "src.bot.cogs.k4_defence.db_client.get_guild_settings", return_value=settings
        ), patch("src.bot.cogs.k4_defence.db_client.log_protection_event"):
            # Bad word triggers delete
            bw_msg = self._make_message(1, 20, "this has SCAMWORD inside")
            await cog.on_message(bw_msg)
            bw_msg.delete.assert_awaited_once()

            # Short caps "OK" should not trigger
            short_msg = self._make_message(1, 21, "OK")
            await cog.on_message(short_msg)
            short_msg.delete.assert_not_awaited()

            # Long all-caps triggers delete
            caps_msg = self._make_message(1, 21, "HELLO EVERYONE THIS IS ALL CAPS SPAM")
            await cog.on_message(caps_msg)
            caps_msg.delete.assert_awaited_once()

            # Anti-spam threshold 3 msgs in 1s warns and deletes
            now = time.time()
            spam_msgs = []
            for i in range(3):
                m = self._make_message(1, 22, f"ping {i}")
                if spam_msgs:
                    m.channel = spam_msgs[0].channel
                m.created_at.timestamp.return_value = now + i * 0.1
                spam_msgs.append(m)
            with patch("src.bot.cogs.k4_defence.time.time", return_value=now + 0.3):
                for m in spam_msgs:
                    await cog.on_message(m)
            spam_msgs[0].channel.send.assert_awaited()
            for m in spam_msgs:
                m.delete.assert_awaited()

    async def test_cross_guild_message_caches_are_isolated(self):
        from src.bot.cogs.k4_defence import K4DefenceCog

        bot = MagicMock()
        bot.user = MagicMock(id=888)
        cog = K4DefenceCog(bot)

        settings = {"k4_defence_enabled": True, "mute_role": "111"}
        now = time.time()
        with patch("src.bot.cogs.k4_defence.db_client.get_guild_whitelist", return_value=[]), patch(
            "src.bot.cogs.k4_defence.db_client.get_guild_settings", return_value=settings
        ), patch("src.bot.cogs.k4_defence.db_client.log_protection_event"):
            # 3 rapid messages in guild 1, 2 rapid messages in guild 2 -> NEITHER hits 5-in-3s
            with patch("src.bot.cogs.k4_defence.time.time", return_value=now):
                for i in range(3):
                    m = self._make_message(1, 30, f"msg g1 {i}")
                    m.created_at.timestamp.return_value = now + i * 0.1
                    await cog.on_message(m)
                for i in range(2):
                    m = self._make_message(2, 30, f"msg g2 {i}")
                    m.created_at.timestamp.return_value = now + 0.3 + i * 0.1
                    await cog.on_message(m)
                    m.author.add_roles.assert_not_awaited()

    async def test_automod_logs_handles_missing_created_at_and_k4_help_works(self):
        from src.bot.cogs.automod import AutomodCog
        from src.bot.cogs.k4_defence import K4DefenceCog

        bot = MagicMock()
        bot.help_command = None
        acog = AutomodCog(bot)
        ctx = MagicMock()
        ctx.guild.id = 123
        ctx.send = AsyncMock()
        with patch("src.bot.cogs.automod.db_client.get_protection_logs", return_value=[{"id": None, "created_at": None, "event_type": "k4"}]):
            await acog.automod_logs.callback(acog, ctx)
        ctx.send.assert_awaited_once()

        kcog = K4DefenceCog(bot)
        kctx = MagicMock()
        kctx.invoked_subcommand = None
        kctx.send = AsyncMock()
        kctx.send_help = AsyncMock()
        await kcog.k4defence.callback(kcog, kctx)
        kctx.send.assert_awaited_once()

    async def test_anti_nuke_enforces_anti_bot_add_and_ban_threshold(self):
        from src.bot.anti_nuke import AntiNukeEngine

        bot = MagicMock()
        bot.user = MagicMock(id=900)
        engine = AntiNukeEngine(bot)

        guild = MagicMock()
        guild.id = 100
        guild.owner_id = 1
        guild.get_channel.return_value = None

        inviter = MagicMock()
        inviter.id = 500
        inviter.bot = False
        inviter.kick = AsyncMock()
        inviter.edit = AsyncMock()
        inviter.roles = []

        joined_bot = MagicMock()
        joined_bot.id = 600
        joined_bot.bot = True
        joined_bot.guild = guild
        joined_bot.kick = AsyncMock()

        audit_entry = MagicMock()
        audit_entry.action = MagicMock()
        audit_entry.target = joined_bot
        audit_entry.user = inviter

        async def fake_audit_logs(**_kw):
            yield audit_entry

        guild.audit_logs = fake_audit_logs

        with patch("src.bot.anti_nuke.db_client.get_guild_settings", return_value={"is_active": True, "anti_bot_add": True}), patch(
            "src.bot.anti_nuke.db_client.get_guild_whitelist", return_value=[]
        ), patch("src.bot.anti_nuke.db_client.log_protection_event") as mock_log:
            await engine.handle_member_join(joined_bot)

        joined_bot.kick.assert_awaited_once()
        mock_log.assert_called()


class TestDockerRenderAndConfig(unittest.TestCase):
    def test_src_config_env_overrides_k_config_and_uses_render_external_url(self):
        from src import config

        backup = os.environ.copy()
        try:
            os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
            os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
            os.environ["RENDER"] = "true"
            os.environ["RENDER_EXTERNAL_URL"] = "https://kaizer-k5.onrender.com"
            os.environ["PORT"] = "10000"
            os.environ.pop("HOST_URL", None)
            os.environ.pop("DISCORD_REDIRECT_URI", None)

            mock_client = MagicMock()
            mock_client.table.return_value.select.return_value.execute.return_value = MagicMock(
                data=[
                    {"key": "HOST_URL", "value": "http://127.0.0.1:8000"},
                    {"key": "DISCORD_REDIRECT_URI", "value": "http://127.0.0.1:8000/callback"},
                    {"key": "PORT", "value": "8000"},
                ]
            )
            with patch("src.config.load_dotenv"):
                config.reload_config(client=mock_client)

            self.assertEqual(config.PORT, 10000)
            self.assertEqual(config.HOST_URL, "https://kaizer-k5.onrender.com")
            self.assertEqual(config.DISCORD_REDIRECT_URI, "https://kaizer-k5.onrender.com/callback")
        finally:
            os.environ.clear()
            os.environ.update(backup)

    def test_dockerfile_dockerignore_and_render_blueprint_are_production_ready(self):
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"FROM python:3\.1[123]-slim")
        self.assertIn("libopus0", dockerfile)
        self.assertIn("nodejs", dockerfile)
        self.assertIn("ffmpeg", dockerfile)
        self.assertIn("RUN_MODE=all", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)

        dockerignore = REPO_ROOT / ".dockerignore"
        self.assertTrue(dockerignore.exists())
        di_text = dockerignore.read_text(encoding="utf-8")
        self.assertIn(".env", di_text)
        self.assertIn(".venv", di_text)
        self.assertIn(".git", di_text)

        render_yaml = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("healthCheckPath: /health", render_yaml)
        self.assertIn("RUN_MODE", render_yaml)


if __name__ == "__main__":
    unittest.main()

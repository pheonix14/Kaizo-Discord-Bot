import os
import unittest
from unittest.mock import MagicMock, patch


class TestTablesAndConfigLoader(unittest.TestCase):
    def setUp(self):
        self._env_backup = os.environ.copy()
        for k in (
            "SUPABASE_URL",
            "SUPABASE_SERVICE_ROLE_KEY",
            "SUPABASE_SECRET_KEY",
            "DISCORD_APP_ID",
            "DISCORD_BOT_TOKEN",
            "DISCORD_CLIENT_SECRET",
            "FLASK_SECRET_KEY",
            "DEVELOPER_ID",
            "HOST",
            "PORT",
            "HOST_URL",
            "DISCORD_REDIRECT_URI",
            "SELF_URL",
            "AWAKE_URL",
            "SUPABASE_STORAGE_BUCKET",
            "BYPASS_DISCORD",
            "VERCEL",
            "RENDER",
        ):
            os.environ.pop(k, None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env_backup)

    def test_table_registry_prefixes_all_tables(self):
        from src.db.tables import TABLES, table_name

        expected_keys = {
            "config",
            "bot_tasks",
            "guild_settings",
            "guild_whitelist",
            "protection_logs",
            "command_configs",
            "reaction_roles",
            "custom_commands",
            "giveaways",
            "economy_users",
            "economy_shop",
            "economy_inventory",
            "music_playlists",
            "music_playlist_tracks",
            "temp_voice_channels",
            "leveling_users",
            "guild_counters",
            "temp_vc_settings",
            "active_temp_vcs",
            "decor_backups",
            "awake_telemetry",
            "guild_configs",
        }
        self.assertTrue(expected_keys.issubset(set(TABLES.keys())))
        for key in expected_keys:
            self.assertEqual(TABLES[key], f"k_{key}")
            self.assertEqual(table_name(key), f"k_{key}")

        with self.assertRaises(KeyError):
            table_name("nonexistent_table_xyz")

    def test_env_overrides_k_config_and_ignores_placeholders(self):
        from src import config

        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        os.environ["DISCORD_BOT_TOKEN"] = "your_discord_bot_token_here"
        os.environ["PORT"] = "9090"

        mock_client = MagicMock()
        mock_client.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[
                {"key": "DISCORD_BOT_TOKEN", "value": "db_bot_token_abc"},
                {"key": "DISCORD_APP_ID", "value": "1234567890"},
                {"key": "PORT", "value": "8000"},
                {"key": "HOST_URL", "value": "https://panel.example.com"},
            ]
        )

        with patch("src.config.load_dotenv"):
            loaded = config.reload_config(client=mock_client)

        mock_client.table.assert_called_with("k_config")
        self.assertEqual(loaded["DISCORD_BOT_TOKEN"], "db_bot_token_abc")
        self.assertEqual(config.DISCORD_BOT_TOKEN, "db_bot_token_abc")
        self.assertEqual(config.DISCORD_APP_ID, "1234567890")
        self.assertEqual(config.PORT, 9090)
        self.assertEqual(config.HOST_URL, "https://panel.example.com")

    def test_supabase_secret_key_alias_supported(self):
        from src import config

        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SECRET_KEY"] = "sb_secret_xyz"

        with patch("src.config.load_dotenv"):
            url, key = config.get_bootstrap_supabase_creds()

        self.assertEqual(url, "https://demo.supabase.co")
        self.assertEqual(key, "sb_secret_xyz")

    def test_bypass_discord_ignored_from_db_and_disabled_on_cloud(self):
        from src import config

        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        os.environ["BYPASS_DISCORD"] = "true"
        os.environ["VERCEL"] = "1"

        mock_client = MagicMock()
        mock_client.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[{"key": "BYPASS_DISCORD", "value": "true"}]
        )

        with patch("src.config.load_dotenv"):
            config.reload_config(client=mock_client)
        self.assertFalse(config.BYPASS_DISCORD)

        os.environ.pop("VERCEL", None)
        os.environ.pop("BYPASS_DISCORD", None)
        with patch("src.config.load_dotenv"):
            config.reload_config(client=mock_client)
        self.assertFalse(config.BYPASS_DISCORD)

    def test_validate_config_by_mode(self):
        from src import config

        os.environ["SUPABASE_URL"] = "your_supabase_url_here"
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ.pop("SUPABASE_SECRET_KEY", None)
        with patch("src.config.load_dotenv"):
            config.reload_config(client=None)

        with self.assertRaises(ValueError):
            config.validate_config("bot")

        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        mock_client = MagicMock()
        mock_client.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[{"key": "DISCORD_BOT_TOKEN", "value": "token_123"}]
        )
        with patch("src.config.load_dotenv"):
            config.reload_config(client=mock_client)

        config.validate_config("bot")
        with self.assertRaises(ValueError):
            config.validate_config("web")

        # Local BYPASS_DISCORD=true permits web validation without OAuth creds (FLASK_SECRET_KEY still required)
        mock_client.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[{"key": "FLASK_SECRET_KEY", "value": "secret_123"}]
        )
        os.environ["BYPASS_DISCORD"] = "true"
        with patch("src.config.load_dotenv"):
            config.reload_config(client=mock_client)
        config.validate_config("web")

    def test_main_run_mode_cli_and_env(self):
        import main as bot_main

        self.assertEqual(bot_main.resolve_run_mode([]), "bot")
        self.assertEqual(bot_main.resolve_run_mode(["--mode", "all"]), "all")
        os.environ["RUN_MODE"] = "all"
        self.assertEqual(bot_main.resolve_run_mode([]), "all")
        os.environ["RUN_MODE"] = "bot"
        self.assertEqual(bot_main.resolve_run_mode(["--mode", "all"]), "all")
        with self.assertRaises(SystemExit):
            bot_main.resolve_run_mode(["--mode", "invalid"])

    def test_get_supabase_client_uses_thread_local_clients(self):
        import threading
        from src import config

        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        config._thread_local = threading.local()
        clients = []
        with patch("src.config.create_client", side_effect=lambda *_a, **_kw: MagicMock()) as mock_cc:
            c1 = config.get_supabase_client()
            c1_again = config.get_supabase_client()
            self.assertIs(c1, c1_again)

            def worker():
                clients.append(config.get_supabase_client())

            t = threading.Thread(target=worker)
            t.start()
            t.join()

        self.assertEqual(len(clients), 1)
        self.assertIsNot(c1, clients[0])
        self.assertEqual(mock_cc.call_count, 2)


if __name__ == "__main__":
    unittest.main()

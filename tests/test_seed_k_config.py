import os
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestSqlAndSeedCli(unittest.TestCase):
    def test_supabase_master_defines_all_k_tables_and_rls(self):
        from src.db.tables import TABLES

        sql = (ROOT / "supabase_master.sql").read_text(encoding="utf-8")
        for tbl in TABLES.values():
            self.assertRegex(
                sql,
                rf"CREATE TABLE IF NOT EXISTS\s+{re.escape(tbl)}\b",
                f"Missing {tbl} in supabase_master.sql",
            )
        self.assertIn("ALTER TABLE k_config ENABLE ROW LEVEL SECURITY", sql)
        self.assertIn("k-uploads", sql)

    def test_migration_script_renames_legacy_tables(self):
        from src.db.tables import TABLES

        mig = (ROOT / "supabase_migrate_k_prefix.sql").read_text(encoding="utf-8")
        for logical, prefixed in TABLES.items():
            if logical in ("config", "bot_tasks"):
                continue
            self.assertIn(logical, mig)
            self.assertIn(prefixed, mig)
        self.assertIn("k_config", mig)
        self.assertIn("k_bot_tasks", mig)

    def test_env_example_only_contains_supabase_bootstrap(self):
        env_ex = (ROOT / ".env.example").read_text(encoding="utf-8")
        active_keys = {
            line.split("=", 1)[0].strip()
            for line in env_ex.splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        }
        self.assertEqual(active_keys, {"SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"})

    def test_seed_k_config_helpers_and_masking(self):
        from scripts.seed_k_config import build_upsert_rows, collect_env_overrides, format_masked_rows

        rows = build_upsert_rows(["DISCORD_BOT_TOKEN=tok_secret_9876", "PORT=8000"])
        by_key = {r["key"]: r for r in rows}
        self.assertTrue(by_key["DISCORD_BOT_TOKEN"]["is_secret"])
        self.assertFalse(by_key["PORT"]["is_secret"])

        env_backup = os.environ.copy()
        try:
            os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
            os.environ["DISCORD_BOT_TOKEN"] = "your_discord_bot_token_here"
            os.environ["DISCORD_APP_ID"] = "123456"
            os.environ["BYPASS_DISCORD"] = "true"
            collected = collect_env_overrides()
            self.assertNotIn("SUPABASE_URL", collected)
            self.assertNotIn("DISCORD_BOT_TOKEN", collected)
            self.assertNotIn("BYPASS_DISCORD", collected)
            self.assertEqual(collected["DISCORD_APP_ID"], "123456")
        finally:
            os.environ.clear()
            os.environ.update(env_backup)

        masked = format_masked_rows([
            {"key": "DISCORD_BOT_TOKEN", "value": "super_secret_token_value", "is_secret": True},
            {"key": "HOST_URL", "value": "https://panel.example.com", "is_secret": False},
        ])
        self.assertNotIn("super_secret_token_value", masked)
        self.assertIn("https://panel.example.com", masked)


if __name__ == "__main__":
    unittest.main()

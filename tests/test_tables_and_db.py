import pathlib
import re
import unittest
from unittest.mock import MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
LITERAL_TABLE_RE = re.compile(r'(?<!db_client)\.(?:table|from_)\(\s*["\']([^"\']+)["\']\s*\)')


class TestTablesAndDbClient(unittest.TestCase):
    def test_db_client_table_routes_to_k_prefixed_names(self):
        from src.db import client as db_client

        mock_sb = MagicMock()
        with patch("src.config.get_supabase_client", return_value=mock_sb):
            db_client.table("guild_settings")
        mock_sb.table.assert_called_once_with("k_guild_settings")

    def test_embedded_postgrest_joins_use_k_prefixed_relations(self):
        from src.db import client as db_client

        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[]
        )
        with patch("src.config.get_supabase_client", return_value=mock_sb):
            db_client.get_playlist("g1", "pl1", "u1")
        mock_sb.table.assert_called_with("k_music_playlists")
        mock_sb.table.return_value.select.assert_called_with("*, k_music_playlist_tracks(*)")

        mock_sb.reset_mock()
        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[]
        )
        with patch("src.config.get_supabase_client", return_value=mock_sb):
            db_client.get_inventory("g1", "u1")
        mock_sb.table.assert_called_with("k_economy_inventory")
        mock_sb.table.return_value.select.assert_called_with("quantity, k_economy_shop(*)")

    def test_no_unprefixed_literal_table_calls_in_db_and_bot(self):
        violations = []
        for sub in ("db", "bot"):
            for py_file in (SRC_DIR / sub).rglob("*.py"):
                text = py_file.read_text(encoding="utf-8")
                for match in LITERAL_TABLE_RE.finditer(text):
                    name = match.group(1)
                    if not name.startswith("k_"):
                        violations.append(f"{py_file.relative_to(ROOT)}: {name}")
        self.assertEqual(violations, [], f"Unprefixed table calls remain: {violations}")

    def test_no_unprefixed_tables_or_direct_managed_getenv_in_web(self):
        violations = []
        managed_getenv_re = re.compile(
            r'os\.(?:getenv|environ\.get)\(\s*["\']('
            r'FLASK_SECRET_KEY|DISCORD_CLIENT_SECRET|DISCORD_REDIRECT_URI|HOST_URL|SELF_URL|AWAKE_URL'
            r')["\']'
        )
        for py_file in (SRC_DIR / "web").rglob("*.py"):
            text = py_file.read_text(encoding="utf-8")
            for match in LITERAL_TABLE_RE.finditer(text):
                name = match.group(1)
                if not name.startswith("k_"):
                    violations.append(f"table {py_file.relative_to(ROOT)}: {name}")
            for match in managed_getenv_re.finditer(text):
                violations.append(f"getenv {py_file.relative_to(ROOT)}: {match.group(1)}")
        self.assertEqual(violations, [], f"Legacy web violations: {violations}")


if __name__ == "__main__":
    unittest.main()

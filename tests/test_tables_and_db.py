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
        mock_sb.table.return_value.select.assert_called_with("item_id, quantity, k_economy_shop(*)")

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

    def test_update_guild_settings_unpacks_and_inserts_when_missing(self):
        from src.db import client as db_client

        db_client.clear_guild_cache("g-missing")
        mock_sb = MagicMock()
        table_builder = mock_sb.table.return_value
        # Simulate .update().eq().execute() affecting 0 rows (no row yet)
        table_builder.update.return_value.eq.return_value.execute.return_value = MagicMock(data=[])
        table_builder.insert.return_value.execute.return_value = MagicMock(
            data=[{
                "guild_id": "g-missing",
                "prefix": "!",
                "warn_thresholds": {"economy": {"daily_amount": 250}, "music": {"dj_role": "99"}},
            }]
        )
        with patch("src.config.get_supabase_client", return_value=mock_sb):
            updated = db_client.update_guild_settings("g-missing", {"prefix": "!"})
            self.assertEqual(updated.get("daily_amount"), 250)
            self.assertEqual(updated.get("dj_role"), "99")
            # Subsequent read must get unpacked dict from cache
            cached = db_client.get_guild_settings("g-missing")
            self.assertEqual(cached.get("daily_amount"), 250)

    def test_db_caches_expire_after_ttl(self):
        from src.db import client as db_client

        db_client.clear_guild_cache("g-ttl")
        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.eq.return_value.execute.side_effect = [
            MagicMock(data=[{"guild_id": "g-ttl", "prefix": "k!"}]),
            MagicMock(data=[{"guild_id": "g-ttl", "prefix": "!"}]),
        ]
        clock = [100.0]
        with patch("src.config.get_supabase_client", return_value=mock_sb), patch(
            "src.db.client.time.monotonic", side_effect=lambda: clock[0]
        ):
            first = db_client.get_guild_settings("g-ttl")
            self.assertEqual(first.get("prefix"), "k!")
            clock[0] = 105.0
            still_cached = db_client.get_guild_settings("g-ttl")
            self.assertEqual(still_cached.get("prefix"), "k!")
            clock[0] = 140.0
            refreshed = db_client.get_guild_settings("g-ttl")
            self.assertEqual(refreshed.get("prefix"), "!")


class TestCogJoinedTableFixes(unittest.IsolatedAsyncioTestCase):
    async def test_economy_inventory_and_equip_handle_k_prefixed_join_and_item_id(self):
        from unittest.mock import AsyncMock
        from src.db import client as db_client
        from src.bot.cogs.economy import EconomyCog

        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[]
        )
        with patch("src.config.get_supabase_client", return_value=mock_sb):
            db_client.get_inventory("g1", "u1")
        select_expr = mock_sb.table.return_value.select.call_args.args[0]
        self.assertIn("item_id", select_expr)

        cog = EconomyCog(MagicMock())
        ctx = MagicMock()
        ctx.guild.id = 123
        ctx.author.id = 456
        ctx.author.display_name = "Alice"
        ctx.author.roles = []
        ctx.author.add_roles = AsyncMock()
        ctx.send = AsyncMock()
        role_obj = MagicMock()
        role_obj.mention = "@VIP"
        ctx.guild.get_role.return_value = role_obj

        joined_rows = [{
            "item_id": "item-1",
            "quantity": 2,
            "k_economy_shop": {
                "item_id": "item-1",
                "name": "VIP Role",
                "type": "role",
                "role_id": "777",
                "emoji": None,
            },
        }]
        with patch("src.bot.cogs.economy.db_client.get_inventory", return_value=joined_rows):
            await cog.inventory.callback(cog, ctx, user=None)
        ctx.send.assert_awaited()
        sent_embed = ctx.send.call_args.kwargs.get("embed")
        self.assertIsNotNone(sent_embed)
        self.assertIn("VIP Role", sent_embed.description)

        ctx.send.reset_mock()
        no_top_item_id = [{
            "quantity": 1,
            "k_economy_shop": {"item_id": "item-1", "name": "VIP Role", "type": "role", "role_id": "777"},
        }]
        with patch(
            "src.bot.cogs.economy.db_client.get_shop_item",
            return_value={"item_id": "item-1", "name": "VIP Role", "type": "role", "role_id": "777"},
        ), patch("src.bot.cogs.economy.db_client.get_inventory", return_value=no_top_item_id):
            await cog.equip.callback(cog, ctx, item_name="VIP Role")
        ctx.author.add_roles.assert_awaited_once_with(role_obj)

    async def test_music_playlist_load_reads_k_music_playlist_tracks(self):
        from unittest.mock import AsyncMock
        from src.bot.cogs.music import MusicCog

        cog = MusicCog(MagicMock())
        cog.play_next = AsyncMock()
        player = MagicMock()
        player.queue = []
        cog.get_player = MagicMock(return_value=player)

        ctx = MagicMock()
        ctx.guild.id = 123
        ctx.author.id = 456
        ctx.voice_client = MagicMock()
        ctx.voice_client.is_playing.return_value = False
        ctx.send = AsyncMock()

        playlist = {
            "id": "pl-1",
            "name": "chill",
            "k_music_playlist_tracks": [
                {"title": "LoFi Beat", "url": "https://example.com/1", "position": 0}
            ],
        }
        with patch("src.db.client.get_playlist", return_value=playlist):
            await cog.playlist_load.callback(cog, ctx, name="chill")

        self.assertEqual(len(player.queue), 1)
        self.assertEqual(player.queue[0]["title"], "LoFi Beat")


if __name__ == "__main__":
    unittest.main()

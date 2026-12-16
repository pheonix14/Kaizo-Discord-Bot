import io
import json
import os
import pathlib
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
KSERVER_DIR = ROOT / "kserver"


class TestKServerStandalone(unittest.TestCase):
    def setUp(self):
        self._env_backup = os.environ.copy()
        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "service_secret_123"
        os.environ["FLASK_SECRET_KEY"] = "test_flask_secret_key_0123456789"
        os.environ["DISCORD_APP_ID"] = "123456789"
        os.environ["DISCORD_CLIENT_SECRET"] = "client_secret_abc"
        os.environ["DISCORD_BOT_TOKEN"] = "bot_token_xyz"
        os.environ["VERCEL"] = "1"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env_backup)

    def _import_kserver_app(self):
        if str(KSERVER_DIR) not in sys.path:
            sys.path.insert(0, str(KSERVER_DIR))
        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.execute.return_value = MagicMock(data=[])
        with patch("supabase.create_client", return_value=mock_sb), patch(
            "threading.Thread"
        ) as mock_thread:
            import importlib
            if "api.index" in sys.modules:
                del sys.modules["api.index"]
            if "app" in sys.modules:
                del sys.modules["app"]
            if "config" in sys.modules:
                del sys.modules["config"]
            if "db" in sys.modules:
                del sys.modules["db"]
            idx = importlib.import_module("api.index")
            return idx.app, mock_sb, mock_thread

    def test_kserver_deployment_files_exist_and_lightweight(self):
        self.assertTrue((KSERVER_DIR / "vercel.json").exists())
        self.assertTrue((KSERVER_DIR / "render.yaml").exists())
        self.assertTrue((KSERVER_DIR / "api" / "index.py").exists())
        reqs = (KSERVER_DIR / "requirements.txt").read_text(encoding="utf-8").lower()
        for banned in ("discord.py", "discord-py", "yt-dlp", "pynacl"):
            self.assertNotIn(banned, reqs)
        env_ex = (KSERVER_DIR / ".env.example").read_text(encoding="utf-8")
        active_keys = {
            line.split("=", 1)[0].strip()
            for line in env_ex.splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        }
        self.assertEqual(active_keys, {"SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"})

    def test_vercel_import_skips_threads_and_serves_health(self):
        app, _mock_sb, mock_thread = self._import_kserver_app()
        mock_thread.assert_not_called()
        for py_file in KSERVER_DIR.glob("*.py"):
            txt = py_file.read_text(encoding="utf-8")
            self.assertNotIn("import discord\n", txt)
            self.assertNotIn("from src", txt)
        client = app.test_client()
        resp = client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["web"], "healthy")

    def test_unsigned_cookie_rejected_signed_cookie_accepted(self):
        app, mock_sb, _ = self._import_kserver_app()
        import app as kapp

        mock_sb.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "prefix": "k!"}]
        )
        client = app.test_client()

        # Forged plain unsigned JSON cookie must fail
        client.set_cookie("session", json.dumps({"expires": time.time() + 3600}))
        bad_resp = client.get("/api/guild/123/settings")
        self.assertEqual(bad_resp.status_code, 401)

        # Signed cookie via kserver serializer must succeed
        signed_val = kapp.sign_session({"expires": time.time() + 3600, "guild_id": "123"})
        client.set_cookie("session", signed_val)
        ok_resp = client.get("/api/guild/123/settings")
        self.assertEqual(ok_resp.status_code, 200)
        mock_sb.table.assert_called_with("k_guild_settings")

    def test_channels_use_discord_rest_and_tasks_use_k_bot_tasks(self):
        app, mock_sb, _ = self._import_kserver_app()
        import app as kapp

        client = app.test_client()
        client.set_cookie("session", kapp.sign_session({"expires": time.time() + 3600, "guild_id": "123"}))

        with patch("discord_rest.get_guild_channels", return_value=[{"id": "1", "name": "general", "type": "text"}]):
            ch_resp = client.get("/api/guild/123/channels")
        self.assertEqual(ch_resp.status_code, 200)
        self.assertEqual(ch_resp.get_json()[0]["name"], "general")

        mock_sb.table.return_value.insert.return_value.execute.return_value = MagicMock(
            data=[{"id": "task-uuid-1", "status": "pending"}]
        )
        act_resp = client.post(
            "/api/guild/123/server-action",
            json={"action": "server_font_apply", "font_id": "FN-04", "channel_id": "all"},
        )
        self.assertEqual(act_resp.status_code, 200)
        self.assertEqual(act_resp.get_json()["task_id"], "task-uuid-1")
        mock_sb.table.assert_called_with("k_bot_tasks")

        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"id": "task-uuid-1", "status": "completed", "progress": 5, "total": 5, "message": "Done"}]
        )
        prog_resp = client.get("/api/guild/123/task-progress/task-uuid-1")
        self.assertEqual(prog_resp.status_code, 200)
        self.assertEqual(prog_resp.get_json()["task"]["status"], "completed")

    def test_upload_image_uses_supabase_storage_and_status_reads_heartbeat(self):
        app, mock_sb, _ = self._import_kserver_app()
        import app as kapp

        client = app.test_client()
        client.set_cookie("session", kapp.sign_session({"expires": time.time() + 3600, "guild_id": "123"}))

        bucket_mock = mock_sb.storage.from_.return_value
        bucket_mock.get_public_url.return_value = "https://demo.supabase.co/storage/v1/object/public/k-uploads/test.png"

        up_resp = client.post(
            "/api/upload-image",
            data={"image": (io.BytesIO(b"fake-png"), "banner.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(up_resp.status_code, 200)
        mock_sb.storage.from_.assert_called_with("k-uploads")
        self.assertTrue(up_resp.get_json()["url"].startswith("https://"))

        mock_sb.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{
                "node_url": "bot://wispbyte",
                "label": "WISPBYTE BOT | guilds=3 users=42 latency=28ms",
                "last_seen": "2099-01-01T00:00:00Z",
                "is_active": True,
                "peers": ["guilds:3", "users:42", "latency:28ms"],
            }]
        )
        st_resp = client.get("/api/status")
        self.assertEqual(st_resp.status_code, 200)
        st_json = st_resp.get_json()
        self.assertEqual(st_json["status"], "online")
        self.assertEqual(st_json["guilds"], 3)
        self.assertEqual(st_json["latency"], "28ms")


if __name__ == "__main__":
    unittest.main()

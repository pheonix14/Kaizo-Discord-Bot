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

        # Signed cookie via kserver serializer with admin_guilds must succeed
        signed_val = kapp.sign_session(
            {"expires": time.time() + 3600, "guild_id": "123", "user_id": "u1", "admin_guilds": ["123"]}
        )
        client.set_cookie("session", signed_val)
        ok_resp = client.get("/api/guild/123/settings")
        self.assertEqual(ok_resp.status_code, 200)
        mock_sb.table.assert_called_with("k_guild_settings")

    def test_channels_use_discord_rest_and_tasks_use_k_bot_tasks(self):
        app, mock_sb, _ = self._import_kserver_app()
        import app as kapp

        client = app.test_client()
        client.set_cookie(
            "session",
            kapp.sign_session(
                {"expires": time.time() + 3600, "guild_id": "123", "user_id": "u1", "admin_guilds": ["123"]}
            ),
        )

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
        client.set_cookie(
            "session",
            kapp.sign_session(
                {"expires": time.time() + 3600, "guild_id": "123", "user_id": "u1", "admin_guilds": ["123"]}
            ),
        )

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

    def test_idor_cross_guild_blocked_and_signed_oauth_state_enforced(self):
        app, _mock_sb, _ = self._import_kserver_app()
        import app as kapp

        client = app.test_client()
        # User only has admin access to guild 123
        client.set_cookie(
            "session",
            kapp.sign_session({"expires": time.time() + 3600, "user_id": "u1", "admin_guilds": ["123"]}),
        )

        self.assertEqual(client.get("/api/guild/999/settings").status_code, 403)
        self.assertEqual(
            client.post("/api/guild/999/server-action", json={"action": "stats_refresh_all"}).status_code,
            403,
        )
        self.assertEqual(client.get("/dashboard/999").status_code, 403)

        # Unsigned oauth_state must be rejected by /callback
        client.set_cookie("oauth_state", json.dumps({"state": "abc", "expires": time.time() + 600}))
        cb_resp = client.get("/callback?code=c1&state=abc")
        self.assertEqual(cb_resp.status_code, 400)

        # Signed but expired oauth_state must also be rejected
        client.set_cookie("oauth_state", kapp.sign_session({"state": "abc", "expires": time.time() - 10}))
        cb_expired = client.get("/callback?code=c1&state=abc")
        self.assertEqual(cb_expired.status_code, 400)

    def test_command_patch_allowlist_button_emoji_upsert_and_render_telemetry(self):
        app, mock_sb, _ = self._import_kserver_app()
        import app as kapp
        import tempfile

        client = app.test_client()
        client.set_cookie(
            "session",
            kapp.sign_session({"expires": time.time() + 3600, "user_id": "u1", "admin_guilds": ["123"]}),
        )

        # command PATCH must allowlist fields (ignore guild_id / command_name / arbitrary columns)
        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "command_name": "ban", "enabled": True}]
        )
        mock_sb.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "command_name": "ban", "enabled": False}]
        )
        patch_resp = client.patch(
            "/api/guild/123/command/ban",
            json={"enabled": False, "guild_id": "999", "injected_col": "bad"},
        )
        self.assertEqual(patch_resp.status_code, 200)
        update_payload = mock_sb.table.return_value.update.call_args.args[0]
        self.assertEqual(update_payload, {"enabled": False})

        # send-embed-roles must forward button emoji to Discord REST
        with patch("discord_rest.send_message", return_value={"id": "msg-1"}) as mock_send:
            em_resp = client.post(
                "/api/guild/123/send-embed-roles",
                json={
                    "channel_id": "555",
                    "embed_data": {"title": "Roles"},
                    "buttons": [{"label": "VIP", "emoji": "🎉", "style": "primary", "role_id": "888"}],
                },
            )
        self.assertEqual(em_resp.status_code, 200)
        sent_comps = mock_send.call_args.kwargs["components"]
        self.assertEqual(sent_comps[0]["components"][0].get("emoji"), {"name": "🎉"})

        # stats_remove / create_mod_log_channel must insert into k_guild_settings when row is missing
        mock_sb.table.return_value.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[])
        mock_sb.table.return_value.insert.reset_mock()
        sr_resp = client.post(
            "/api/guild/123/server-action",
            json={"action": "stats_remove", "stat_type": "total"},
        )
        self.assertEqual(sr_resp.status_code, 200)
        inserted_rows = [
            c.args[0]
            for c in mock_sb.table.return_value.insert.call_args_list
            if isinstance(c.args[0], dict) and c.args[0].get("guild_id") == "123"
        ]
        self.assertTrue(inserted_rows, "Expected insert into k_guild_settings when row was missing")

        # load_telemetry on Render (VERCEL unset) must prefer Supabase over stale local file
        os.environ.pop("VERCEL", None)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"https://stale.local": {"node_url": "https://stale.local"}}, tf)
            stale_path = tf.name
        try:
            kapp.TELEMETRY_FILE = stale_path
            mock_sb.table.return_value.select.return_value.execute.return_value = MagicMock(
                data=[{"node_url": "bot://wispbyte", "label": "LIVE", "last_seen": "2099-01-01T00:00:00Z", "ping_count": 1, "peers": [], "is_active": True}]
            )
            loaded = kapp.load_telemetry()
            self.assertIn("bot://wispbyte", loaded)
            self.assertNotIn("https://stale.local", loaded)
        finally:
            os.remove(stale_path)

    def test_kserver_template_polls_task_id_on_async_actions(self):
        html = (KSERVER_DIR / "templates" / "server.html").read_text(encoding="utf-8")
        tmpl_start = html.index("async function runServerTemplate(")
        tmpl_end = html.index("function pollTaskProgress(", tmpl_start)
        self.assertIn("data.task_id", html[tmpl_start:tmpl_end])
        self.assertIn("pollTaskProgress(data.task_id", html[tmpl_start:tmpl_end])

        mute_start = html.index("async function createMuteRole(")
        mute_end = html.index("async function createModLogChannel(", mute_start)
        self.assertIn("data.task_id", html[mute_start:mute_end])

        stats_start = html.index("async function handleStatsRefresh(")
        stats_end = html.index("async function loadGuildSettings(", stats_start)
        self.assertIn("data.task_id", html[stats_start:stats_end])

    def test_legacy_web_auth_signing_and_server_callback_bypass_removed(self):
        # 1) src/web/flask_app.py must sign sessions & enforce per-guild IDOR
        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.execute.return_value = MagicMock(data=[])
        os.environ["BYPASS_DISCORD"] = "false"
        with patch("supabase.create_client", return_value=mock_sb):
            import importlib
            import src.config as root_cfg
            importlib.reload(root_cfg)
            flask_mod = importlib.import_module("src.web.flask_app")
            importlib.reload(flask_mod)

        client = flask_mod.app.test_client()
        client.set_cookie(
            "session",
            json.dumps({"expires": time.time() + 3600, "user_id": "u1", "admin_guilds": ["123"]}),
        )
        self.assertEqual(client.get("/api/guild/123/settings").status_code, 401)

        # Signed session on flask_app must enforce per-guild IDOR and allowlist command PATCH
        client.set_cookie(
            "session",
            flask_mod.sign_session({"expires": time.time() + 3600, "user_id": "u1", "admin_guilds": ["123"]}),
        )
        self.assertEqual(client.get("/api/guild/999/settings").status_code, 403)
        mock_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "command_name": "ban", "enabled": True}]
        )
        mock_sb.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "command_name": "ban", "enabled": False}]
        )
        fpatch = client.patch("/api/guild/123/command/ban", json={"enabled": False, "guild_id": "999"})
        self.assertEqual(fpatch.status_code, 200)
        self.assertEqual(mock_sb.table.return_value.update.call_args.args[0], {"enabled": False})

        # 2) src/web/server.py must NOT mint admin sessions from ?guild_id= without OAuth code
        import asyncio
        import types
        fake_fastapi = types.ModuleType("fastapi")
        class _DummyApp:
            def __init__(self, **_kw): pass
            def mount(self, *_a, **_kw): pass
            def get(self, *_a, **_kw): return lambda fn: fn
            def post(self, *_a, **_kw): return lambda fn: fn
            def patch(self, *_a, **_kw): return lambda fn: fn
            def put(self, *_a, **_kw): return lambda fn: fn
            def delete(self, *_a, **_kw): return lambda fn: fn
        fake_fastapi.FastAPI = _DummyApp
        fake_fastapi.Request = object
        fake_fastapi.Response = object
        fake_fastapi.Form = lambda *a, **kw: None
        fake_fastapi.HTTPException = Exception
        fake_fastapi.Depends = lambda fn: fn
        fake_fastapi.Cookie = lambda *a, **kw: None

        fake_responses = types.ModuleType("fastapi.responses")
        fake_responses.HTMLResponse = object
        fake_responses.JSONResponse = lambda content, status_code=200: (status_code, content)
        class _DummyRedirect:
            def __init__(self, url="", status_code=303):
                self.url = url
                self.status_code = status_code
                self.cookies_set = []
            def set_cookie(self, key, value, **_kw):
                self.cookies_set.append((key, value))
        fake_responses.RedirectResponse = _DummyRedirect

        fake_static = types.ModuleType("fastapi.staticfiles")
        fake_static.StaticFiles = lambda **_kw: object()
        fake_tmpl = types.ModuleType("fastapi.templating")
        fake_tmpl.Jinja2Templates = lambda **_kw: MagicMock()

        with patch.dict(
            sys.modules,
            {
                "requests": types.ModuleType("requests"),
                "fastapi": fake_fastapi,
                "fastapi.responses": fake_responses,
                "fastapi.staticfiles": fake_static,
                "fastapi.templating": fake_tmpl,
            },
        ):
            srv = importlib.import_module("src.web.server")
            importlib.reload(srv)
            srv.active_sessions.clear()
            req = MagicMock()
            req.query_params = {"guild_id": "999"}
            resp = asyncio.run(srv.oauth_callback(req, code=None))
            self.assertEqual(srv.active_sessions, {})
            self.assertFalse(getattr(resp, "cookies_set", []))

    def test_kserver_config_falls_back_to_root_env_and_bypass_validates_locally(self):
        import importlib
        import tempfile

        if str(KSERVER_DIR) not in sys.path:
            sys.path.insert(0, str(KSERVER_DIR))
        os.environ.pop("SUPABASE_URL", None)
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ.pop("DISCORD_APP_ID", None)
        os.environ.pop("DISCORD_CLIENT_SECRET", None)
        os.environ.pop("VERCEL", None)
        os.environ["BYPASS_DISCORD"] = "true"

        mock_sb = MagicMock()
        mock_sb.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[{"key": "FLASK_SECRET_KEY", "value": "local_flask_secret"}]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = pathlib.Path(tmpdir)
            (tmp_root / ".env").write_text(
                "SUPABASE_URL=https://demo.supabase.co\nSUPABASE_SERVICE_ROLE_KEY=service_secret_123\n",
                encoding="utf-8",
            )
            fake_kserver_root = tmp_root / "kserver"
            fake_kserver_root.mkdir()
            sys.modules.pop("config", None)
            kcfg = importlib.import_module("config")
            with patch.object(kcfg, "KSERVER_ROOT", fake_kserver_root), patch.object(
                kcfg, "ENV_PATH", fake_kserver_root / ".env"
            ), patch("supabase.create_client", return_value=mock_sb):
                os.environ.pop("SUPABASE_URL", None)
                os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
                os.environ.pop("SUPABASE_SECRET_KEY", None)
                kcfg.reload_config()
                self.assertEqual(kcfg.SUPABASE_URL, "https://demo.supabase.co")
                kcfg.validate_web_config()
                # Reload back to clean env
                os.environ.clear()
                os.environ.update(self._env_backup)


if __name__ == "__main__":
    unittest.main()

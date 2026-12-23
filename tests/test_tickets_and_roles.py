import json
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestTicketSystemFixes(unittest.IsolatedAsyncioTestCase):
    async def test_cog_load_registers_persistent_ticket_views(self):
        from src.bot.cogs.tickets import TicketPanel, TicketView, TicketsCog

        bot = MagicMock()
        cog = TicketsCog(bot)
        await cog.cog_load()

        added_types = [type(call.args[0]) for call in bot.add_view.call_args_list]
        self.assertIn(TicketPanel, added_types)
        self.assertIn(TicketView, added_types)

        panel = TicketPanel()
        btn_dict = panel.create_ticket.to_component_dict()
        self.assertEqual(btn_dict["label"], "Open Ticket")
        self.assertEqual(btn_dict["custom_id"], "create_ticket")

    async def test_deploy_ticket_panel_locks_channel_and_posts_open_button(self):
        import discord
        from src.bot.cogs.tickets import TicketPanel, deploy_ticket_panel

        guild = MagicMock(spec=discord.Guild)
        guild.id = 123456
        guild.default_role = MagicMock(spec=discord.Role)
        guild.me = MagicMock(spec=discord.Member)
        support_role = MagicMock(spec=discord.Role)
        support_role.id = 555

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 987654
        channel.name = "tickets"
        channel.mention = "<#987654>"
        channel.overwrites_for.side_effect = lambda _target: discord.PermissionOverwrite()
        channel.set_permissions = AsyncMock()

        old_panel_msg = MagicMock()
        old_panel_msg.author = MagicMock()
        old_panel_msg.author.id = 111
        comp = MagicMock()
        comp.custom_id = "create_ticket"
        row = MagicMock()
        row.children = [comp]
        old_panel_msg.components = [row]
        old_panel_msg.delete = AsyncMock()

        async def fake_history(limit=25):
            yield old_panel_msg

        channel.history = fake_history
        sent_msg = MagicMock()
        sent_msg.id = 444444
        channel.send = AsyncMock(return_value=sent_msg)

        guild.me.id = 111
        guild.get_channel.return_value = channel
        guild.get_role.return_value = support_role

        settings = {
            "ticket_enabled": True,
            "ticket_panel_channel": "987654",
            "ticket_panel_message": "Click below to talk to staff!",
            "ticket_support_role": "555",
            "embed_color": "#0affe4",
        }

        res = await deploy_ticket_panel(guild, settings, bot_user_id=111)

        self.assertTrue(res["success"])
        self.assertEqual(res["message_id"], "444444")
        # Check @everyone send_messages locked and read allowed
        everyone_calls = [
            c for c in channel.set_permissions.await_args_list if c.args[0] == guild.default_role
        ]
        self.assertTrue(everyone_calls)
        ev_ow = everyone_calls[0].kwargs["overwrite"]
        self.assertFalse(ev_ow.send_messages)
        self.assertFalse(ev_ow.send_messages_in_threads)
        self.assertTrue(ev_ow.read_messages)
        self.assertTrue(ev_ow.read_message_history)

        old_panel_msg.delete.assert_awaited_once()
        channel.send.assert_awaited_once()
        send_kwargs = channel.send.await_args.kwargs
        self.assertIsInstance(send_kwargs["view"], TicketPanel)
        self.assertIn("Click below to talk to staff!", send_kwargs["embed"].description)

    async def test_create_ticket_uses_configured_category_support_role_limit_and_logs(self):
        import discord
        from src.bot.cogs.tickets import TicketPanel, TicketView

        guild = MagicMock(spec=discord.Guild)
        guild.id = 123
        guild.default_role = MagicMock(spec=discord.Role)
        guild.me = MagicMock(spec=discord.Member)

        category = MagicMock(spec=discord.CategoryChannel)
        category.id = 777
        category.name = "Support"

        support_role = MagicMock(spec=discord.Role)
        support_role.id = 888
        support_role.mention = "<@&888>"

        log_channel = MagicMock(spec=discord.TextChannel)
        log_channel.id = 999
        log_channel.send = AsyncMock()

        created_channel = MagicMock(spec=discord.TextChannel)
        created_channel.id = 333
        created_channel.mention = "<#333>"
        created_channel.send = AsyncMock()

        def get_ch(cid):
            return {777: category, 999: log_channel}.get(cid)

        guild.get_channel.side_effect = get_ch
        guild.get_role.return_value = support_role
        guild.categories = []
        guild.text_channels = []
        guild.create_text_channel = AsyncMock(return_value=created_channel)

        interaction = MagicMock(spec=discord.Interaction)
        interaction.guild = guild
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.id = 42
        interaction.user.name = "Xaadsd ✦ Test!"
        interaction.user.mention = "<@42>"
        interaction.response = MagicMock()
        interaction.response.defer = AsyncMock()
        interaction.followup = MagicMock()
        interaction.followup.send = AsyncMock()

        settings = {
            "ticket_enabled": True,
            "ticket_category": "777",
            "ticket_support_role": "888",
            "ticket_log_channel": "999",
            "ticket_limit": 2,
        }

        with patch("src.bot.cogs.tickets.db_client") as mock_db:
            mock_db.get_guild_settings.return_value = settings
            panel = TicketPanel()
            await panel.create_ticket.callback(interaction)

        guild.create_text_channel.assert_awaited_once()
        kw = guild.create_text_channel.await_args.kwargs
        self.assertEqual(kw["category"], category)
        self.assertEqual(kw["name"], "ticket-xaadsd-test")
        self.assertEqual(kw["topic"], "ticket-owner:42")
        self.assertIn(support_role, kw["overwrites"])
        self.assertTrue(kw["overwrites"][support_role].read_messages)
        self.assertTrue(kw["overwrites"][support_role].send_messages)
        self.assertIsInstance(created_channel.send.await_args.kwargs["view"], TicketView)
        log_channel.send.assert_awaited_once()

    async def test_close_ticket_rejects_unauthorized_and_logs_authorized(self):
        import discord
        from src.bot.cogs.tickets import TicketView

        guild = MagicMock(spec=discord.Guild)
        guild.id = 123
        support_role = MagicMock(spec=discord.Role)
        support_role.id = 888
        log_channel = MagicMock(spec=discord.TextChannel)
        log_channel.send = AsyncMock()
        guild.get_channel.return_value = log_channel

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 333
        channel.name = "ticket-alice"
        channel.topic = "ticket-owner:42"
        channel.delete = AsyncMock()

        async def empty_history(limit=100):
            if False:
                yield None

        channel.history = empty_history

        unauth_user = MagicMock(spec=discord.Member)
        unauth_user.id = 99
        unauth_user.roles = []
        unauth_user.guild_permissions = discord.Permissions.none()

        interaction = MagicMock(spec=discord.Interaction)
        interaction.guild = guild
        interaction.channel = channel
        interaction.user = unauth_user
        interaction.response = MagicMock()
        interaction.response.send_message = AsyncMock()
        interaction.followup = MagicMock()

        with patch("src.bot.cogs.tickets.db_client") as mock_db:
            mock_db.get_guild_settings.return_value = {
                "ticket_support_role": "888",
                "ticket_log_channel": "999",
            }
            view = TicketView()
            await view.close_ticket.callback(interaction)

        channel.delete.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

        # Now authorize ticket owner
        owner = MagicMock(spec=discord.Member)
        owner.id = 42
        owner.roles = []
        owner.guild_permissions = discord.Permissions.none()
        interaction.user = owner
        interaction.response.send_message.reset_mock()

        with patch("src.bot.cogs.tickets.db_client") as mock_db, patch(
            "src.bot.cogs.tickets.asyncio.sleep", new=AsyncMock()
        ):
            mock_db.get_guild_settings.return_value = {
                "ticket_support_role": "888",
                "ticket_log_channel": "999",
            }
            await view.close_ticket.callback(interaction)

        log_channel.send.assert_awaited_once()
        channel.delete.assert_awaited_once()

    async def test_auto_setup_ticket_channel_creates_missing_resources_locks_and_saves(self):
        import discord
        from src.bot.cogs.tickets import TicketPanel, auto_setup_ticket_channel

        guild = MagicMock(spec=discord.Guild)
        guild.id = 555
        guild.name = "Test Server"
        guild.default_role = MagicMock(spec=discord.Role)
        guild.me = MagicMock(spec=discord.Member)
        guild.me.id = 111
        guild.roles = [guild.default_role]

        voice_cat = MagicMock(spec=discord.CategoryChannel)
        voice_cat.id = 9001
        voice_cat.name = "planet voice channels"

        tickets_cat = MagicMock(spec=discord.CategoryChannel)
        tickets_cat.id = 9002
        tickets_cat.name = "Tickets"

        support_role = MagicMock(spec=discord.Role)
        support_role.id = 7001
        support_role.name = "Ticket Support"
        support_role.mention = "<@&7001>"

        panel_channel = MagicMock(spec=discord.TextChannel)
        panel_channel.id = 8001
        panel_channel.name = "support"
        panel_channel.mention = "<#8001>"
        panel_channel.overwrites_for.side_effect = lambda _t: discord.PermissionOverwrite()
        panel_channel.set_permissions = AsyncMock()
        async def empty_hist(limit=25):
            if False:
                yield None
        panel_channel.history = empty_hist
        sent_panel = MagicMock(id=3001)
        panel_channel.send = AsyncMock(return_value=sent_panel)

        logs_channel = MagicMock(spec=discord.TextChannel)
        logs_channel.id = 8002
        logs_channel.name = "ticket-logs"
        logs_channel.mention = "<#8002>"

        guild.categories = [voice_cat]
        guild.text_channels = [panel_channel]
        guild.get_role.return_value = None
        guild.get_channel.side_effect = lambda cid: {9001: voice_cat, 8001: panel_channel, 9002: tickets_cat, 8002: logs_channel}.get(cid)
        guild.create_role = AsyncMock(return_value=support_role)
        guild.create_category = AsyncMock(return_value=tickets_cat)
        guild.create_text_channel = AsyncMock(return_value=logs_channel)

        with patch("src.bot.cogs.tickets.db_client") as mock_db:
            mock_db.get_guild_settings.return_value = {
                "guild_id": "555",
                "ticket_enabled": False,
                "ticket_category": "9001",  # voice-named category should NOT be reused by auto-setup
                "warn_thresholds": {},
            }
            res = await auto_setup_ticket_channel(guild, panel_channel, bot_user_id=111)

        self.assertTrue(res["success"])
        guild.create_role.assert_awaited_once()
        guild.create_category.assert_awaited_once()
        guild.create_text_channel.assert_awaited_once()
        self.assertEqual(res["category_id"], "9002")
        self.assertEqual(res["support_role_id"], "7001")
        self.assertEqual(res["log_channel_id"], "8002")
        self.assertEqual(res["panel_channel_id"], "8001")

        # Saved complete settings into DB including warn_thresholds["tickets"]
        save_call = mock_db.update_guild_settings.call_args.args
        saved_fields = save_call[1]
        self.assertTrue(saved_fields["ticket_enabled"])
        self.assertEqual(saved_fields["ticket_category"], "9002")
        self.assertEqual(saved_fields["ticket_support_role"], "7001")
        self.assertEqual(saved_fields["ticket_log_channel"], "8002")
        self.assertEqual(saved_fields["warn_thresholds"]["tickets"]["ticket_panel_channel"], "8001")
        self.assertIsInstance(panel_channel.send.await_args.kwargs["view"], TicketPanel)

    async def test_prefix_ticket_channel_command_and_ticketpanel_alias_work(self):
        import discord
        from src.bot.cogs.tickets import TicketsCog

        bot = MagicMock()
        bot.user = MagicMock(id=111)
        cog = TicketsCog(bot)

        panel_ch = MagicMock(spec=discord.TextChannel)
        panel_ch.id = 8001
        panel_ch.mention = "<#8001>"

        ctx = MagicMock()
        ctx.guild = MagicMock(spec=discord.Guild)
        ctx.guild.id = 555
        ctx.channel = panel_ch
        ctx.invoked_subcommand = None
        ctx.interaction = None
        ctx.author = MagicMock(spec=discord.Member)
        ctx.author.guild_permissions = discord.Permissions(manage_channels=True)
        ctx.send = AsyncMock()

        auto_result = {
            "success": True,
            "panel_channel_id": "8001",
            "category_name": "Tickets",
            "support_role_name": "Ticket Support",
            "log_channel_id": "8002",
        }

        with patch("discord.ext.commands.TextChannelConverter.convert", new=AsyncMock(return_value=panel_ch)), patch(
            "src.bot.cogs.tickets.auto_setup_ticket_channel", new=AsyncMock(return_value=auto_result)
        ) as mock_auto:
            # `.ticket <#8001>`
            await cog.ticket_group.callback(cog, ctx, target="<#8001>")
            mock_auto.assert_awaited_once()

        # Verify aliases/commands exist on cog
        self.assertIn("auto", cog.ticket_setup.aliases)
        self.assertIn("channel", cog.ticket_setup.aliases)
        self.assertTrue(hasattr(cog, "ticketpanel_command"))


class TestCustomRolesPickerFixes(unittest.IsolatedAsyncioTestCase):
    async def test_rr_group_sends_embed_help_when_no_subcommand(self):
        from src.bot.cogs.reaction_roles import ReactionRolesCog

        cog = ReactionRolesCog(MagicMock())
        ctx = MagicMock()
        ctx.invoked_subcommand = None
        ctx.send = AsyncMock()

        await cog.rr_group.callback(cog, ctx)
        ctx.send.assert_awaited_once()
        self.assertIn("embed", ctx.send.await_args.kwargs)

    async def test_cog_load_restores_classic_reaction_roles_from_db(self):
        from src.bot.cogs.reaction_roles import ReactionRolesCog

        cog = ReactionRolesCog(MagicMock())
        rows = [
            {"guild_id": "1", "message_id": "1001", "channel_id": "2001", "emoji": "🔥", "role_id": "3001"},
            {"guild_id": "1", "message_id": "1002", "channel_id": "2001", "emoji": 'BUTTON:{"role_id":"3002"}', "role_id": "3002"},
        ]
        with patch("src.bot.cogs.reaction_roles.db_client") as mock_db:
            mock_db.table.return_value.select.return_value.execute.return_value = MagicMock(data=rows)
            await cog.cog_load()

        self.assertEqual(cog.rr_data.get(1001), {"🔥": 3001})
        self.assertNotIn(1002, cog.rr_data)

    async def test_on_interaction_supports_indexed_selfrole_button_and_select_picker(self):
        import discord
        from src.bot.cogs.reaction_roles import ReactionRolesCog

        cog = ReactionRolesCog(MagicMock())

        guild = MagicMock(spec=discord.Guild)
        role_a = MagicMock(spec=discord.Role)
        role_a.id = 111
        role_a.name = "VIP"
        role_b = MagicMock(spec=discord.Role)
        role_b.id = 222
        role_b.name = "Gamer"

        bot_top = MagicMock(spec=discord.Role)
        bot_top.__ge__ = lambda self, other: False
        role_a.__ge__ = lambda self, other: False
        role_b.__ge__ = lambda self, other: False

        guild.me = MagicMock(spec=discord.Member)
        guild.me.top_role = bot_top
        guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        guild.get_role.side_effect = lambda rid: {111: role_a, 222: role_b}.get(rid)

        member = MagicMock(spec=discord.Member)
        member.roles = [role_a]
        member.add_roles = AsyncMock()
        member.remove_roles = AsyncMock()

        # 1. Indexed button interaction: selfrole:toggle:111:0 should remove role_a
        btn_inter = MagicMock(spec=discord.Interaction)
        btn_inter.type = discord.InteractionType.component
        btn_inter.data = {"custom_id": "selfrole:toggle:111:0"}
        btn_inter.guild = guild
        btn_inter.user = member
        btn_inter.response = MagicMock()
        btn_inter.response.defer = AsyncMock()
        btn_inter.followup = MagicMock()
        btn_inter.followup.send = AsyncMock()

        await cog.on_interaction(btn_inter)
        member.remove_roles.assert_awaited_once_with(role_a, reason="Self role removal via button click")

        # 2. Select menu picker interaction: select role_b (222), unselect role_a (111)
        member.add_roles.reset_mock()
        member.remove_roles.reset_mock()
        opt_a = MagicMock()
        opt_a.value = "111"
        opt_b = MagicMock()
        opt_b.value = "222"
        select_comp = MagicMock()
        select_comp.custom_id = "selfrole_select:sync:menu1"
        select_comp.options = [opt_a, opt_b]
        action_row = MagicMock()
        action_row.children = [select_comp]
        msg = MagicMock()
        msg.components = [action_row]

        sel_inter = MagicMock(spec=discord.Interaction)
        sel_inter.type = discord.InteractionType.component
        sel_inter.data = {"custom_id": "selfrole_select:sync:menu1", "values": ["222"]}
        sel_inter.message = msg
        sel_inter.guild = guild
        sel_inter.user = member
        sel_inter.response = MagicMock()
        sel_inter.response.defer = AsyncMock()
        sel_inter.followup = MagicMock()
        sel_inter.followup.send = AsyncMock()

        await cog.on_interaction(sel_inter)
        member.add_roles.assert_awaited_once_with(role_b, reason="Self role picker selection")
        member.remove_roles.assert_awaited_once_with(role_a, reason="Self role picker deselection")


class TestSettingsAndWebEndpoints(unittest.TestCase):
    def test_ticket_panel_unpack_both_db_modules(self):
        from src.db.client import _unpack_settings

        if str(REPO_ROOT / "kserver") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "kserver"))
        import db as kserver_db

        raw = {
            "guild_id": "123",
            "ticket_enabled": True,
            "warn_thresholds": {"tickets": {"ticket_panel_channel": "999888"}},
        }
        res_main = _unpack_settings(dict(raw))
        res_ks = kserver_db.unpack_settings(dict(raw))
        self.assertEqual(res_main.get("ticket_panel_channel"), "999888")
        self.assertEqual(res_ks.get("ticket_panel_channel"), "999888")

    def test_kserver_ticket_settings_save_packs_and_deploys_panel(self):
        if str(REPO_ROOT / "kserver") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "kserver"))
        import app as kserver_app

        mock_gs_table = MagicMock()
        mock_gs_table.select.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[{"guild_id": "123", "warn_thresholds": {}, "ticket_enabled": True}]
        )
        mock_gs_table.update.return_value.eq.return_value.execute.return_value = MagicMock(data=[{"guild_id": "123"}])

        saved_unpack = {
            "guild_id": "123",
            "ticket_enabled": True,
            "ticket_panel_channel": "999888",
            "ticket_support_role": "555",
            "ticket_panel_message": "Press Open Ticket!",
        }

        with kserver_app.app.test_client() as client, patch.object(
            kserver_app, "_require_guild_access", return_value=None
        ), patch.object(kserver_app.db, "table", return_value=mock_gs_table), patch.object(
            kserver_app.db, "get_guild_settings", return_value=saved_unpack
        ), patch.object(
            kserver_app, "_deploy_ticket_panel_rest", return_value={"message_id": "888", "channel_name": "support"}
        ) as mock_deploy:
            resp = client.patch(
                "/api/guild/123/settings",
                json={
                    "category": "tickets",
                    "ticket_enabled": True,
                    "ticket_panel_channel": "999888",
                    "ticket_category": "777",
                    "ticket_support_role": "555",
                    "ticket_limit": 2,
                },
            )

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertTrue(body["ticket_panel_deployed"])
        self.assertIn("Locked #support", body["message"])
        mock_deploy.assert_called_once()
        update_payload = mock_gs_table.update.call_args.args[0]
        self.assertEqual(update_payload["warn_thresholds"]["tickets"]["ticket_panel_channel"], "999888")
        self.assertNotIn("ticket_panel_channel", update_payload)

    def test_flask_ticket_settings_save_packs_and_deploys_panel(self):
        from src.web import flask_app

        mock_gs_table = MagicMock()
        mock_gs_table.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[{"warn_thresholds": {}}])

        fake_guild = MagicMock()
        fake_bot = MagicMock()
        fake_bot.is_ready.return_value = True
        fake_bot.loop = MagicMock()
        fake_bot.loop.is_running.return_value = True
        fake_bot.user = MagicMock(id=111)
        fake_bot.get_guild.return_value = fake_guild

        fake_future = MagicMock()
        fake_future.result.return_value = {
            "success": True,
            "channel_id": "999888",
            "channel_name": "support-desk",
            "message_id": "444",
        }

        saved_unpack = {
            "guild_id": "123",
            "ticket_enabled": True,
            "ticket_panel_channel": "999888",
        }

        def close_coro(coro, loop):
            coro.close()
            return fake_future

        with flask_app.app.test_client() as client, patch.object(
            flask_app, "_require_guild_access", return_value=None
        ), patch.object(flask_app, "db_client") as mock_db, patch(
            "src.bot.engine.bot", fake_bot
        ), patch(
            "asyncio.run_coroutine_threadsafe", side_effect=close_coro
        ):
            mock_db.table.return_value = mock_gs_table
            mock_db.get_guild_settings.return_value = saved_unpack
            resp = client.patch(
                "/api/guild/123/settings",
                json={
                    "category": "tickets",
                    "ticket_enabled": True,
                    "ticket_panel_channel": "999888",
                    "ticket_limit": 3,
                },
            )

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["ticket_panel_deployed"])
        self.assertIn("Locked #support-desk", body["message"])
        update_args = mock_db.update_guild_settings.call_args.args
        self.assertEqual(update_args[1]["warn_thresholds"]["tickets"]["ticket_panel_channel"], "999888")
        self.assertNotIn("ticket_panel_channel", update_args[1])

    def test_kserver_send_embed_roles_supports_select_and_link_without_null_role_id(self):
        if str(REPO_ROOT / "kserver") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "kserver"))
        import app as kserver_app

        inserted_rows = []
        mock_table = MagicMock()
        mock_table.insert.side_effect = lambda row: inserted_rows.append(row) or MagicMock(execute=lambda: MagicMock(data=[row]))

        with kserver_app.app.test_client() as client, patch.object(
            kserver_app, "_require_guild_access", return_value=None
        ), patch.object(kserver_app.db, "table", return_value=mock_table), patch.object(
            kserver_app.discord_rest, "send_message", return_value={"id": "777666"}
        ) as mock_send:
            # 1) Select menu role picker + emoji sanitization
            resp = client.post(
                "/api/guild/123/send-embed-roles",
                json={
                    "channel_id": "456",
                    "embed_data": {"title": "Pick Roles", "description": "Choose below"},
                    "picker_type": "select",
                    "select_placeholder": "Pick your custom roles",
                    "buttons": [
                        {"label": "VIP", "emoji": "◈", "role_id": "111", "mode": "sync"},
                        {"label": "Gamer", "emoji": "🎮", "role_id": "222", "mode": "sync"},
                    ],
                },
            )
            self.assertEqual(resp.status_code, 200)
            sent_components = mock_send.call_args.kwargs["components"]
            self.assertEqual(sent_components[0]["components"][0]["type"], 3)
            self.assertEqual(len(inserted_rows), 2)

            # 2) Duplicate role buttons + link button must not duplicate custom_id or insert null role_id
            inserted_rows.clear()
            resp2 = client.post(
                "/api/guild/123/send-embed-roles",
                json={
                    "channel_id": "456",
                    "embed_data": {"title": "Buttons"},
                    "picker_type": "buttons",
                    "buttons": [
                        {"style": "primary", "label": "R1", "role_id": "111", "mode": "toggle", "emoji": "◈"},
                        {"style": "secondary", "label": "R1 Copy", "role_id": "111", "mode": "toggle"},
                        {"style": "link", "label": "Website", "url": "https://example.com"},
                    ],
                },
            )
            self.assertEqual(resp2.status_code, 200)
            row_btns = mock_send.call_args.kwargs["components"][0]["components"]
            custom_ids = [c["custom_id"] for c in row_btns if "custom_id" in c]
            self.assertEqual(len(custom_ids), len(set(custom_ids)))
            self.assertNotIn("emoji", row_btns[0])  # Invalid '◈' stripped safely
            # Link button has no role_id, so only 2 role rows inserted (not null role_id!)
            self.assertTrue(all(r.get("role_id") for r in inserted_rows))
            self.assertEqual(len(inserted_rows), 2)

    def test_server_html_has_ticket_panel_and_role_picker_controls(self):
        html = (REPO_ROOT / "templates" / "server.html").read_text(encoding="utf-8")
        self.assertIn('id="ticket_panel_channel"', html)
        self.assertIn('id="ticket_panel_message"', html)
        self.assertIn('id="ticket_limit"', html)
        self.assertIn('id="self_roles_picker_type"', html)
        self.assertIn('populateSelfRolesDropdowns', html)
        self.assertNotIn('placeholder="e.g. ◈"', html)


if __name__ == "__main__":
    unittest.main()

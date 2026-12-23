import struct
import unittest
from unittest.mock import AsyncMock, MagicMock

import discord.gateway as dg
import discord.voice_state as vs


class TestDaveVoiceFix(unittest.IsolatedAsyncioTestCase):
    def _make_fake_ws_and_state(self, *, proto_ver: int = 1):
        dave_session = MagicMock()
        dave_session.ready = True
        dave_session.can_encrypt = True
        dave_session.process_commit.return_value = True

        state = vs.VoiceConnectionState.__new__(vs.VoiceConnectionState)
        state.dave_session = dave_session
        state.dave_protocol_version = proto_ver
        state.dave_pending_transitions = {}
        state.dave_downgraded = False

        ws = dg.DiscordVoiceWebSocket.__new__(dg.DiscordVoiceWebSocket)
        ws._connection = state
        ws.seq_ack = 0
        ws._hook = AsyncMock()
        ws.send_transition_ready = AsyncMock()
        ws.send_as_json = AsyncMock()
        return ws, state, dave_session

    async def test_patch_calls_prepare_and_execute_transition_for_welcome_commit_and_prepare_op(self):
        from src.bot.voice_dave_fix import apply_dave_voice_patch

        apply_dave_voice_patch()
        apply_dave_voice_patch()  # Idempotent

        ws, state, dave = self._make_fake_ws_and_state(proto_ver=1)

        # 1. MLS_WELCOME with transition_id = 5
        call_order = []
        dave.prepare_transition.side_effect = lambda tid, ver: call_order.append(("prepare", tid, ver))
        ws.send_transition_ready = AsyncMock(side_effect=lambda tid: call_order.append(("ready", tid)))
        dave.execute_transition.side_effect = lambda tid: call_order.append(("execute", tid)) or True

        welcome_pkt = struct.pack(">HBH", 1, dg.DiscordVoiceWebSocket.MLS_WELCOME, 5) + b"welcome_bytes"
        await ws.received_binary_message(welcome_pkt)
        dave.process_welcome.assert_called_once_with(b"welcome_bytes")
        self.assertEqual(call_order, [("prepare", 5, 1), ("ready", 5)])
        self.assertEqual(state.dave_pending_transitions[5], 1)

        # Execute transition 5
        await state._execute_transition(5)
        self.assertIn(("execute", 5), call_order)

        # 2. MLS_ANNOUNCE_COMMIT_TRANSITION with transition_id = 7
        call_order.clear()
        commit_pkt = struct.pack(">HBH", 2, dg.DiscordVoiceWebSocket.MLS_ANNOUNCE_COMMIT_TRANSITION, 7) + b"commit_bytes"
        await ws.received_binary_message(commit_pkt)
        dave.process_commit.assert_called_once_with(b"commit_bytes")
        self.assertEqual(call_order, [("prepare", 7, 1), ("ready", 7)])

        # 3. transition_id == 0 applies immediately without send_transition_ready
        call_order.clear()
        immediate_pkt = struct.pack(">HBH", 3, dg.DiscordVoiceWebSocket.MLS_WELCOME, 0) + b"welcome_now"
        await ws.received_binary_message(immediate_pkt)
        self.assertEqual(call_order, [("prepare", 0, 1), ("execute", 0)])

        # 4. JSON DAVE_PREPARE_TRANSITION (op=21) prepares session before sending ready
        call_order.clear()
        await ws.received_message(
            {
                "op": dg.DiscordVoiceWebSocket.DAVE_PREPARE_TRANSITION,
                "d": {"transition_id": 9, "protocol_version": 1},
            }
        )
        self.assertEqual(call_order, [("prepare", 9, 1), ("ready", 9)])

    async def test_wait_for_dave_ready_waits_for_can_encrypt(self):
        import asyncio
        from src.bot.cogs.music import _wait_for_dave_ready

        conn = MagicMock()
        conn.dave_protocol_version = 1
        conn.can_encrypt = False
        vc = MagicMock()
        vc._connection = conn

        async def enable_soon():
            await asyncio.sleep(0.08)
            conn.can_encrypt = True

        task = asyncio.create_task(enable_soon())
        await _wait_for_dave_ready(vc, timeout=1.0)
        await task
        self.assertTrue(conn.can_encrypt)


if __name__ == "__main__":
    unittest.main()

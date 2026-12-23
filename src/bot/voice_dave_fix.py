"""Runtime compatibility patch for discord.py 2.7.x DAVE transitions with davey 0.2+."""

import logging
import struct
from typing import Any, Dict

import discord.gateway as dg
import discord.voice_state as vs

logger = logging.getLogger("kaizo_bot.dave_fix")

_PATCHED_ATTR = "_kaizo_dave_patched"


def _prepare_if_supported(dave_session: Any, transition_id: int, protocol_version: int) -> None:
    prepare_fn = getattr(dave_session, "prepare_transition", None)
    if callable(prepare_fn):
        prepare_fn(transition_id, protocol_version)


def _execute_if_supported(dave_session: Any, transition_id: int) -> None:
    execute_fn = getattr(dave_session, "execute_transition", None)
    if callable(execute_fn):
        execute_fn(transition_id)


def apply_dave_voice_patch() -> bool:
    """Apply idempotent DAVE prepare/execute transition hooks to discord.py voice classes."""
    if getattr(vs.VoiceConnectionState, _PATCHED_ATTR, False):
        return False

    orig_execute_transition = vs.VoiceConnectionState._execute_transition
    orig_received_message = dg.DiscordVoiceWebSocket.received_message
    orig_received_binary_message = dg.DiscordVoiceWebSocket.received_binary_message

    async def patched_execute_transition(self: vs.VoiceConnectionState, transition_id: int) -> None:
        had_pending = transition_id in self.dave_pending_transitions
        await orig_execute_transition(self, transition_id)
        if had_pending and self.dave_session is not None:
            _execute_if_supported(self.dave_session, transition_id)

    async def patched_received_message(self: dg.DiscordVoiceWebSocket, msg: Dict[str, Any]) -> None:
        op = msg.get("op")
        state = getattr(self, "_connection", None)
        if op == self.DAVE_PREPARE_TRANSITION and state is not None and state.dave_session is not None:
            self.seq_ack = msg.get("seq", self.seq_ack)
            data = msg["d"]
            transition_id = data["transition_id"]
            protocol_version = data["protocol_version"]
            state.dave_pending_transitions[transition_id] = protocol_version
            if protocol_version == 0:
                state.dave_session.set_passthrough_mode(True, 120)
            _prepare_if_supported(state.dave_session, transition_id, protocol_version)
            if transition_id == 0:
                await state._execute_transition(transition_id)
            else:
                await self.send_transition_ready(transition_id)
            await self._hook(self, msg)
            return

        await orig_received_message(self, msg)

    async def patched_received_binary_message(self: dg.DiscordVoiceWebSocket, msg: bytes) -> None:
        op = msg[2] if len(msg) > 2 else None
        state = getattr(self, "_connection", None)
        if state is not None and state.dave_session is not None and op in (
            self.MLS_ANNOUNCE_COMMIT_TRANSITION,
            self.MLS_WELCOME,
        ):
            self.seq_ack = struct.unpack_from(">H", msg, 0)[0]
            transition_id = struct.unpack_from(">H", msg, 3)[0]
            try:
                if op == self.MLS_ANNOUNCE_COMMIT_TRANSITION:
                    should_prepare = state.dave_session.process_commit(msg[5:])
                else:
                    should_prepare = True
                    state.dave_session.process_welcome(msg[5:])

                if should_prepare is not False:
                    _prepare_if_supported(state.dave_session, transition_id, state.dave_protocol_version)

                if transition_id != 0:
                    state.dave_pending_transitions[transition_id] = state.dave_protocol_version
                    await self.send_transition_ready(transition_id)
                elif should_prepare is not False:
                    _execute_if_supported(state.dave_session, 0)
            except Exception:
                await state._recover_from_invalid_commit(transition_id)
            return

        await orig_received_binary_message(self, msg)

    def patched_can_encrypt(self: vs.VoiceConnectionState) -> bool:
        return bool(
            self.dave_protocol_version != 0
            and self.dave_session is not None
            and self.dave_session.ready
            and getattr(self.dave_session, "can_encrypt", True)
        )

    vs.VoiceConnectionState._execute_transition = patched_execute_transition  # type: ignore[method-assign]
    vs.VoiceConnectionState.can_encrypt = property(patched_can_encrypt)  # type: ignore[assignment]
    dg.DiscordVoiceWebSocket.received_message = patched_received_message  # type: ignore[method-assign]
    dg.DiscordVoiceWebSocket.received_binary_message = patched_received_binary_message  # type: ignore[method-assign]
    setattr(vs.VoiceConnectionState, _PATCHED_ATTR, True)
    logger.debug("Applied DAVE voice transition compatibility patch.")
    return True

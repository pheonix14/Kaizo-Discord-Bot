"""Shared helpers for safely acknowledging Discord hybrid/slash interactions."""

import discord
from discord.ext import commands


async def defer_if_needed(ctx: commands.Context, *, ephemeral: bool = False) -> None:
    """Defer an interaction-backed context only if it has not yet been acknowledged."""
    interaction = getattr(ctx, "interaction", None)
    if not isinstance(interaction, discord.Interaction):
        return

    response = getattr(interaction, "response", None)
    is_done = getattr(response, "is_done", None)
    if callable(is_done) and is_done() is True:
        return

    try:
        await ctx.defer(ephemeral=ephemeral)
    except (discord.InteractionResponded, discord.HTTPException):
        pass

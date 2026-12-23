import inspect
import discord


async def set_bot_activity(
    bot,
    text: str,
    activity_type: discord.ActivityType = discord.ActivityType.playing,
) -> None:
    """Update bot activity if `bot` provides `set_activity_status`."""
    fn = getattr(bot, "set_activity_status", None)
    if not callable(fn):
        return
    res = fn(text, activity_type)
    if inspect.isawaitable(res):
        await res


async def refresh_bot_status(bot) -> None:
    """Restore bot presence via `refresh_status` when supported by `bot`."""
    fn = getattr(bot, "refresh_status", None)
    if not callable(fn):
        return
    res = fn()
    if inspect.isawaitable(res):
        await res

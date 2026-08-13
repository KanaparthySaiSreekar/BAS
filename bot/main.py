"""Bot wiring. Polling for development, webhook for production.

They are mutually exclusive: Telegram will not deliver updates by webhook while
long polling is open, so `TELEGRAM_MODE` picks exactly one.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from core.config import settings
from core.logging import get_logger, setup_logging

log = get_logger(__name__)

COMMANDS = [
    BotCommand(command="new", description="Create a ticket alert"),
    BotCommand(command="myalerts", description="View, pause or delete alerts"),
    BotCommand(command="help", description="How it works"),
    BotCommand(command="deleteme", description="Erase all my data"),
]


def build_bot() -> Bot:
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode="HTML"),
    )


def build_dispatcher() -> Dispatcher:
    from bot import handlers, wizard

    dispatcher = Dispatcher(storage=MemoryStorage())
    # Commands first: /new must interrupt a half-finished wizard.
    dispatcher.include_router(handlers.router)
    dispatcher.include_router(wizard.router)
    return dispatcher


async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands(COMMANDS)


async def run_polling() -> None:
    """Development mode."""
    setup_logging()
    bot = build_bot()
    dispatcher = build_dispatcher()
    await bot.delete_webhook(drop_pending_updates=False)
    await set_commands(bot)
    log.info("bot polling started")
    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()


async def setup_webhook(bot: Bot) -> None:
    """Production mode: point Telegram at the tunnel."""
    if not settings.public_base_url:
        raise RuntimeError("PUBLIC_BASE_URL is required for webhook mode")
    await bot.set_webhook(
        url=settings.webhook_url,
        secret_token=settings.telegram_webhook_secret or None,
        drop_pending_updates=False,
    )
    await set_commands(bot)
    log.info("webhook registered at %s", settings.webhook_url)


if __name__ == "__main__":
    asyncio.run(run_polling())

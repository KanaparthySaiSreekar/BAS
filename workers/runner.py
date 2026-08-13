"""The worker loop: schedule -> scrape -> match -> notify.

Run it as its own container (`python -m workers.runner`), or let the API host
it in-process on a single-box homelab via `RUN_WORKERS_IN_API=true`.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from core.config import settings
from core.db import session_scope
from core.logging import get_logger, setup_logging
from core.tz import now_ist
from models.catalog import Source
from scrapers.registry import close_providers, get_provider
from workers.catalog_sync import ensure_sources, sync_cities
from workers.ingest import ingest_target
from workers.matcher import create_notifications
from workers.notifier import TelegramSender, process_pending
from workers.scheduler import ScheduleBook, Target, build_targets, resolve_target

log = get_logger(__name__)

TICK_SECONDS = 10
CATALOG_SYNC_SECONDS = 6 * 60 * 60


async def scrape_once(target: Target) -> str:
    """Fetch one target and queue any notifications it produced."""
    provider = get_provider(target.source)
    async with session_scope() as session:
        resolved = await resolve_target(session, target)
        if resolved is None:
            return "error"
        movie, city = resolved
        source = await session.get(Source, movie.source_id)
        if source is None:  # pragma: no cover - the FK makes this unreachable
            return "error"

        result = await ingest_target(session, provider, source, city, movie, target.day)
        queued = 0
        if result.events:
            queued = await create_notifications(session, result.events)
        if queued:
            log.info(
                "%s: %d event(s) -> %d notification(s)", target.key(), len(result.events), queued
            )
        return result.status


async def scrape_due(book: ScheduleBook) -> int:
    async with session_scope() as session:
        targets = await build_targets(session)
    due = book.due(targets)
    if not due:
        return 0

    semaphore = asyncio.Semaphore(settings.scrape_concurrency)

    async def one(target: Target) -> None:
        async with semaphore:
            try:
                status = await scrape_once(target)
            except Exception as exc:  # noqa: BLE001 - a bad target must not kill the loop
                log.exception("scrape failed for %s: %s", target.key(), exc)
                status = "error"
            book.record(target, status=status)

    await asyncio.gather(*(one(t) for t in due))
    return len(due)


async def notify_due(bot: Any | None) -> int:
    if bot is None:
        return 0
    sender = TelegramSender(bot)
    async with session_scope() as session:
        return await process_pending(session, sender)


async def sync_catalog() -> None:
    async with session_scope() as session:
        sources = await ensure_sources(session)
        bms = sources.get("bms")
        if bms is not None and bms.enabled:
            await sync_cities(session, get_provider("bms"), bms)
    log.info("catalog sync complete")


async def worker_loop(bot: Any | None = None, *, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    book = ScheduleBook()
    last_catalog_sync = 0.0

    log.info("worker loop starting (tick=%ss)", TICK_SECONDS)
    while not stop.is_set():
        started = asyncio.get_running_loop().time()
        try:
            if started - last_catalog_sync > CATALOG_SYNC_SECONDS:
                await sync_catalog()
                last_catalog_sync = started
            scraped = await scrape_due(book)
            sent = await notify_due(bot)
            if scraped or sent:
                log.info("tick %s: %d scraped, %d notified", now_ist().isoformat(), scraped, sent)
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything
            log.exception("worker tick failed: %s", exc)

        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=TICK_SECONDS)


async def main() -> None:
    setup_logging()
    bot = None
    if settings.telegram_bot_token:
        from aiogram import Bot

        bot = Bot(token=settings.telegram_bot_token)
    try:
        await worker_loop(bot)
    finally:
        await close_providers()
        if bot is not None:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())

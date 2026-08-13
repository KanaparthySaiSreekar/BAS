"""FastAPI application: dashboard API, Telegram webhook, health.

On a single-box homelab you can set `RUN_WORKERS_IN_API=true` and let this
process host the scheduler too; otherwise run `python -m workers.runner`
alongside it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.routers import admin, alerts, catalog, telegram
from app.schemas import HealthOut
from core.config import settings
from core.db import dispose_engine, get_session, session_scope
from core.logging import get_logger, setup_logging
from workers.catalog_sync import ensure_sources, seed_bms_cities

log = get_logger(__name__)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logging()
    app.state.bot = None
    app.state.dispatcher = None
    app.state.worker_task = None
    app.state.worker_stop = asyncio.Event()

    async with session_scope() as session:
        await ensure_sources(session)
        await seed_bms_cities(session)

    if settings.telegram_bot_token:
        from bot.main import build_bot, build_dispatcher, setup_webhook

        app.state.bot = build_bot()
        app.state.dispatcher = build_dispatcher()
        if settings.telegram_mode == "webhook":
            await setup_webhook(app.state.bot)
        else:
            log.info("TELEGRAM_MODE=%s: not registering a webhook", settings.telegram_mode)

    if settings.run_workers_in_api:
        from workers.runner import worker_loop

        app.state.worker_task = asyncio.create_task(
            worker_loop(app.state.bot, stop=app.state.worker_stop)
        )
        log.info("worker loop running inside the API process")

    try:
        yield
    finally:
        app.state.worker_stop.set()
        if app.state.worker_task is not None:
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(app.state.worker_task, timeout=15)
        if app.state.bot is not None:
            await app.state.bot.session.close()
        from scrapers.registry import close_providers

        await close_providers()
        await dispose_engine()


app = FastAPI(
    title="ShowTing",
    description=(
        "Self-hosted movie-ticket alerts for BookMyShow. Unofficial and "
        "unaffiliated; reads publicly visible showtimes and links to the "
        "provider's own booking page."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(catalog.router)
app.include_router(alerts.router)
app.include_router(admin.router)
app.include_router(telegram.router)


@app.get("/healthz", response_model=HealthOut, tags=["ops"])
async def healthz(session: AsyncSession = Depends(get_session)) -> HealthOut:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - health must report, not raise
        log.error("health check failed: %s", exc)
        return HealthOut(status="degraded", database="down")
    return HealthOut(status="ok", database="up")

"""The worker loop, wired end to end: alert in, Telegram message out."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from models.alerts import DEFAULT_EVENT_TYPES, Alert, Notification
from models.shows import ScrapeRun
from scrapers.registry import register_provider
from tests.conftest import FakeProvider
from workers import runner
from workers.notifier import process_pending
from workers.scheduler import ScheduleBook


@pytest.fixture
def single_session(session, monkeypatch):
    """Make `session_scope()` hand the workers the test's own session.

    The runner opens its own scopes; pointing them at the in-memory session
    lets the whole loop be exercised without a live database.

    Concurrency is pinned to 1 for the same reason: in production every
    target gets its own session, so parallel scrapes never share one. Here
    they would, and an AsyncSession is not safe to use concurrently.
    """
    import contextlib

    from core.config import settings

    monkeypatch.setattr(settings, "scrape_concurrency", 1)

    @contextlib.asynccontextmanager
    async def scope():
        yield session

    for module in (runner, __import__("workers.matcher", fromlist=["x"])):
        if hasattr(module, "session_scope"):
            monkeypatch.setattr(module, "session_scope", scope)
    return session


async def test_full_loop_from_alert_to_message(
    single_session, source, city, movie, user, fixture_result, monkeypatch
):
    session = single_session
    session.add(
        Alert(
            user_id=user.id,
            city_id=city.id,
            movie_id=movie.id,
            alert_types=list(DEFAULT_EVENT_TYPES),
            status="active",
            date_from=None,
            date_to=None,
        )
    )
    await session.flush()

    provider = FakeProvider(fixture_result)
    register_provider(provider)

    book = ScheduleBook()
    scraped = await runner.scrape_due(book)

    # One target per date in the horizon, all sharing the single alert.
    assert scraped >= 1
    assert len(provider.calls) == scraped

    notifications = (await session.execute(select(Notification))).scalars().all()
    assert notifications, "the loop should have queued at least one notification"
    assert {n.status for n in notifications} == {"pending"}

    sent: list[tuple[int, str]] = []

    async def sender(chat_id: int, text: str) -> str:
        sent.append((chat_id, text))
        return "msg1"

    delivered = await process_pending(session, sender)

    assert delivered == len(notifications)
    assert all(chat_id == user.telegram_id for chat_id, _ in sent)
    assert "Dhurandhar" in sent[0][1]


async def test_every_scrape_is_recorded_for_observability(
    single_session, source, city, movie, user, fixture_result
):
    session = single_session
    session.add(
        Alert(
            user_id=user.id,
            city_id=city.id,
            movie_id=movie.id,
            alert_types=list(DEFAULT_EVENT_TYPES),
            status="active",
        )
    )
    await session.flush()
    register_provider(FakeProvider(fixture_result))

    await runner.scrape_due(ScheduleBook())

    runs = (await session.execute(select(ScrapeRun))).scalars().all()
    assert runs
    assert all(run.finished_at is not None for run in runs)
    assert all(run.status in ("ok", "empty") for run in runs)


async def test_second_pass_scrapes_nothing_new(
    single_session, source, city, movie, user, fixture_result
):
    """Targets respect their interval, so a tight loop does not hammer BMS."""
    session = single_session
    session.add(
        Alert(
            user_id=user.id,
            city_id=city.id,
            movie_id=movie.id,
            alert_types=list(DEFAULT_EVENT_TYPES),
            status="active",
        )
    )
    await session.flush()
    provider = FakeProvider(fixture_result)
    register_provider(provider)

    book = ScheduleBook()
    first = await runner.scrape_due(book)
    calls_after_first = len(provider.calls)
    second = await runner.scrape_due(book)

    assert first > 0
    assert second == 0
    assert len(provider.calls) == calls_after_first


async def test_horizon_bounds_the_target_count(
    single_session, source, city, movie, user, fixture_result, monkeypatch, today
):
    from core.config import settings

    monkeypatch.setattr(settings, "scrape_horizon_days", 2)
    session = single_session
    session.add(
        Alert(
            user_id=user.id,
            city_id=city.id,
            movie_id=movie.id,
            alert_types=list(DEFAULT_EVENT_TYPES),
            status="active",
            date_from=today,
            date_to=today + timedelta(days=30),
        )
    )
    await session.flush()
    provider = FakeProvider(fixture_result)
    register_provider(provider)

    await runner.scrape_due(ScheduleBook())

    # today + 2 days, not 31 - an open-ended rule cannot melt the scraper.
    assert len(provider.calls) == 3

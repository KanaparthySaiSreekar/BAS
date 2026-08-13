"""Target derivation and adaptive polling cadence."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from core.config import settings
from core.tz import IST, now_ist
from models.alerts import DEFAULT_EVENT_TYPES, STATUS_PAUSED, Alert, User
from workers.scheduler import (
    ScheduleBook,
    Target,
    build_targets,
    expand_alert_dates,
    in_drop_window,
    next_interval,
)


def at(hour: int, minute: int = 0, *, day_offset: int = 0) -> datetime:
    base = now_ist().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return base + timedelta(days=day_offset)


async def add_alert(session, user, city, movie, **overrides) -> Alert:
    overrides.setdefault("alert_types", list(DEFAULT_EVENT_TYPES))
    overrides.setdefault("status", "active")
    alert = Alert(user_id=user.id, city_id=city.id, movie_id=movie.id, **overrides)
    session.add(alert)
    await session.flush()
    return alert


async def test_many_alerts_collapse_into_shared_targets(session, user, city, movie, today):
    """Fifty users watching the same film is one target per date, not fifty."""
    for index in range(50):
        watcher = User(telegram_id=700_000_000 + index)
        session.add(watcher)
        await session.flush()
        await add_alert(
            session, watcher, city, movie, date_from=today, date_to=today + timedelta(days=2)
        )

    targets = await build_targets(session, today=today)

    assert len(targets) == 3  # three dates, one movie, one city
    assert {t.movie_id for t in targets} == {movie.id}


async def test_paused_alerts_produce_no_targets(session, user, city, movie, today):
    await add_alert(session, user, city, movie, status=STATUS_PAUSED)

    assert await build_targets(session, today=today) == []


async def test_open_ended_alert_expands_to_horizon(session, user, city, movie, today):
    alert = await add_alert(session, user, city, movie, date_from=today, date_to=None)

    days = expand_alert_dates(alert, today=today, horizon_days=5)

    assert days[0] == today
    assert days[-1] == today + timedelta(days=5)
    assert len(days) == 6


async def test_past_dates_are_clamped_to_today(session, user, city, movie, today):
    alert = await add_alert(
        session,
        user,
        city,
        movie,
        date_from=today - timedelta(days=10),
        date_to=today + timedelta(days=1),
    )

    days = expand_alert_dates(alert, today=today)

    assert days == [today, today + timedelta(days=1)]


async def test_fully_past_alert_expands_to_nothing(session, user, city, movie, today):
    alert = await add_alert(
        session,
        user,
        city,
        movie,
        date_from=today - timedelta(days=10),
        date_to=today - timedelta(days=5),
    )

    assert expand_alert_dates(alert, today=today) == []


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (time(23, 50), True),
        (time(0, 15), True),
        (time(0, 45), False),
        (time(14, 0), False),
    ],
)
def test_drop_window_wraps_midnight(moment, expected):
    when = datetime.combine(now_ist().date(), moment, tzinfo=IST)
    assert in_drop_window(when) is expected


def test_interval_tightens_inside_the_drop_window(today):
    midnight = datetime.combine(today, time(0, 5), tzinfo=IST)
    afternoon = datetime.combine(today, time(15, 0), tzinfo=IST)

    hot = next_interval(today + timedelta(days=1), midnight)
    warm = next_interval(today + timedelta(days=1), afternoon)

    assert hot == settings.drop_window_interval_s
    assert warm < settings.scrape_default_interval_s  # tomorrow is still near
    assert hot < warm


def test_interval_relaxes_for_distant_dates(today):
    afternoon = datetime.combine(today, time(15, 0), tzinfo=IST)

    near = next_interval(today, afternoon)
    far = next_interval(today + timedelta(days=9), afternoon)

    assert near == 120.0
    assert far == float(settings.scrape_default_interval_s)


def test_interval_never_drops_below_the_floor(today):
    midnight = datetime.combine(today, time(0, 5), tzinfo=IST)
    assert next_interval(today, midnight) >= settings.scrape_min_interval_s


def test_new_targets_run_immediately_then_wait(today):
    book = ScheduleBook()
    target = Target(source="bms", movie_id=1, city_id=1, day=today)
    now = datetime.combine(today, time(15, 0), tzinfo=IST)

    assert book.due([target], now) == [target]

    book.record(target, status="ok", now=now)
    assert book.due([target], now) == []
    assert book.due([target], now + timedelta(seconds=121)) == [target]


def test_blocked_target_is_parked_for_a_long_time(today):
    book = ScheduleBook()
    target = Target(source="bms", movie_id=1, city_id=1, day=today)
    now = datetime.combine(today, time(15, 0), tzinfo=IST)
    book.due([target], now)

    book.record(target, status="blocked", now=now)

    state = book.states[target.key()]
    assert state.blocked_until is not None
    # Well past the ordinary interval - being told "no" is not a retry cue.
    assert book.due([target], now + timedelta(seconds=600)) == []
    assert book.due([target], now + timedelta(seconds=settings.scrape_block_backoff_s + 1))


def test_repeated_errors_back_off_exponentially(today):
    book = ScheduleBook()
    target = Target(source="bms", movie_id=1, city_id=1, day=today)
    now = datetime.combine(today, time(15, 0), tzinfo=IST)
    book.due([target], now)

    book.record(target, status="error", now=now)
    first = book.states[target.key()].next_run_at
    book.record(target, status="error", now=now)
    second = book.states[target.key()].next_run_at

    assert second > first


def test_book_forgets_targets_nobody_watches(today):
    book = ScheduleBook()
    target = Target(source="bms", movie_id=1, city_id=1, day=today)
    now = datetime.combine(today, time(15, 0), tzinfo=IST)
    book.due([target], now)
    assert book.states

    book.due([], now)  # the alert was deleted

    assert book.states == {}

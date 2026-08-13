"""Wildcard matching, fan-out, and the dedup guard."""

from __future__ import annotations

from datetime import time, timedelta

import pytest
from sqlalchemy import func, select

from core.tz import now_ist
from models.alerts import (
    DEFAULT_EVENT_TYPES,
    EVENT_BOOKING_OPEN,
    EVENT_FILLING_FAST,
    STATUS_PAUSED,
    Alert,
    Notification,
    User,
)
from models.shows import Show
from tests.conftest import FakeProvider
from workers.ingest import ShowEvent, ingest_target
from workers.matcher import alert_matches_show, create_notifications, find_matching_alerts


async def make_alert(session, user, city, movie, **overrides) -> Alert:
    overrides.setdefault("alert_types", list(DEFAULT_EVENT_TYPES))
    overrides.setdefault("status", "active")
    alert = Alert(user_id=user.id, city_id=city.id, movie_id=movie.id, **overrides)
    session.add(alert)
    await session.flush()
    return alert


@pytest.fixture
async def ingested(session, source, city, movie, fixture_result):
    """Three shows on tomorrow's date: 12:00 PM IMAX, 7:20 PM 2D, 11:30 PM 4DX."""
    await ingest_target(session, FakeProvider(fixture_result), source, city, movie, None)
    return (await session.execute(select(Show).order_by(Show.show_datetime))).scalars().all()


async def test_wildcard_alert_matches_every_show(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie)

    for show in ingested:
        assert alert_matches_show(alert, show, EVENT_BOOKING_OPEN) is True


async def test_theatre_filter_is_respected(session, user, city, movie, ingested):
    target = ingested[0]
    alert = await make_alert(session, user, city, movie, theatre_id=target.theatre_id)

    matched = [s for s in ingested if alert_matches_show(alert, s, EVENT_BOOKING_OPEN)]

    assert all(s.theatre_id == target.theatre_id for s in matched)
    assert len(matched) < len(ingested)


async def test_format_filter_is_case_insensitive(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie, format="imax 2d")

    matched = [s for s in ingested if alert_matches_show(alert, s, EVENT_BOOKING_OPEN)]

    assert [s.format for s in matched] == ["IMAX 2D"]


async def test_time_window_filters_shows(session, user, city, movie, ingested):
    alert = await make_alert(
        session, user, city, movie, time_from=time(18, 0), time_to=time(23, 0)
    )

    matched = [s for s in ingested if alert_matches_show(alert, s, EVENT_BOOKING_OPEN)]

    assert len(matched) == 1
    assert matched[0].show_datetime.hour == 19


async def test_time_window_wrapping_midnight_catches_late_shows(
    session, user, city, movie, ingested
):
    # The classic FDFS ask: "anything from 11pm to 2am".
    alert = await make_alert(
        session, user, city, movie, time_from=time(23, 0), time_to=time(2, 0)
    )

    matched = [s for s in ingested if alert_matches_show(alert, s, EVENT_BOOKING_OPEN)]

    assert [s.show_datetime.hour for s in matched] == [23]


async def test_event_type_not_subscribed_is_ignored(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie, alert_types=[EVENT_BOOKING_OPEN])

    assert alert_matches_show(alert, ingested[0], EVENT_BOOKING_OPEN) is True
    assert alert_matches_show(alert, ingested[0], EVENT_FILLING_FAST) is False


async def test_paused_alert_never_matches(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie, status=STATUS_PAUSED)

    assert alert_matches_show(alert, ingested[0], EVENT_BOOKING_OPEN) is False


async def test_date_range_bounds_are_inclusive(session, user, city, movie, ingested, today):
    show_day = ingested[0].show_datetime.date()
    inside = await make_alert(
        session, user, city, movie, date_from=show_day, date_to=show_day
    )
    before = await make_alert(
        session,
        user,
        city,
        movie,
        date_from=show_day + timedelta(days=1),
        date_to=show_day + timedelta(days=2),
    )

    assert alert_matches_show(inside, ingested[0], EVENT_BOOKING_OPEN) is True
    assert alert_matches_show(before, ingested[0], EVENT_BOOKING_OPEN) is False


async def test_open_ended_alert_is_clamped_to_horizon(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie, date_to=None)

    assert alert_matches_show(alert, ingested[0], EVENT_BOOKING_OPEN, horizon_days=30) is True
    # Horizon of zero days means "today only", and these shows are tomorrow.
    assert alert_matches_show(alert, ingested[0], EVENT_BOOKING_OPEN, horizon_days=0) is False


async def test_one_scrape_fans_out_to_many_users(
    session, city, movie, source, fixture_result
):
    """The core economic claim: N watchers, one fetch, N notifications."""
    users = []
    for index in range(25):
        watcher = User(telegram_id=900_000_000 + index, username=f"u{index}")
        session.add(watcher)
        await session.flush()
        await make_alert(session, watcher, city, movie)
        users.append(watcher)

    provider = FakeProvider(fixture_result)
    result = await ingest_target(session, provider, source, city, movie, None)
    queued = await create_notifications(session, result.events)

    # One provider call; 25 users x 3 shows worth of notifications.
    assert len(provider.calls) == 1
    assert queued == 25 * 3
    assert (await session.execute(select(func.count(Notification.id)))).scalar_one() == 75


async def test_duplicate_events_are_deduplicated(
    session, user, city, movie, source, fixture_result
):
    await make_alert(session, user, city, movie)
    provider = FakeProvider(fixture_result)
    result = await ingest_target(session, provider, source, city, movie, None)

    first = await create_notifications(session, result.events)
    # Replay the identical events - a show flickering out and back in.
    second = await create_notifications(session, result.events)

    assert first == 3
    assert second == 0
    assert (await session.execute(select(func.count(Notification.id)))).scalar_one() == 3


async def test_find_matching_alerts_uses_sql_prefilter(session, user, city, movie, ingested):
    mine = await make_alert(session, user, city, movie)
    # An alert for a different movie must never surface.
    other_movie_alert = await make_alert(session, user, city, movie)
    other_movie_alert.movie_id = movie.id + 999
    await session.flush()

    matched = await find_matching_alerts(session, ingested[0], EVENT_BOOKING_OPEN)

    assert [a.id for a in matched] == [mine.id]


async def test_past_show_never_matches(session, user, city, movie, ingested):
    alert = await make_alert(session, user, city, movie)
    show = ingested[0]
    show.show_datetime = now_ist() - timedelta(days=2)
    await session.flush()

    assert alert_matches_show(alert, show, EVENT_BOOKING_OPEN) is False


async def test_notification_payload_is_self_contained(
    session, user, city, movie, source, fixture_result
):
    await make_alert(session, user, city, movie)
    result = await ingest_target(
        session, FakeProvider(fixture_result), source, city, movie, None
    )
    await create_notifications(session, result.events)

    notification = (await session.execute(select(Notification).limit(1))).scalar_one()
    payload = notification.payload

    assert payload["movie"] == "Dhurandhar"
    assert payload["city"] == "Chennai"
    assert payload["theatre"]
    assert payload["booking_url"].startswith("https://in.bookmyshow.com/")
    assert payload["show_datetime"]


async def test_events_for_unmatched_movie_queue_nothing(
    session, user, city, movie, source, fixture_result
):
    # No alerts at all: scraping still works, nothing is queued.
    result = await ingest_target(
        session, FakeProvider(fixture_result), source, city, movie, None
    )
    assert result.events
    assert await create_notifications(session, result.events) == 0


async def test_show_event_dataclass_carries_transition(session, city, movie, ingested):
    event = ShowEvent(
        show_id=ingested[0].id,
        event_type=EVENT_FILLING_FAST,
        show=ingested[0],
        availability="filling_fast",
        previous_availability="available",
    )
    assert event.previous_availability == "available"

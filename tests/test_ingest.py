"""Snapshot + diff behaviour: the events that wake users."""

from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from core.tz import now_ist, to_ist
from models.alerts import (
    EVENT_BOOKING_OPEN,
    EVENT_FILLING_FAST,
    EVENT_NEW_SHOW,
    EVENT_SOLD_OUT_REOPENED,
)
from models.shows import AVAIL_AVAILABLE, AVAIL_SOLD_OUT, Show, ShowSnapshot
from scrapers.base import ShowtimesResult
from tests.conftest import FakeProvider
from workers.ingest import classify_availability_change, ingest_target


async def test_first_ingest_raises_booking_open(session, source, city, movie, fixture_result):
    provider = FakeProvider(fixture_result)

    result = await ingest_target(session, provider, source, city, movie, None)

    assert result.status == "ok"
    assert result.items_found == 3
    # Nothing existed for this date before, so every show is a booking-open.
    assert {e.event_type for e in result.events} == {EVENT_BOOKING_OPEN}
    assert len(result.events) == 3

    shows = (await session.execute(select(Show))).scalars().all()
    assert len(shows) == 3
    assert all(s.booking_url.startswith("https://in.bookmyshow.com/movies/chennai") for s in shows)


async def test_reingest_is_idempotent(session, source, city, movie, fixture_result):
    provider = FakeProvider(fixture_result)
    await ingest_target(session, provider, source, city, movie, None)

    # Same payload again: no new shows, no new events, no new snapshots.
    second = await ingest_target(session, provider, source, city, movie, None)

    assert second.events == []
    assert (await session.execute(select(func.count(Show.id)))).scalar_one() == 3
    assert (await session.execute(select(func.count(ShowSnapshot.id)))).scalar_one() == 3


async def test_extra_show_on_live_date_is_new_show(
    session, source, city, movie, fixture_result, bms_payload, today
):
    from scrapers.bms import parse_showtimes_payload
    from tests.conftest import payload_for_tomorrow

    provider = FakeProvider(fixture_result)
    await ingest_target(session, provider, source, city, movie, None)

    # A fourth screening appears at a venue that is already listed.
    payload = payload_for_tomorrow(copy.deepcopy(bms_payload), today)
    venue = payload["data"]["showtimeWidgets"][0]["data"][0]["data"][0]
    extra = copy.deepcopy(venue["showtimes"][0])
    extra["title"] = "10:15 PM"
    extra["additionalData"]["sessionId"] = "2001"
    venue["showtimes"].append(extra)
    provider.result = parse_showtimes_payload(payload, "ET00478890")

    result = await ingest_target(session, provider, source, city, movie, None)

    assert [e.event_type for e in result.events] == [EVENT_NEW_SHOW]


async def test_sold_out_show_reopening_raises_event(
    session, source, city, movie, fixture_result, bms_payload, today
):
    from scrapers.bms import parse_showtimes_payload
    from tests.conftest import payload_for_tomorrow

    provider = FakeProvider(fixture_result)
    await ingest_target(session, provider, source, city, movie, None)

    # The 4DX show was sold out; seats come back.
    payload = payload_for_tomorrow(copy.deepcopy(bms_payload), today)
    agsm = payload["data"]["showtimeWidgets"][0]["data"][0]["data"][1]
    agsm["showtimes"][1]["additionalData"]["categories"][0]["availStatus"] = "3"
    provider.result = parse_showtimes_payload(payload, "ET00478890")

    result = await ingest_target(session, provider, source, city, movie, None)

    assert [e.event_type for e in result.events] == [EVENT_SOLD_OUT_REOPENED]
    event = result.events[0]
    assert event.previous_availability == AVAIL_SOLD_OUT
    assert event.availability == AVAIL_AVAILABLE


async def test_snapshot_only_written_when_content_changes(
    session, source, city, movie, fixture_result, bms_payload, today
):
    from scrapers.bms import parse_showtimes_payload
    from tests.conftest import payload_for_tomorrow

    provider = FakeProvider(fixture_result)
    await ingest_target(session, provider, source, city, movie, None)
    baseline = (await session.execute(select(func.count(ShowSnapshot.id)))).scalar_one()

    payload = payload_for_tomorrow(copy.deepcopy(bms_payload), today)
    rakki = payload["data"]["showtimeWidgets"][0]["data"][0]["data"][0]
    rakki["showtimes"][0]["additionalData"]["categories"][0]["curPrice"] = "210.00"
    provider.result = parse_showtimes_payload(payload, "ET00478890")

    await ingest_target(session, provider, source, city, movie, None)

    after = (await session.execute(select(func.count(ShowSnapshot.id)))).scalar_one()
    assert after == baseline + 1  # only the show whose price moved


async def test_blocked_provider_is_reported_not_raised(session, source, city, movie):
    from scrapers.base import BlockedError

    class BlockedProvider(FakeProvider):
        async def get_showtimes(self, event_code, city, day=None):
            raise BlockedError("HTTP 403", 403)

    result = await ingest_target(
        session, BlockedProvider(ShowtimesResult(movie=None)), source, city, movie, None
    )

    assert result.status == "blocked"
    assert result.http_status == 403
    assert result.events == []


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        ("sold_out", "available", EVENT_SOLD_OUT_REOPENED),
        ("sold_out", "filling_fast", EVENT_SOLD_OUT_REOPENED),
        ("available", "filling_fast", EVENT_FILLING_FAST),
        ("available", "almost_full", EVENT_FILLING_FAST),
        ("available", "sold_out", None),
        ("available", "available", None),
        ("unknown", "available", None),
        ("filling_fast", "available", None),
    ],
)
def test_availability_transitions(previous, current, expected):
    assert classify_availability_change(previous, current) == expected


async def test_last_seen_at_advances_on_reingest(
    session, source, city, movie, fixture_result
):
    provider = FakeProvider(fixture_result)
    await ingest_target(session, provider, source, city, movie, None)
    show = (await session.execute(select(Show).limit(1))).scalar_one()
    show.last_seen_at = now_ist() - timedelta(hours=2)
    await session.flush()
    stale = to_ist(show.last_seen_at)

    await ingest_target(session, provider, source, city, movie, None)
    await session.refresh(show)

    # SQLite hands datetimes back naive, so normalise before comparing -
    # the same rule the matcher follows for stored show times.
    assert to_ist(show.last_seen_at) > stale

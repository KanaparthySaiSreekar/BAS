"""Delivery: rendering, dedup of send state, and unreachable users."""

from __future__ import annotations

import asyncio
import time as time_module

import pytest
from sqlalchemy import select

from core.ratelimit import PerKeyLimiter, TokenBucket
from models.alerts import (
    DEFAULT_EVENT_TYPES,
    EVENT_BOOKING_OPEN,
    EVENT_SOLD_OUT_REOPENED,
    STATUS_PAUSED,
    Alert,
    DeliveryLog,
    Notification,
)
from tests.conftest import FakeProvider
from workers.ingest import ingest_target
from workers.matcher import create_notifications
from workers.notifier import UserUnreachable, process_pending


@pytest.fixture
async def queued(session, user, city, movie, source, fixture_result):
    alert = Alert(
        user_id=user.id,
        city_id=city.id,
        movie_id=movie.id,
        alert_types=list(DEFAULT_EVENT_TYPES),
        status="active",
    )
    session.add(alert)
    await session.flush()
    result = await ingest_target(
        session, FakeProvider(fixture_result), source, city, movie, None
    )
    await create_notifications(session, result.events)
    return alert


class RecordingSender:
    def __init__(self, fail_with: Exception | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail_with = fail_with

    async def __call__(self, chat_id: int, text: str) -> str:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append((chat_id, text))
        return f"msg{len(self.sent)}"


async def test_pending_notifications_are_sent_once(session, user, queued):
    sender = RecordingSender()

    sent = await process_pending(session, sender)

    assert sent == 3
    assert all(chat_id == user.telegram_id for chat_id, _ in sender.sent)
    # A second pass has nothing left to do.
    assert await process_pending(session, RecordingSender()) == 0


async def test_sent_notifications_are_logged(session, queued):
    await process_pending(session, RecordingSender())

    logs = (await session.execute(select(DeliveryLog))).scalars().all()

    assert len(logs) == 3
    assert {log.status for log in logs} == {"sent"}
    assert all(log.provider_msg_id for log in logs)


async def test_rendered_message_carries_the_booking_link(session, queued):
    sender = RecordingSender()

    await process_pending(session, sender)

    _, text = sender.sent[0]
    assert "Dhurandhar" in text
    assert "in.bookmyshow.com" in text
    assert "Book now" in text


async def test_blocked_user_is_deactivated_and_alerts_paused(session, user, queued):
    sender = RecordingSender(fail_with=UserUnreachable("bot was blocked by the user"))

    await process_pending(session, sender)

    await session.refresh(user)
    assert user.is_active is False
    alerts = (await session.execute(select(Alert))).scalars().all()
    assert {a.status for a in alerts} == {STATUS_PAUSED}


async def test_inactive_user_notifications_are_skipped(session, user, queued):
    user.is_active = False
    await session.flush()
    sender = RecordingSender()

    sent = await process_pending(session, sender)

    assert sent == 0
    assert sender.sent == []
    statuses = {
        n.status for n in (await session.execute(select(Notification))).scalars().all()
    }
    assert statuses == {"skipped"}


async def test_one_failed_send_does_not_stop_the_batch(session, queued):
    calls = {"n": 0}

    async def flaky(chat_id: int, text: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient Telegram hiccup")
        return "ok"

    sent = await process_pending(session, flaky)

    assert sent == 2  # the other two still went out
    statuses = [
        n.status
        for n in (
            await session.execute(select(Notification).order_by(Notification.id))
        ).scalars().all()
    ]
    assert statuses.count("failed") == 1
    assert statuses.count("sent") == 2


def test_render_distinguishes_event_types():
    from bot.format import render_notification

    payload = {
        "movie": "Dhurandhar",
        "theatre": "AGS Cinemas: Maduravoyal",
        "city": "Chennai",
        "show_datetime": "2026-08-14T23:30:00+05:30",
        "format": "IMAX 2D",
        "availability": "available",
        "previous_availability": "sold_out",
        "booking_url": "https://in.bookmyshow.com/movies/chennai/buytickets/ET00478890/20260814",
    }

    opened = render_notification(payload, EVENT_BOOKING_OPEN)
    reopened = render_notification(payload, EVENT_SOLD_OUT_REOPENED)

    assert "Booking is open" in opened
    assert "Seats are back" in reopened
    assert "Sold out" in reopened and "Available" in reopened  # the transition


def test_render_escapes_hostile_provider_text():
    from bot.format import render_notification

    payload = {
        "movie": "<script>alert(1)</script>",
        "theatre": "PVR & Co",
        "show_datetime": "2026-08-14T19:20:00+05:30",
        "booking_url": "https://example.com/?a=1&b=2",
    }

    text = render_notification(payload, EVENT_BOOKING_OPEN)

    # Provider-supplied strings must never break Telegram's HTML parse mode.
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "PVR &amp; Co" in text


async def test_token_bucket_paces_sends():
    bucket = TokenBucket(rate_per_s=50, capacity=2)
    start = time_module.monotonic()

    for _ in range(5):
        await bucket.acquire()

    elapsed = time_module.monotonic() - start
    # 2 free from the burst, 3 more at 50/s = at least ~60ms.
    assert elapsed >= 0.05


async def test_per_key_limiter_spaces_same_chat_only():
    limiter = PerKeyLimiter(min_interval_s=0.15)

    start = time_module.monotonic()
    await asyncio.gather(limiter.acquire("chat-a"), limiter.acquire("chat-b"))
    parallel = time_module.monotonic() - start

    start = time_module.monotonic()
    await limiter.acquire("chat-a")
    serial = time_module.monotonic() - start

    assert parallel < 0.1  # different chats never wait on each other
    assert serial >= 0.1  # the same chat does

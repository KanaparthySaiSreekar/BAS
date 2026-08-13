"""Deliver queued notifications to Telegram, politely.

Telegram's documented ceilings are ~30 messages/second overall and ~1
message/second into a single chat, and a 429 comes back with a `retry_after`
to honour. A global token bucket plus a per-chat spacer keeps us under both.

The send itself is injected as a `Sender` callable, so the queue logic can be
tested end to end without a bot token or a network.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.format import render_notification
from core.config import settings
from core.logging import get_logger
from core.ratelimit import PerKeyLimiter, TokenBucket
from core.tz import now_ist
from models.alerts import STATUS_PAUSED, Alert, DeliveryLog, Notification, User

log = get_logger(__name__)

# (chat_id, html_text) -> provider message id
Sender = Callable[[int, str], Awaitable[str | None]]


class UserUnreachable(Exception):
    """The user blocked the bot or the chat is gone - stop writing to them."""


async def process_pending(
    session: AsyncSession,
    sender: Sender,
    *,
    limit: int | None = None,
) -> int:
    """Send every pending notification. Returns how many went out."""
    limit = limit or settings.notify_batch_size
    rows = (
        await session.execute(
            select(Notification, Alert, User)
            .join(Alert, Alert.id == Notification.alert_id)
            .join(User, User.id == Alert.user_id)
            .where(Notification.status == "pending")
            .order_by(Notification.created_at, Notification.id)
            .limit(limit)
        )
    ).all()

    sent = 0
    # The Alert join scopes the query to a real owner; the row itself
    # is unused because the user's alerts are reached via the relationship.
    for notification, _alert, user in rows:
        if not user.is_active:
            notification.status = "skipped"
            continue

        text = render_notification(notification.payload or {}, notification.event_type)
        try:
            message_id = await sender(user.telegram_id, text)
        except UserUnreachable as exc:
            # Deactivate rather than delete: the user may come back, and a
            # dead chat must not keep re-queuing work.
            log.info("user %s unreachable (%s); deactivating", user.telegram_id, exc)
            user.is_active = False
            for user_alert in user.alerts:
                user_alert.status = STATUS_PAUSED
            notification.status = "failed"
            session.add(
                DeliveryLog(
                    notification_id=notification.id,
                    channel="telegram",
                    status="failed",
                    error=str(exc),
                    sent_at=now_ist(),
                )
            )
        except Exception as exc:  # noqa: BLE001 - one bad send must not stop the batch
            log.warning("delivery failed for notification %s: %s", notification.id, exc)
            notification.status = "failed"
            session.add(
                DeliveryLog(
                    notification_id=notification.id,
                    channel="telegram",
                    status="failed",
                    error=str(exc)[:500],
                    sent_at=now_ist(),
                )
            )
        else:
            notification.status = "sent"
            session.add(
                DeliveryLog(
                    notification_id=notification.id,
                    channel="telegram",
                    status="sent",
                    provider_msg_id=str(message_id) if message_id is not None else None,
                    sent_at=now_ist(),
                )
            )
            sent += 1

    await session.flush()
    return sent


class TelegramSender:
    """Rate-limited aiogram sender with 429 handling."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self.bucket = TokenBucket(settings.notify_rate_per_s, settings.notify_burst)
        # Telegram allows roughly one message per second into a single chat.
        self.per_chat = PerKeyLimiter(1.0)

    async def __call__(self, chat_id: int, text: str) -> str | None:
        import asyncio

        from aiogram.exceptions import (
            TelegramForbiddenError,
            TelegramRetryAfter,
        )

        for attempt in range(3):
            await self.bucket.acquire()
            await self.per_chat.acquire(str(chat_id))
            try:
                message = await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except TelegramRetryAfter as exc:
                # Telegram tells us exactly how long to wait - obey it.
                wait = float(getattr(exc, "retry_after", 1)) + 0.5
                log.warning("429 from Telegram, sleeping %.1fs (attempt %d)", wait, attempt + 1)
                await asyncio.sleep(wait)
                continue
            except TelegramForbiddenError as exc:
                raise UserUnreachable(str(exc)) from exc
            else:
                return str(getattr(message, "message_id", "") or "") or None

        raise RuntimeError("giving up after repeated Telegram 429s")


async def run_notifier_once(session: AsyncSession, bot: Any) -> int:
    return await process_pending(session, TelegramSender(bot))

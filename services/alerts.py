"""Alert use-cases shared by the Telegram bot and the HTTP API.

Both front ends call these, so quota rules, wildcard semantics and the DPDP
erasure path exist in exactly one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.logging import get_logger
from models.alerts import (
    DEFAULT_EVENT_TYPES,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    Alert,
    DeliveryLog,
    Notification,
    User,
)
from models.catalog import City, Movie, Theatre

log = get_logger(__name__)


class QuotaExceeded(Exception):
    """The user already has as many alerts as their plan allows."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"alert quota of {limit} reached")
        self.limit = limit


@dataclass(slots=True)
class AlertView:
    """An alert plus the names the front ends need to render it."""

    alert: Alert
    movie: str = ""
    city: str = ""
    theatre: str = ""


async def get_or_create_user(
    session: AsyncSession, telegram_id: int, username: str | None = None
) -> User:
    user = (
        await session.execute(select(User).where(User.telegram_id == telegram_id))
    ).scalar_one_or_none()
    if user is None:
        user = User(
            telegram_id=telegram_id,
            username=username,
            quota_max=settings.default_alert_quota,
        )
        session.add(user)
        await session.flush()
        log.info("registered user %s", telegram_id)
    else:
        if username and user.username != username:
            user.username = username
        # Coming back after being blocked-and-unblocked reactivates the user.
        if not user.is_active:
            user.is_active = True
    return user


async def count_alerts(session: AsyncSession, user_id: int) -> int:
    return (
        await session.execute(
            select(func.count(Alert.id)).where(Alert.user_id == user_id)
        )
    ).scalar_one()


async def create_alert(
    session: AsyncSession,
    user: User,
    *,
    city_id: int,
    movie_id: int,
    theatre_id: int | None = None,
    format: str | None = None,
    language: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    time_from: time | None = None,
    time_to: time | None = None,
    alert_types: list[str] | None = None,
    source_pref: str | None = None,
) -> Alert:
    """Create a rule, enforcing the per-user quota."""
    existing = await count_alerts(session, user.id)
    if existing >= user.quota_max:
        raise QuotaExceeded(user.quota_max)

    alert = Alert(
        user_id=user.id,
        city_id=city_id,
        movie_id=movie_id,
        theatre_id=theatre_id,
        format=format or None,
        language=language or None,
        date_from=date_from,
        date_to=date_to,
        time_from=time_from,
        time_to=time_to,
        alert_types=alert_types or list(DEFAULT_EVENT_TYPES),
        source_pref=source_pref,
        status=STATUS_ACTIVE,
    )
    session.add(alert)
    await session.flush()
    return alert


async def get_alert(session: AsyncSession, alert_id: int, user_id: int) -> Alert | None:
    """Fetch one alert, scoped to its owner so IDs cannot be enumerated."""
    return (
        await session.execute(
            select(Alert).where(Alert.id == alert_id, Alert.user_id == user_id)
        )
    ).scalar_one_or_none()


async def list_alert_views(session: AsyncSession, user_id: int) -> list[AlertView]:
    rows = (
        await session.execute(
            select(Alert, Movie.title, City.name, Theatre.name)
            .join(Movie, Movie.id == Alert.movie_id)
            .join(City, City.id == Alert.city_id)
            .outerjoin(Theatre, Theatre.id == Alert.theatre_id)
            .where(Alert.user_id == user_id)
            .order_by(Alert.created_at.desc(), Alert.id.desc())
        )
    ).all()
    return [
        AlertView(alert=alert, movie=movie or "", city=city or "", theatre=theatre or "")
        for alert, movie, city, theatre in rows
    ]


async def toggle_alert(session: AsyncSession, alert: Alert) -> Alert:
    alert.status = STATUS_PAUSED if alert.status == STATUS_ACTIVE else STATUS_ACTIVE
    await session.flush()
    return alert


async def delete_alert(session: AsyncSession, alert: Alert) -> None:
    await session.delete(alert)
    await session.flush()


async def purge_user(session: AsyncSession, user: User) -> None:
    """Erase a user and everything derived from them.

    This backs the bot's `/deleteme`. Cascades cover alerts and notifications,
    but delivery logs hang off notifications, so they are cleared explicitly
    to leave nothing behind on SQLite (which does not enforce ON DELETE).
    """
    notification_ids = (
        (
            await session.execute(
                select(Notification.id)
                .join(Alert, Alert.id == Notification.alert_id)
                .where(Alert.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    if notification_ids:
        await session.execute(
            delete(DeliveryLog).where(DeliveryLog.notification_id.in_(notification_ids))
        )
        await session.execute(
            delete(Notification).where(Notification.id.in_(notification_ids))
        )
    await session.execute(delete(Alert).where(Alert.user_id == user.id))
    await session.delete(user)
    await session.flush()
    log.info("purged all data for user %s", user.telegram_id)


async def recent_notifications(
    session: AsyncSession, user_id: int, limit: int = 20
) -> list[Notification]:
    return (
        (
            await session.execute(
                select(Notification)
                .join(Alert, Alert.id == Notification.alert_id)
                .where(Alert.user_id == user_id)
                .order_by(Notification.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )

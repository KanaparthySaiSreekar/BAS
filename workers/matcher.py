"""Fan out one changed show to every alert rule that wants it.

Matching happens in two stages:

1. **SQL prefilter** on the indexed, high-selectivity columns
   (`status`, `city_id`, `movie_id`) - this is what keeps the query cheap when
   the alert table is large.
2. **`alert_matches_show`**, a pure predicate, for the rest. Keeping the fiddly
   parts - NULL-means-All wildcards, IST date ranges, time windows that wrap
   past midnight - in plain Python makes them directly testable and dialect
   independent, and the candidate set per (movie, city) is small enough that
   it costs nothing.
"""

from __future__ import annotations

from datetime import date, time

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.logging import get_logger
from core.tz import in_window, now_ist, to_ist
from models.alerts import STATUS_ACTIVE, Alert, Notification
from models.catalog import City, Movie, Theatre
from models.shows import Show
from workers.ingest import ShowEvent

log = get_logger(__name__)


def _same(alert_value: str | None, show_value: str | None) -> bool:
    """Wildcard-aware comparison: NULL on the alert means "All"."""
    if alert_value is None:
        return True
    if show_value is None:
        return False
    return alert_value.strip().lower() == show_value.strip().lower()


def alert_matches_show(
    alert: Alert,
    show: Show,
    event_type: str,
    *,
    today: date | None = None,
    horizon_days: int | None = None,
) -> bool:
    """Does this alert want to hear about this event on this show?"""
    if alert.status != STATUS_ACTIVE:
        return False
    if event_type not in (alert.alert_types or []):
        return False
    if alert.city_id != show.city_id or alert.movie_id != show.movie_id:
        return False
    if alert.theatre_id is not None and alert.theatre_id != show.theatre_id:
        return False
    if not _same(alert.format, show.format):
        return False
    if not _same(alert.language, show.language):
        return False

    when = to_ist(show.show_datetime)
    show_day, show_clock = when.date(), when.time()

    today = today or now_ist().date()
    horizon = horizon_days if horizon_days is not None else settings.scrape_horizon_days

    # A show in the past can never be useful, whatever the rule says.
    if show_day < today:
        return False

    start = alert.date_from or today
    if show_day < start:
        return False
    if alert.date_to is not None:
        if show_day > alert.date_to:
            return False
    else:
        # Open-ended alert: bounded by how far ahead we scrape at all.
        from datetime import timedelta

        if show_day > today + timedelta(days=horizon):
            return False

    if alert.time_from is not None or alert.time_to is not None:
        start_t = alert.time_from or time(0, 0)
        end_t = alert.time_to or time(23, 59)
        # `in_window` handles a late-night window such as 23:00-02:00, which
        # is exactly what FDFS watchers ask for.
        if not in_window(show_clock, start_t, end_t):
            return False

    return True


async def find_matching_alerts(
    session: AsyncSession, show: Show, event_type: str
) -> list[Alert]:
    """Candidate alerts from SQL, then filtered by the precise predicate."""
    candidates = (
        (
            await session.execute(
                select(Alert).where(
                    Alert.status == STATUS_ACTIVE,
                    Alert.city_id == show.city_id,
                    Alert.movie_id == show.movie_id,
                    # NOT `IN (NULL, id)`: in SQL, NULL IN (NULL, ...) is NULL,
                    # never true, which would silently drop every "All
                    # theatres" alert - the most common rule there is.
                    or_(
                        Alert.theatre_id.is_(None),
                        Alert.theatre_id == show.theatre_id,
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    return [a for a in candidates if alert_matches_show(a, show, event_type)]


async def notification_payload(
    session: AsyncSession, show: Show, event: ShowEvent
) -> dict:
    """Everything the notifier needs, frozen at match time.

    Snapshotting it here means a message still renders correctly even if the
    show row is updated (or deleted) before the send goes out.

    The related rows are fetched explicitly rather than through the ORM
    relationships: a show we just inserted has nothing loaded, and touching a
    lazy relationship under asyncio raises MissingGreenlet. `session.get`
    checks the identity map first, so this is usually free.
    """
    movie = await session.get(Movie, show.movie_id)
    theatre = await session.get(Theatre, show.theatre_id)
    city = await session.get(City, show.city_id)
    when = to_ist(show.show_datetime)
    return {
        "movie": movie.title if movie else "",
        "theatre": theatre.name if theatre else "",
        "city": city.name if city else "",
        "show_datetime": when.isoformat(),
        "format": show.format,
        "language": show.language,
        "availability": event.availability,
        "previous_availability": event.previous_availability,
        "booking_url": show.booking_url,
    }


async def create_notifications(session: AsyncSession, events: list[ShowEvent]) -> int:
    """Match events against alerts and queue de-duplicated notifications.

    The unique constraint on (alert_id, show_id, event_type) is the guard: a
    show that flickers out of a listing and back in cannot re-notify, even if
    the process restarted in between.
    """
    queued = 0
    for event in events:
        show = event.show
        alerts = await find_matching_alerts(session, show, event.event_type)
        if not alerts:
            continue
        payload = await notification_payload(session, show, event)
        for alert in alerts:
            if await _queue_one(session, alert, show, event, payload):
                queued += 1
    return queued


async def _queue_one(
    session: AsyncSession, alert: Alert, show: Show, event: ShowEvent, payload: dict
) -> bool:
    exists = (
        await session.execute(
            select(Notification.id).where(
                Notification.alert_id == alert.id,
                Notification.show_id == show.id,
                Notification.event_type == event.event_type,
            )
        )
    ).first()
    if exists:
        return False

    notification = Notification(
        alert_id=alert.id,
        show_id=show.id,
        event_type=event.event_type,
        payload=payload,
        status="pending",
        created_at=now_ist(),
    )
    session.add(notification)
    try:
        # A savepoint keeps a lost race from poisoning the whole batch.
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        log.debug(
            "duplicate notification suppressed (alert=%s show=%s %s)",
            alert.id,
            show.id,
            event.event_type,
        )
        return False

    alert.last_fired_at = now_ist()
    return True

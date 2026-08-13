"""Scrape one target, snapshot it, and diff it into events.

This is the "scrape once, fan out later" half of the design: a target is a
(movie, city, date) triple, not a user. Ten thousand people watching the same
blockbuster in Hyderabad cost exactly one fetch.

Events are derived by comparing what we just saw against the last snapshot:

* `booking_open`       - the date had no shows at all before, and now it does
* `new_show`           - an extra screening appeared on an already-live date
* `sold_out_reopened`  - a sold-out show became bookable again
* `filling_fast`       - availability degraded from available to filling fast
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.logging import get_logger
from core.tz import now_ist, to_ist
from models.alerts import (
    EVENT_BOOKING_OPEN,
    EVENT_FILLING_FAST,
    EVENT_NEW_SHOW,
    EVENT_SOLD_OUT_REOPENED,
)
from models.catalog import City, Movie, Source, Theatre
from models.shows import (
    AVAIL_ALMOST_FULL,
    AVAIL_AVAILABLE,
    AVAIL_FILLING_FAST,
    AVAIL_SOLD_OUT,
    AVAIL_UNKNOWN,
    ScrapeRun,
    Show,
    ShowSnapshot,
)
from scrapers.base import BaseProvider, BlockedError, ProviderError, RawCity, RawShow
from scrapers.normalize import content_hash, norm_title, norm_venue

log = get_logger(__name__)


@dataclass(slots=True)
class ShowEvent:
    show_id: int
    event_type: str
    show: Show
    availability: str
    previous_availability: str | None = None


@dataclass(slots=True)
class IngestResult:
    items_found: int = 0
    events: list[ShowEvent] | None = None
    status: str = "ok"
    error: str | None = None
    http_status: int | None = None

    def __post_init__(self) -> None:
        if self.events is None:
            self.events = []


def raw_city_from(city: City) -> RawCity:
    return RawCity(
        region_code=city.region_code,
        name=city.name,
        slug=city.slug,
        lat=city.lat,
        lon=city.lon,
        geohash=city.geohash,
        aliases=list(city.aliases or []),
    )


async def get_or_create_theatre(
    session: AsyncSession, source_id: int, city_id: int, raw: RawShow
) -> Theatre:
    theatre = (
        await session.execute(
            select(Theatre).where(
                Theatre.source_id == source_id, Theatre.venue_code == raw.venue_code
            )
        )
    ).scalar_one_or_none()
    if theatre is None:
        theatre = Theatre(
            source_id=source_id,
            venue_code=raw.venue_code,
            name=raw.venue_name,
            norm_name=norm_venue(raw.venue_name),
            city_id=city_id,
        )
        session.add(theatre)
        await session.flush()
    elif raw.venue_name and theatre.name != raw.venue_name:
        theatre.name = raw.venue_name
        theatre.norm_name = norm_venue(raw.venue_name)
    return theatre


def snapshot_payload(raw: RawShow) -> dict:
    """Only the fields whose change should wake a user."""
    return {
        "availability": raw.availability,
        "seats": raw.seats_avail,
        "price_min": raw.price_min,
        "price_max": raw.price_max,
        "categories": sorted(
            ((c.name, c.price, c.availability) for c in raw.categories),
            key=lambda item: item[0],
        ),
    }


def classify_availability_change(previous: str, current: str) -> str | None:
    """Which event, if any, an availability transition represents."""
    if previous == current or AVAIL_UNKNOWN in (previous, current):
        return None
    if previous == AVAIL_SOLD_OUT and current != AVAIL_SOLD_OUT:
        return EVENT_SOLD_OUT_REOPENED
    if previous == AVAIL_AVAILABLE and current in (AVAIL_FILLING_FAST, AVAIL_ALMOST_FULL):
        return EVENT_FILLING_FAST
    return None


async def _latest_snapshot(session: AsyncSession, show_id: int) -> ShowSnapshot | None:
    return (
        await session.execute(
            select(ShowSnapshot)
            .where(ShowSnapshot.show_id == show_id)
            .order_by(ShowSnapshot.captured_at.desc(), ShowSnapshot.id.desc())
            .limit(1)
        )
    ).scalars().first()


async def ingest_target(
    session: AsyncSession,
    provider: BaseProvider,
    source: Source,
    city: City,
    movie: Movie,
    day: date | None = None,
) -> IngestResult:
    """Fetch one (movie, city, date) and turn the delta into events."""
    run = ScrapeRun(
        source_id=source.id,
        target={
            "movie": movie.event_code,
            "city": city.region_code,
            "date": day.isoformat() if day else None,
        },
        started_at=now_ist(),
    )
    session.add(run)
    await session.flush()

    try:
        result = await provider.get_showtimes(movie.event_code, raw_city_from(city), day)
    except BlockedError as exc:
        run.status, run.error, run.http_status = "blocked", str(exc), exc.http_status
        run.finished_at = now_ist()
        log.warning("blocked scraping %s/%s: %s", movie.event_code, city.region_code, exc)
        return IngestResult(status="blocked", error=str(exc), http_status=exc.http_status)
    except ProviderError as exc:
        run.status, run.error = "error", str(exc)
        run.finished_at = now_ist()
        log.error("error scraping %s/%s: %s", movie.event_code, city.region_code, exc)
        return IngestResult(status="error", error=str(exc))

    # Keep catalog metadata fresh from whatever the listing told us.
    if result.movie.title and result.movie.title != movie.title:
        movie.title = result.movie.title
        movie.norm_title = norm_title(result.movie.title)
    if result.movie.language and not movie.language:
        movie.language = result.movie.language

    events: list[ShowEvent] = []
    captured_at = now_ist()

    # Dates that had nothing before are a *booking open* moment rather than a
    # stream of individual new shows - that distinction is the whole point of
    # an FDFS alert, so compute it before inserting anything.
    date_codes = {raw.date_code for raw in result.shows}
    preexisting = await _dates_with_shows(session, movie.id, city.id, date_codes)

    for raw in result.shows:
        theatre = await get_or_create_theatre(session, source.id, city.id, raw)
        show, is_new = await _upsert_show(
            session, source.id, movie.id, theatre.id, city.id, raw, captured_at
        )

        payload = snapshot_payload(raw)
        digest = content_hash(payload)
        previous = await _latest_snapshot(session, show.id)

        if previous is None or previous.content_hash != digest:
            session.add(
                ShowSnapshot(
                    show_id=show.id,
                    captured_at=captured_at,
                    availability=raw.availability,
                    seats_avail=raw.seats_avail,
                    price_min=raw.price_min,
                    price_max=raw.price_max,
                    categories=[
                        {"name": c.name, "price": c.price, "availability": c.availability}
                        for c in raw.categories
                    ],
                    content_hash=digest,
                )
            )

        if is_new:
            event_type = (
                EVENT_NEW_SHOW if raw.date_code in preexisting else EVENT_BOOKING_OPEN
            )
            events.append(
                ShowEvent(
                    show_id=show.id,
                    event_type=event_type,
                    show=show,
                    availability=raw.availability,
                )
            )
        elif previous is not None:
            change = classify_availability_change(previous.availability, raw.availability)
            if change is not None:
                events.append(
                    ShowEvent(
                        show_id=show.id,
                        event_type=change,
                        show=show,
                        availability=raw.availability,
                        previous_availability=previous.availability,
                    )
                )

    run.status = "ok" if result.shows else "empty"
    run.items_found = len(result.shows)
    run.events_raised = len(events)
    run.http_status = result.http_status
    run.finished_at = now_ist()
    await session.flush()

    return IngestResult(
        items_found=len(result.shows),
        events=events,
        status=run.status,
        http_status=result.http_status,
    )


async def _dates_with_shows(
    session: AsyncSession, movie_id: int, city_id: int, date_codes: set[str]
) -> set[str]:
    """Which of these date codes already had at least one show on record."""
    if not date_codes:
        return set()
    rows = await session.execute(
        select(Show.date_code)
        .where(
            Show.movie_id == movie_id,
            Show.city_id == city_id,
            Show.date_code.in_(sorted(date_codes)),
        )
        .group_by(Show.date_code)
        .having(func.count(Show.id) > 0)
    )
    return {row[0] for row in rows}


async def _upsert_show(
    session: AsyncSession,
    source_id: int,
    movie_id: int,
    theatre_id: int,
    city_id: int,
    raw: RawShow,
    seen_at: datetime,
) -> tuple[Show, bool]:
    when = to_ist(raw.show_datetime)
    existing = (
        await session.execute(
            select(Show).where(
                Show.source_id == source_id,
                Show.movie_id == movie_id,
                Show.theatre_id == theatre_id,
                Show.show_datetime == when,
                Show.format == raw.format,
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        existing.last_seen_at = seen_at
        if raw.booking_url:
            existing.booking_url = raw.booking_url
        if raw.session_id:
            existing.session_id = raw.session_id
        return existing, False

    show = Show(
        source_id=source_id,
        movie_id=movie_id,
        theatre_id=theatre_id,
        city_id=city_id,
        show_datetime=when,
        date_code=raw.date_code,
        format=raw.format,
        language=raw.language,
        session_id=raw.session_id,
        booking_url=raw.booking_url,
        first_seen_at=seen_at,
        last_seen_at=seen_at,
    )
    session.add(show)
    await session.flush()
    return show, True

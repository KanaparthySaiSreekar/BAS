"""Catalog lookups for the wizard and the API: cities, movies, theatres."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.logging import get_logger
from models.catalog import SOURCE_BMS, City, Movie, Theatre
from models.shows import Show
from scrapers.bms import parse_bms_url
from scrapers.district import parse_district_url
from scrapers.normalize import norm_title
from scrapers.registry import get_provider
from workers.catalog_sync import get_source, resolve_movie_from_link, seed_bms_cities

log = get_logger(__name__)


async def list_cities(session: AsyncSession, source_name: str = SOURCE_BMS) -> list[City]:
    """Cities we can watch, seeding the built-in list on an empty database."""
    source = await get_source(session, source_name)
    cities = (
        (
            await session.execute(
                select(City).where(City.source_id == source.id).order_by(City.name)
            )
        )
        .scalars()
        .all()
    )
    if not cities and source_name == SOURCE_BMS:
        cities = await seed_bms_cities(session)
        cities.sort(key=lambda c: c.name)
    return cities


async def find_city(
    session: AsyncSession, query: str, source_name: str = SOURCE_BMS
) -> City | None:
    """Resolve a city by region code, slug or name - however the user typed it."""
    source = await get_source(session, source_name)
    needle = (query or "").strip().lower()
    if not needle:
        return None
    return (
        await session.execute(
            select(City)
            .where(
                City.source_id == source.id,
                or_(
                    func.lower(City.region_code) == needle,
                    func.lower(City.slug) == needle,
                    func.lower(City.name) == needle,
                ),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def search_movies(
    session: AsyncSession, query: str, *, source_name: str = SOURCE_BMS, limit: int = 10
) -> list[Movie]:
    """Substring search over normalised titles."""
    source = await get_source(session, source_name)
    needle = norm_title(query)
    if not needle:
        return []
    return (
        (
            await session.execute(
                select(Movie)
                .where(
                    Movie.source_id == source.id,
                    Movie.norm_title.like(f"%{needle}%"),
                )
                .order_by(Movie.release_date.desc().nullslast(), Movie.title)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def theatres_in_city(
    session: AsyncSession, city_id: int, *, limit: int = 100
) -> list[Theatre]:
    """Known cinemas in a city.

    Falls back to the venues we have actually seen shows at, which is what
    matters right after a fresh install when no venue sync has run.
    """
    theatres = (
        (
            await session.execute(
                select(Theatre)
                .where(Theatre.city_id == city_id)
                .order_by(Theatre.name)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if theatres:
        return theatres
    return (
        (
            await session.execute(
                select(Theatre)
                .join(Show, Show.theatre_id == Theatre.id)
                .where(Show.city_id == city_id)
                .group_by(Theatre.id)
                .order_by(Theatre.name)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def theatres_for_movie(
    session: AsyncSession, city_id: int, movie_id: int, *, limit: int = 60
) -> list[Theatre]:
    """Cinemas that have actually listed this film in this city."""
    return (
        (
            await session.execute(
                select(Theatre)
                .join(Show, Show.theatre_id == Theatre.id)
                .where(Show.city_id == city_id, Show.movie_id == movie_id)
                .group_by(Theatre.id)
                .order_by(Theatre.name)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def formats_for_movie(session: AsyncSession, city_id: int, movie_id: int) -> list[str]:
    """Formats seen for this film in this city (2D, IMAX 2D, 4DX...)."""
    rows = await session.execute(
        select(Show.format)
        .where(Show.city_id == city_id, Show.movie_id == movie_id, Show.format != "")
        .group_by(Show.format)
        .order_by(Show.format)
    )
    return [row[0] for row in rows]


async def movie_from_link(
    session: AsyncSession, url: str, city: City
) -> tuple[Movie | None, str | None]:
    """Turn a pasted BookMyShow/District link into a movie row.

    Returns (movie, error). The link is the fastest path to an alert: it
    carries the provider's own event code, so no search or fuzzy matching is
    involved.
    """
    parsed = parse_bms_url(url)
    source_name = SOURCE_BMS
    event_code = parsed.get("event_code")

    if not event_code:
        district = parse_district_url(url)
        if district.get("movie_id"):
            return None, (
                "District links are recognised but its showtime API is not "
                "wired up yet - please paste a BookMyShow link for now."
            )
        return None, (
            "That does not look like a BookMyShow movie link. It should contain "
            "an event code such as ET00478890."
        )

    source = await get_source(session, source_name)
    provider = get_provider(source_name)
    movie = await resolve_movie_from_link(session, provider, source, event_code, city)
    return movie, None

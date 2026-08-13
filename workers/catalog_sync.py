"""Keep the local catalog (sources, cities, theatres, movies) in step.

Cheap and idempotent - run it nightly, and on demand whenever a user pastes a
link for a movie we have never seen.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.logging import get_logger
from models.catalog import SOURCE_BMS, SOURCE_DISTRICT, City, Movie, Source, Theatre
from scrapers.base import BaseProvider, ProviderError, RawCity
from scrapers.bms import BASE_URL as BMS_BASE_URL
from scrapers.bms import seed_cities
from scrapers.district import BASE_URL as DISTRICT_BASE_URL
from scrapers.normalize import norm_title, norm_venue

log = get_logger(__name__)

SOURCE_SEED = {
    SOURCE_BMS: BMS_BASE_URL,
    SOURCE_DISTRICT: DISTRICT_BASE_URL,
}


async def ensure_sources(session: AsyncSession) -> dict[str, Source]:
    """Create the provider rows on first boot; return them by name."""
    existing = {
        source.name: source
        for source in (await session.execute(select(Source))).scalars().all()
    }
    for name, base_url in SOURCE_SEED.items():
        if name not in existing:
            source = Source(
                name=name,
                base_url=base_url,
                config={},
                # District stays disabled until its endpoint is captured.
                enabled=name == SOURCE_BMS,
            )
            session.add(source)
            existing[name] = source
    await session.flush()
    return existing


async def get_source(session: AsyncSession, name: str) -> Source:
    source = (
        await session.execute(select(Source).where(Source.name == name))
    ).scalar_one_or_none()
    if source is None:
        source = (await ensure_sources(session))[name]
    return source


async def upsert_city(session: AsyncSession, source: Source, raw: RawCity) -> City:
    city = (
        await session.execute(
            select(City).where(
                City.source_id == source.id, City.region_code == raw.region_code
            )
        )
    ).scalar_one_or_none()
    if city is None:
        city = City(
            source_id=source.id,
            region_code=raw.region_code,
            name=raw.name,
            slug=raw.slug,
            lat=raw.lat,
            lon=raw.lon,
            geohash=raw.geohash,
            aliases=raw.aliases or [],
        )
        session.add(city)
    else:
        city.name = raw.name or city.name
        city.slug = raw.slug or city.slug
        city.lat = raw.lat if raw.lat is not None else city.lat
        city.lon = raw.lon if raw.lon is not None else city.lon
        # A live region sync carries no geohash; never clobber a seeded one.
        city.geohash = raw.geohash or city.geohash
        if raw.aliases:
            city.aliases = sorted({*(city.aliases or []), *raw.aliases})
    await session.flush()
    return city


async def sync_cities(
    session: AsyncSession, provider: BaseProvider, source: Source
) -> list[City]:
    try:
        raw_cities = await provider.get_cities()
    except ProviderError as exc:
        log.warning("city sync failed for %s: %s", source.name, exc)
        raw_cities = seed_cities() if source.name == SOURCE_BMS else []
    return [await upsert_city(session, source, raw) for raw in raw_cities]


async def seed_bms_cities(session: AsyncSession) -> list[City]:
    """Offline seeding, so the bot has cities before any network call."""
    source = await get_source(session, SOURCE_BMS)
    return [await upsert_city(session, source, raw) for raw in seed_cities()]


async def sync_venues(
    session: AsyncSession, provider: BaseProvider, source: Source, city: City
) -> list[Theatre]:
    """Refresh the cinema list for one city (used by the wizard's picker)."""
    from workers.ingest import raw_city_from

    venues = await provider.get_venues(raw_city_from(city))
    theatres: list[Theatre] = []
    for raw in venues:
        theatre = (
            await session.execute(
                select(Theatre).where(
                    Theatre.source_id == source.id, Theatre.venue_code == raw.venue_code
                )
            )
        ).scalar_one_or_none()
        if theatre is None:
            theatre = Theatre(
                source_id=source.id,
                venue_code=raw.venue_code,
                name=raw.name,
                norm_name=norm_venue(raw.name),
                city_id=city.id,
                lat=raw.lat,
                lon=raw.lon,
            )
            session.add(theatre)
        else:
            theatre.name = raw.name or theatre.name
            theatre.norm_name = norm_venue(theatre.name)
            theatre.city_id = theatre.city_id or city.id
        theatres.append(theatre)
    await session.flush()
    return theatres


async def ensure_movie(
    session: AsyncSession,
    source: Source,
    event_code: str,
    *,
    title: str | None = None,
    language: str | None = None,
) -> Movie:
    """Find or create a movie by provider event code."""
    movie = (
        await session.execute(
            select(Movie).where(
                Movie.source_id == source.id, Movie.event_code == event_code
            )
        )
    ).scalar_one_or_none()
    if movie is None:
        movie = Movie(
            source_id=source.id,
            event_code=event_code,
            title=title or event_code,
            norm_title=norm_title(title or event_code),
            language=language,
        )
        session.add(movie)
        await session.flush()
        return movie

    if title and movie.title != title:
        movie.title = title
        movie.norm_title = norm_title(title)
    if language and not movie.language:
        movie.language = language
    return movie


async def resolve_movie_from_link(
    session: AsyncSession,
    provider: BaseProvider,
    source: Source,
    event_code: str,
    city: City,
) -> Movie:
    """Create a movie from a pasted link, naming it from a live lookup.

    Falls back to the bare event code if the provider is unreachable - the
    alert still works, and the title is corrected on the first successful
    scrape.
    """
    from workers.ingest import raw_city_from

    title: str | None = None
    language: str | None = None
    try:
        result = await provider.get_showtimes(event_code, raw_city_from(city))
        title, language = result.movie.title, result.movie.language
    except ProviderError as exc:
        log.warning("could not resolve title for %s: %s", event_code, exc)
    return await ensure_movie(
        session, source, event_code, title=title, language=language
    )

"""Test fixtures: an in-memory database and a fake BMS provider.

The whole suite runs with no Postgres, no bot token and no network - every
model type has a SQLite variant, and the provider is injected.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.tz import date_code, now_ist
from models import Base, City, Movie, Source, User
from models.catalog import SOURCE_BMS
from scrapers.base import BaseProvider, RawCity, RawShow, ShowtimesResult
from scrapers.bms import parse_showtimes_payload
from scrapers.normalize import norm_title

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def bms_payload() -> dict:
    return load_fixture("bms_showtimes.json")


@pytest_asyncio.fixture
async def session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with maker() as db:
        yield db
    await engine.dispose()


@pytest_asyncio.fixture
async def source(session: AsyncSession) -> Source:
    row = Source(name=SOURCE_BMS, base_url="https://in.bookmyshow.com", config={}, enabled=True)
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def city(session: AsyncSession, source: Source) -> City:
    row = City(
        source_id=source.id,
        region_code="CHEN",
        name="Chennai",
        slug="chennai",
        lat=13.056,
        lon=80.206,
        geohash="tf3",
        aliases=["madras"],
    )
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def movie(session: AsyncSession, source: Source) -> Movie:
    row = Movie(
        source_id=source.id,
        event_code="ET00478890",
        title="Dhurandhar",
        norm_title=norm_title("Dhurandhar"),
        language="Telugu",
    )
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def user(session: AsyncSession) -> User:
    row = User(telegram_id=8_123_456_789, username="tester", quota_max=5)
    session.add(row)
    await session.flush()
    return row


@pytest.fixture
def today() -> date:
    return now_ist().date()


class FakeProvider(BaseProvider):
    """Serves canned payloads; `shows` can be swapped between calls."""

    name = SOURCE_BMS
    base_url = "https://in.bookmyshow.com"

    def __init__(self, result: ShowtimesResult) -> None:
        self.result = result
        self.calls: list[tuple[str, str, date | None]] = []

    async def get_cities(self) -> list[RawCity]:
        return [RawCity(region_code="CHEN", name="Chennai", slug="chennai")]

    async def get_venues(self, city: RawCity) -> list:
        return []

    async def get_showtimes(
        self, event_code: str, city: RawCity, day: date | None = None
    ) -> ShowtimesResult:
        self.calls.append((event_code, city.region_code, day))
        for show in self.result.shows:
            show.booking_url = self.booking_url(event_code, city, show)
        return self.result

    def booking_url(self, event_code: str, city: RawCity, show: RawShow | None = None) -> str:
        url = f"{self.base_url}/movies/{city.slug}/buytickets/{event_code}"
        return f"{url}/{show.date_code}" if show is not None else url


def payload_for_tomorrow(raw: dict, today: date) -> dict:
    """Re-date a recorded payload so its shows are always in the future."""
    target = date_code(today + timedelta(days=1))
    blob = json.dumps(raw)
    for stale in ("20260720", "20260721", "20260722"):
        blob = blob.replace(stale, target)
    return json.loads(blob)


@pytest.fixture
def fixture_result(bms_payload: dict, today: date) -> ShowtimesResult:
    payload = payload_for_tomorrow(bms_payload, today)
    return parse_showtimes_payload(payload, "ET00478890")

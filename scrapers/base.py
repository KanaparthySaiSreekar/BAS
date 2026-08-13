"""The provider interface every ticketing back-end is adapted to.

Everything downstream - snapshots, diffing, matching, notifying - speaks only
these normalised shapes, so it never needs to know whether a show came from
BookMyShow or District.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime

from models.shows import AVAIL_UNKNOWN


class ProviderError(Exception):
    """Any provider-level failure."""


class BlockedError(ProviderError):
    """The provider is refusing us (403 / bot wall / rate limit).

    The scheduler treats this differently from a transient error: the target
    gets a long backoff rather than an immediate retry.
    """

    def __init__(self, message: str, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


@dataclass(slots=True)
class RawCity:
    region_code: str
    name: str
    slug: str
    lat: float | None = None
    lon: float | None = None
    geohash: str | None = None
    aliases: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RawVenue:
    venue_code: str
    name: str
    lat: float | None = None
    lon: float | None = None


@dataclass(slots=True)
class RawCategory:
    """One seat category within a show."""

    name: str
    price: float | None
    availability: str = AVAIL_UNKNOWN
    seats_avail: int | None = None


@dataclass(slots=True)
class RawShow:
    """One screening, normalised."""

    venue_code: str
    venue_name: str
    show_datetime: datetime  # tz-aware, IST
    date_code: str
    format: str = ""
    language: str | None = None
    session_id: str | None = None
    booking_url: str = ""
    availability: str = AVAIL_UNKNOWN
    seats_avail: int | None = None
    price_min: float | None = None
    price_max: float | None = None
    categories: list[RawCategory] = field(default_factory=list)


@dataclass(slots=True)
class RawMovie:
    event_code: str
    title: str
    language: str | None = None
    release_date: date | None = None
    poster_url: str | None = None


# Booking state of a whole date tab on the movie page.
DATE_BOOKABLE = "bookable"
DATE_NOT_OPEN = "not_open"
DATE_UNKNOWN = "unknown"


@dataclass(slots=True)
class RawDate:
    date_code: str
    status: str = DATE_UNKNOWN


@dataclass(slots=True)
class ShowtimesResult:
    """Everything one (movie, city, date) fetch yields."""

    movie: RawMovie
    shows: list[RawShow] = field(default_factory=list)
    dates: list[RawDate] = field(default_factory=list)
    http_status: int | None = None

    @property
    def is_empty(self) -> bool:
        return not self.shows


class BaseProvider(ABC):
    """Adapter contract. `name` must match a row in `sources`."""

    name: str
    base_url: str

    @abstractmethod
    async def get_cities(self) -> list[RawCity]:
        """All bookable cities/regions."""

    @abstractmethod
    async def get_venues(self, city: RawCity) -> list[RawVenue]:
        """Cinemas in a city."""

    @abstractmethod
    async def get_showtimes(
        self, event_code: str, city: RawCity, day: date | None = None
    ) -> ShowtimesResult:
        """Showtimes for one movie in one city, optionally for one date.

        Implementations must raise `BlockedError` when the provider walls us
        off, so the scheduler can back the target off instead of hammering.
        """

    @abstractmethod
    def booking_url(self, event_code: str, city: RawCity, show: RawShow | None = None) -> str:
        """A deep link the user can tap to book on the provider's own site."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Release any held HTTP resources. Providers without any may skip it."""

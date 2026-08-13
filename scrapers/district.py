"""District by Zomato adapter - scaffolded, not yet wired to a live endpoint.

District (which absorbed Paytm Insider / Paytm Movies) publishes no API docs,
and unlike BookMyShow nobody has reverse-engineered its showtime endpoints in
public. What *is* confirmed is only the URL surface:

    https://www.district.in/movies/{city}-movie-tickets
    https://www.district.in/movies/{slug}-movie-tickets-{MV######}
    https://www.district.in/movies/{slug}-movie-tickets-in-{city}-{MV######}
    https://www.district.in/movies/cinemas-in-{city}

So this module ships the pieces that can be written without the endpoint -
URL/ID parsing, city slugs, the deep-link builder - and leaves exactly one
gap: `SHOWTIMES_ENDPOINT` plus `parse_showtimes_payload`. Capture the real
request (see `docs/CAPTURE.md`), fill those two in, and the provider drops
into the same interface the rest of the system already speaks.

Until then `DistrictProvider.enabled` is False and the scheduler skips it, so
an unconfigured District never breaks a BookMyShow alert.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from core.logging import get_logger
from models.catalog import SOURCE_DISTRICT
from scrapers.base import (
    BaseProvider,
    ProviderError,
    RawCity,
    RawShow,
    RawVenue,
    ShowtimesResult,
)
from scrapers.http import ScraperClient

log = get_logger(__name__)

BASE_URL = "https://www.district.in"

# Confirmed: District movie ids look like MV194537.
MOVIE_ID_RE = re.compile(r"\bMV\d{5,}\b")

# Human-readable city slugs used in District URLs.
CITY_SLUGS = {
    "mumbai": "Mumbai",
    "delhi-ncr": "Delhi NCR",
    "bengaluru": "Bengaluru",
    "hyderabad": "Hyderabad",
    "chennai": "Chennai",
    "kolkata": "Kolkata",
    "pune": "Pune",
    "ahmedabad": "Ahmedabad",
    "kochi": "Kochi",
    "chandigarh": "Chandigarh",
}

# ── FILL ME IN after capturing the real request ──────────────────────────
# Example of what a captured entry looks like (values are placeholders):
#   SHOWTIMES_ENDPOINT = "https://api.district.in/movies/v1/showtimes"
#   SHOWTIMES_PARAMS   = {"movieId": "{movie_id}", "cityId": "{city}", "date": "{date}"}
#   SHOWTIMES_HEADERS  = {"x-app-source": "web", "app-version": "..."}
SHOWTIMES_ENDPOINT: str | None = None
SHOWTIMES_PARAMS: dict[str, str] = {}
SHOWTIMES_HEADERS: dict[str, str] = {}


def parse_district_url(url: str) -> dict[str, str | None]:
    """Pull the movie id and city slug out of a pasted District link."""
    from urllib.parse import urlsplit

    path = urlsplit(url).path.strip("/")
    result: dict[str, str | None] = {"movie_id": None, "city_slug": None}
    found = MOVIE_ID_RE.search(path)
    if found:
        result["movie_id"] = found.group(0)
    # ".../<slug>-movie-tickets-in-<city>-MV123456"
    in_city = re.search(r"-movie-tickets-in-([a-z-]+?)-MV\d{5,}", path)
    if in_city:
        result["city_slug"] = in_city.group(1)
    else:
        # ".../movies/<city>-movie-tickets"
        listing = re.search(r"movies/([a-z-]+?)-movie-tickets$", path)
        if listing:
            result["city_slug"] = listing.group(1)
    return result


def parse_showtimes_payload(  # noqa: ARG001 - signature fixed by the interface
    payload: dict[str, Any], movie_id: str, *, fallback_date_code: str | None = None
) -> ShowtimesResult:
    """Turn a captured District payload into `ShowtimesResult`.

    Implement this once you have a recorded response: save it to
    `tests/fixtures/district_showtimes.json`, mirror `tests/test_bms_parser.py`
    for it, and walk the tree into `RawShow`s exactly as the BMS parser does.
    """
    raise NotImplementedError(
        "District payload shape not captured yet - see docs/CAPTURE.md"
    )


class DistrictProvider(BaseProvider):
    name = SOURCE_DISTRICT
    base_url = BASE_URL

    def __init__(self, client: ScraperClient | None = None) -> None:
        self.client = client or ScraperClient()

    @property
    def enabled(self) -> bool:
        """True once a showtimes endpoint has been captured and configured."""
        return SHOWTIMES_ENDPOINT is not None

    async def get_cities(self) -> list[RawCity]:
        """District city slugs are stable and human-readable, so seed them."""
        return [
            RawCity(region_code=slug, name=name, slug=slug)
            for slug, name in CITY_SLUGS.items()
        ]

    async def get_venues(self, city: RawCity) -> list[RawVenue]:
        # `/movies/cinemas-in-{city}` is server-rendered; venues also arrive
        # inline with showtimes, so this stays unimplemented until needed.
        raise NotImplementedError("District venue listing not captured yet")

    async def get_showtimes(
        self, event_code: str, city: RawCity, day: date | None = None
    ) -> ShowtimesResult:
        if SHOWTIMES_ENDPOINT is None:
            raise ProviderError(
                "District showtimes endpoint is not configured; "
                "capture it per docs/CAPTURE.md and set SHOWTIMES_ENDPOINT"
            )
        from core.tz import date_code as to_date_code  # local: keeps import graph flat

        day_code = to_date_code(day) if day else ""
        params = {
            key: value.format(movie_id=event_code, city=city.slug, date=day_code)
            for key, value in SHOWTIMES_PARAMS.items()
        }
        status, payload = await self.client.get_json(
            SHOWTIMES_ENDPOINT,
            params=params,
            headers={**SHOWTIMES_HEADERS, "Referer": self.booking_url(event_code, city)},
        )
        result = parse_showtimes_payload(
            payload, event_code, fallback_date_code=day_code or None
        )
        result.http_status = status
        for show in result.shows:
            show.booking_url = self.booking_url(event_code, city, show)
        return result

    def booking_url(self, event_code: str, city: RawCity, show: RawShow | None = None) -> str:
        return f"{BASE_URL}/movies/movie-tickets-in-{city.slug}-{event_code}"

    async def aclose(self) -> None:
        await self.client.aclose()

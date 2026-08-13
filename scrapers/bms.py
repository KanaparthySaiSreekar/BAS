"""BookMyShow adapter.

BMS publishes no official API. The consumer web app talks to a private JSON
back-end that answers ordinary HTTPS requests carrying the same headers the
browser sends:

    GET /api/movies-data/v4/showtimes-by-event/primary-dynamic
        ?eventCode=ET00478890&dateCode=20260720&regionCode=CHEN&...
        x-app-code: WEB
        x-region-code / x-region-slug / x-geohash / x-latitude / x-longitude

The response is a widget tree rather than a clean domain object - showtimes
live under `data.showtimeWidgets[] -> venueGroup -> venue-card -> showtimes[]`,
and each showtime carries its seat categories with an `availStatus` digit.
All of the tree-walking is isolated in the pure `parse_*` functions below so
it can be tested against a recorded payload without touching the network.

Endpoint shapes drift without notice. `docs/CAPTURE.md` explains how to
re-capture them from DevTools when a parser stops finding shows.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from core.logging import get_logger
from core.tz import date_code as to_date_code
from core.tz import show_datetime
from models.catalog import SOURCE_BMS
from models.shows import (
    AVAIL_ALMOST_FULL,
    AVAIL_AVAILABLE,
    AVAIL_FILLING_FAST,
    AVAIL_SOLD_OUT,
    AVAIL_UNKNOWN,
    AVAILABILITY_ORDER,
)
from scrapers.base import (
    DATE_BOOKABLE,
    DATE_NOT_OPEN,
    BaseProvider,
    BlockedError,
    ProviderError,
    RawCategory,
    RawCity,
    RawDate,
    RawMovie,
    RawShow,
    RawVenue,
    ShowtimesResult,
)
from scrapers.http import ScraperClient
from scrapers.normalize import extract_format, extract_language, to_float

log = get_logger(__name__)

BASE_URL = "https://in.bookmyshow.com"
SHOWTIMES_URL = f"{BASE_URL}/api/movies-data/v4/showtimes-by-event/primary-dynamic"
REGIONS_URL = f"{BASE_URL}/api/explore/v1/discover/regions"
VENUES_URL = f"{BASE_URL}/pwa/api/de/venues"

EVENT_CODE_RE = re.compile(r"\bET\d{6,}\b")

# BMS's availStatus digits, normalised.
AVAIL_STATUS_MAP = {
    "0": AVAIL_SOLD_OUT,
    "1": AVAIL_ALMOST_FULL,
    "2": AVAIL_FILLING_FAST,
    "3": AVAIL_AVAILABLE,
}

# Date-tab styling tells us whether a date is open for booking yet.
DATE_STYLE_MAP = {
    "date-selected": DATE_BOOKABLE,
    "date-default": DATE_BOOKABLE,
    "date-disabled": DATE_NOT_OPEN,
}

# Seed regions so the bot works before the first catalog sync. The tuple is
# (region_code, slug, lat, lon, geohash) - the geohash is what the web app
# sends in `x-geohash` for that city.
SEED_REGIONS: dict[str, tuple[str, str, str, str, str]] = {
    "chennai": ("CHEN", "chennai", "13.056", "80.206", "tf3"),
    "mumbai": ("MUMBAI", "mumbai", "19.076", "72.878", "te7"),
    "delhi-ncr": ("NCR", "delhi-ncr", "28.613", "77.209", "ttn"),
    "bengaluru": ("BANG", "bengaluru", "12.972", "77.594", "tdr"),
    "hyderabad": ("HYD", "hyderabad", "17.385", "78.487", "tep"),
    "kolkata": ("KOLK", "kolkata", "22.573", "88.364", "tun"),
    "pune": ("PUNE", "pune", "18.520", "73.856", "te2"),
    "kochi": ("KOCH", "kochi", "9.932", "76.267", "t9z"),
}
REGION_ALIASES = {
    "bangalore": "bengaluru",
    "delhi": "delhi-ncr",
    "ncr": "delhi-ncr",
    "madras": "chennai",
    "bombay": "mumbai",
    "calcutta": "kolkata",
    "cochin": "kochi",
}


def seed_cities() -> list[RawCity]:
    """The built-in city list, used until a live catalog sync succeeds."""
    cities = []
    for slug, (code, city_slug, lat, lon, geohash) in SEED_REGIONS.items():
        aliases = [a for a, target in REGION_ALIASES.items() if target == slug]
        cities.append(
            RawCity(
                region_code=code,
                name=city_slug.replace("-", " ").title(),
                slug=city_slug,
                lat=float(lat),
                lon=float(lon),
                geohash=geohash,
                aliases=aliases,
            )
        )
    return cities


def resolve_seed_city(slug: str) -> RawCity | None:
    key = (slug or "").lower().strip()
    key = REGION_ALIASES.get(key, key)
    if key not in SEED_REGIONS:
        return None
    code, city_slug, lat, lon, geohash = SEED_REGIONS[key]
    return RawCity(
        region_code=code,
        name=city_slug.replace("-", " ").title(),
        slug=city_slug,
        lat=float(lat),
        lon=float(lon),
        geohash=geohash,
    )


def parse_bms_url(url: str) -> dict[str, str | None]:
    """Pull the event code, city slug and date out of a pasted BMS link.

    Handles both `/movies/<city>/<slug>/buytickets/ET00478890/20260720` and
    `/movies/<city>/<slug>/ET00478890`.
    """
    from urllib.parse import urlsplit

    parts = [p for p in urlsplit(url).path.strip("/").split("/") if p]
    result: dict[str, str | None] = {"event_code": None, "city_slug": None, "date_code": None}
    for part in parts:
        if EVENT_CODE_RE.fullmatch(part):
            result["event_code"] = part
        elif re.fullmatch(r"\d{8}", part):
            result["date_code"] = part
    if "movies" in parts:
        idx = parts.index("movies")
        if idx + 1 < len(parts):
            candidate = parts[idx + 1]
            if not EVENT_CODE_RE.fullmatch(candidate):
                result["city_slug"] = candidate
    return result


# ── pure parsers ─────────────────────────────────────────────────────────
def _walk_widgets(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    widgets = data.get(key)
    return widgets if isinstance(widgets, list) else []


def parse_movie(payload: dict[str, Any], event_code: str) -> RawMovie:
    """Title comes from the format-selector sheet, language from the header."""
    title = ""
    language: str | None = None

    for widget in _walk_widgets(payload, "topStickyWidgets"):
        if widget.get("type") != "horizontal-text-list":
            continue
        for item in widget.get("data") or []:
            for row in (item.get("leftText") or {}).get("data") or []:
                for component in row.get("components") or []:
                    text = component.get("text") or ""
                    if "•" in text:
                        language = extract_language(text)

    bottom = (payload.get("data") or {}).get("bottomSheetData") or {}
    for widget in (bottom.get("format-selector") or {}).get("widgets") or []:
        if widget.get("type") != "vertical-text-list":
            continue
        for item in widget.get("data") or []:
            if item.get("styleId") == "bottomsheet-subtitle" and item.get("text"):
                title = item["text"]

    return RawMovie(event_code=event_code, title=title or event_code, language=language)


def parse_dates(payload: dict[str, Any]) -> list[RawDate]:
    """The date strip: which dates exist and which are open for booking."""
    dates: list[RawDate] = []
    seen: set[str] = set()
    for widget in _walk_widgets(payload, "topStickyWidgets"):
        if widget.get("type") != "horizontal-block-list":
            continue
        for item in widget.get("data") or []:
            code = str(item.get("id") or "").strip()
            if not re.fullmatch(r"\d{8}", code) or code in seen:
                continue
            seen.add(code)
            dates.append(
                RawDate(
                    date_code=code,
                    status=DATE_STYLE_MAP.get(item.get("styleId", ""), DATE_BOOKABLE),
                )
            )
    return dates


def _categories(raw: list[dict[str, Any]] | None) -> list[RawCategory]:
    categories: list[RawCategory] = []
    for cat in raw or []:
        categories.append(
            RawCategory(
                name=(cat.get("priceDesc") or cat.get("categoryName") or "").strip(),
                price=to_float(cat.get("curPrice") or cat.get("price")),
                availability=AVAIL_STATUS_MAP.get(str(cat.get("availStatus", "")), AVAIL_UNKNOWN),
                seats_avail=_int_or_none(cat.get("seatsAvail") or cat.get("availSeats")),
            )
        )
    return categories


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def best_availability(categories: list[RawCategory]) -> str:
    """A show is as bookable as its most available seat category."""
    known = [c.availability for c in categories if c.availability != AVAIL_UNKNOWN]
    if not known:
        return AVAIL_UNKNOWN
    return max(known, key=lambda a: AVAILABILITY_ORDER.get(a, -1))


def parse_shows(
    payload: dict[str, Any], *, fallback_date_code: str | None = None
) -> list[RawShow]:
    """Walk venue cards into flat `RawShow`s."""
    shows: list[RawShow] = []
    for widget in _walk_widgets(payload, "showtimeWidgets"):
        if widget.get("type") != "groupList":
            continue
        for group in widget.get("data") or []:
            if group.get("type") != "venueGroup":
                continue
            for card in group.get("data") or []:
                if card.get("type") != "venue-card":
                    continue
                venue = card.get("additionalData") or {}
                venue_code = (venue.get("venueCode") or "").strip()
                venue_name = (venue.get("venueName") or "Unknown venue").strip()

                for showtime in card.get("showtimes") or []:
                    extra = showtime.get("additionalData") or {}
                    date_code = _showtime_date_code(extra) or fallback_date_code
                    clock = (showtime.get("title") or "").strip()
                    if not date_code or not clock:
                        # Without a date and a time there is nothing to alert on.
                        continue
                    try:
                        when = show_datetime(date_code, clock)
                    except ValueError:
                        log.debug("skipping unparseable showtime %r on %s", clock, date_code)
                        continue

                    categories = _categories(extra.get("categories"))
                    prices = [c.price for c in categories if c.price is not None]
                    seats = [c.seats_avail for c in categories if c.seats_avail is not None]
                    shows.append(
                        RawShow(
                            venue_code=venue_code,
                            venue_name=venue_name,
                            show_datetime=when,
                            date_code=date_code,
                            format=extract_format(
                                showtime.get("screenAttr"), extra.get("attributes")
                            ),
                            session_id=str(extra.get("sessionId") or "") or None,
                            availability=best_availability(categories),
                            seats_avail=sum(seats) if seats else None,
                            price_min=min(prices) if prices else None,
                            price_max=max(prices) if prices else None,
                            categories=categories,
                        )
                    )
    return shows


def _showtime_date_code(extra: dict[str, Any]) -> str | None:
    for key in ("showDateCode", "dateCode"):
        value = str(extra.get(key) or "").strip()
        if re.fullmatch(r"\d{8}", value):
            return value
    cutoff = str(extra.get("cutOffDateTime") or "")
    if re.match(r"^\d{8}", cutoff):
        return cutoff[:8]
    return None


def parse_showtimes_payload(
    payload: dict[str, Any], event_code: str, *, fallback_date_code: str | None = None
) -> ShowtimesResult:
    if not isinstance(payload, dict) or "data" not in payload:
        raise ProviderError("unexpected BMS payload: no `data` key")
    return ShowtimesResult(
        movie=parse_movie(payload, event_code),
        shows=parse_shows(payload, fallback_date_code=fallback_date_code),
        dates=parse_dates(payload),
    )


# ── provider ─────────────────────────────────────────────────────────────
class BmsProvider(BaseProvider):
    name = SOURCE_BMS
    base_url = BASE_URL

    def __init__(self, client: ScraperClient | None = None) -> None:
        self.client = client or ScraperClient()

    def _headers(self, city: RawCity, event_code: str) -> dict[str, str]:
        """Mirror the headers the web app sends; BMS 400s without them."""
        return {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{BASE_URL}/movies/{city.slug}/buytickets/{event_code}/",
            "sec-ch-ua": '"Chromium";v="145", "Not:A-Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
            "x-app-code": "WEB",
            "x-region-code": city.region_code,
            "x-region-slug": city.slug,
            "x-geohash": city.geohash or "",
            "x-latitude": str(city.lat or ""),
            "x-longitude": str(city.lon or ""),
            "x-location-selection": "manual",
            "x-lsid": "",
        }

    async def get_cities(self) -> list[RawCity]:
        try:
            _, payload = await self.client.get_json(REGIONS_URL)
        except (BlockedError, ProviderError) as exc:
            log.warning("BMS region sync failed (%s); using seed cities", exc)
            return seed_cities()

        block = (payload or {}).get("BookMyShow") or {}
        cities: list[RawCity] = []
        for bucket in ("TopCities", "OtherCities"):
            for entry in block.get(bucket) or []:
                code = (entry.get("RegionCode") or "").strip()
                name = (entry.get("RegionName") or "").strip()
                if not code or not name:
                    continue
                slug = (entry.get("RegionSlug") or name).lower().replace(" ", "-")
                seed = resolve_seed_city(slug)
                cities.append(
                    RawCity(
                        region_code=code,
                        name=name,
                        slug=slug,
                        lat=to_float(entry.get("Lat")),
                        lon=to_float(entry.get("Long")),
                        # The regions endpoint carries no geohash; keep the
                        # seeded one where we have it, it is only a hint.
                        geohash=seed.geohash if seed else None,
                        aliases=[a for a in (entry.get("Alias") or []) if isinstance(a, str)],
                    )
                )
        return cities or seed_cities()

    async def get_venues(self, city: RawCity) -> list[RawVenue]:
        _, payload = await self.client.get_json(
            VENUES_URL,
            params={"regionCode": city.region_code, "eventType": "MT"},
            headers={"Referer": f"{BASE_URL}/{city.slug}/movies"},
        )
        venues: list[RawVenue] = []
        for entry in ((payload or {}).get("BookMyShow") or {}).get("arrVenue") or []:
            code = (entry.get("VenueCode") or "").strip()
            if not code:
                continue
            venues.append(
                RawVenue(
                    venue_code=code,
                    name=(entry.get("VenueName") or "").strip(),
                    lat=to_float(entry.get("VenueLatitude") or entry.get("Latitude")),
                    lon=to_float(entry.get("VenueLongitude") or entry.get("Longitude")),
                )
            )
        return venues

    async def get_showtimes(
        self, event_code: str, city: RawCity, day: date | None = None
    ) -> ShowtimesResult:
        day_code = to_date_code(day) if day else ""
        params = {
            "eventCode": event_code,
            "dateCode": day_code,
            "isDesktop": "true",
            "regionCode": city.region_code,
            "xLocationShared": "false",
            "memberId": "",
            "lsId": "",
            "subCode": "",
            "lat": str(city.lat or ""),
            "lon": str(city.lon or ""),
        }
        status, payload = await self.client.get_json(
            SHOWTIMES_URL, params=params, headers=self._headers(city, event_code)
        )
        result = parse_showtimes_payload(
            payload, event_code, fallback_date_code=day_code or None
        )
        result.http_status = status
        for show in result.shows:
            show.booking_url = self.booking_url(event_code, city, show)
        return result

    def booking_url(self, event_code: str, city: RawCity, show: RawShow | None = None) -> str:
        """Deep link to the movie's booking page, pinned to the show's date.

        A per-session seat-layout link needs a live BMS session token, so we
        send users to the date page - one tap from the seat map, and it never
        goes stale.
        """
        url = f"{BASE_URL}/movies/{city.slug}/buytickets/{event_code}"
        if show is not None and show.date_code:
            url = f"{url}/{show.date_code}"
        return url

    async def aclose(self) -> None:
        await self.client.aclose()

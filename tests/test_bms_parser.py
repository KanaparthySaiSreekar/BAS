"""BookMyShow payload parsing, URL handling and the HTTP client's manners."""

from __future__ import annotations

import copy
from datetime import time

import httpx
import pytest

from core.tz import IST, parse_clock, show_datetime
from models.shows import AVAIL_AVAILABLE, AVAIL_SOLD_OUT, AVAIL_UNKNOWN
from scrapers.base import DATE_BOOKABLE, DATE_NOT_OPEN, BlockedError, ProviderError, RawCity
from scrapers.bms import (
    BmsProvider,
    best_availability,
    parse_bms_url,
    parse_dates,
    parse_movie,
    parse_showtimes_payload,
    resolve_seed_city,
)
from scrapers.http import ScraperClient
from scrapers.normalize import (
    content_hash,
    extract_format,
    extract_language,
    norm_title,
    norm_venue,
    title_similarity,
)


# ── payload parsing ──────────────────────────────────────────────────────
def test_parses_movie_title_and_language(bms_payload):
    movie = parse_movie(bms_payload, "ET00478890")

    assert movie.title == "Dhurandhar"
    assert movie.language == "Telugu"
    assert movie.event_code == "ET00478890"


def test_parses_date_strip_including_unopened_dates(bms_payload):
    dates = parse_dates(bms_payload)

    assert [d.date_code for d in dates] == ["20260720", "20260721", "20260722"]
    assert dates[0].status == DATE_BOOKABLE
    # A greyed-out tab is a date whose booking has not opened yet - the exact
    # thing an FDFS watcher is waiting for.
    assert dates[2].status == DATE_NOT_OPEN


def test_parses_shows_with_ist_datetimes(bms_payload):
    result = parse_showtimes_payload(bms_payload, "ET00478890")

    times = sorted(s.show_datetime for s in result.shows)
    assert [t.hour for t in times] == [12, 19, 23]
    assert all(t.tzinfo is not None for t in times)
    assert times[0].utcoffset() == IST.utcoffset(times[0])


def test_extracts_format_from_noisy_screen_attributes(bms_payload):
    result = parse_showtimes_payload(bms_payload, "ET00478890")

    formats = {s.venue_code + "@" + s.show_datetime.strftime("%H%M"): s.format
               for s in result.shows}
    # "SCREEN 3 IMAX 2D DOLBY ATMOS" must resolve to IMAX 2D, not 2D.
    assert formats["AGSM@1200"] == "IMAX 2D"
    assert formats["AGSM@2330"] == "4DX"
    assert formats["RAKK@1920"] == "2D"


def test_show_availability_is_the_best_of_its_categories(bms_payload):
    result = parse_showtimes_payload(bms_payload, "ET00478890")
    by_time = {s.show_datetime.hour: s for s in result.shows}

    # DIAMOND available + PEARL sold out => the show is bookable.
    assert by_time[12].availability == AVAIL_AVAILABLE
    # Its only category is sold out.
    assert by_time[23].availability == AVAIL_SOLD_OUT


def test_price_range_spans_all_categories(bms_payload):
    result = parse_showtimes_payload(bms_payload, "ET00478890")
    by_time = {s.show_datetime.hour: s for s in result.shows}

    assert by_time[12].price_min == 60.0
    assert by_time[12].price_max == 210.0


def test_date_falls_back_to_cutoff_when_missing(bms_payload):
    """The 12:00 PM show carries only `cutOffDateTime`."""
    result = parse_showtimes_payload(bms_payload, "ET00478890")
    noon = next(s for s in result.shows if s.show_datetime.hour == 12)

    assert noon.date_code == "20260720"


def test_showtime_without_a_usable_time_is_skipped(bms_payload):
    result = parse_showtimes_payload(bms_payload, "ET00478890")

    # The fixture has a fourth entry with an empty title.
    assert len(result.shows) == 3
    assert all(s.session_id != "99999" for s in result.shows)


def test_empty_showtime_widgets_parse_to_no_shows(bms_payload):
    payload = copy.deepcopy(bms_payload)
    payload["data"]["showtimeWidgets"] = []

    result = parse_showtimes_payload(payload, "ET00478890")

    assert result.shows == []
    assert result.is_empty is True
    # Dates still parse, so "not open yet" is distinguishable from "no data".
    assert len(result.dates) == 3


def test_unrecognised_payload_raises(bms_payload):
    with pytest.raises(ProviderError, match="no `data` key"):
        parse_showtimes_payload({"unexpected": True}, "ET00478890")


def test_best_availability_ignores_unknown():
    from scrapers.base import RawCategory

    categories = [
        RawCategory(name="A", price=100.0, availability=AVAIL_UNKNOWN),
        RawCategory(name="B", price=200.0, availability=AVAIL_SOLD_OUT),
    ]

    assert best_availability(categories) == AVAIL_SOLD_OUT
    assert best_availability([]) == AVAIL_UNKNOWN


# ── URLs and cities ──────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://in.bookmyshow.com/movies/chennai/dhurandhar/buytickets/ET00478890/20260720",
            {"event_code": "ET00478890", "city_slug": "chennai", "date_code": "20260720"},
        ),
        (
            "https://in.bookmyshow.com/movies/hyderabad/dhurandhar/ET00478890",
            {"event_code": "ET00478890", "city_slug": "hyderabad", "date_code": None},
        ),
        (
            "https://in.bookmyshow.com/explore/home/mumbai",
            {"event_code": None, "city_slug": None, "date_code": None},
        ),
    ],
)
def test_parse_bms_url(url, expected):
    assert parse_bms_url(url) == expected


def test_seed_city_aliases_resolve():
    assert resolve_seed_city("bangalore").region_code == "BANG"
    assert resolve_seed_city("Delhi").region_code == "NCR"
    assert resolve_seed_city("atlantis") is None


def test_booking_url_points_at_the_shows_date(bms_payload):
    provider = BmsProvider(client=ScraperClient())
    city = resolve_seed_city("chennai")
    result = parse_showtimes_payload(bms_payload, "ET00478890")

    url = provider.booking_url("ET00478890", city, result.shows[0])

    assert url == (
        "https://in.bookmyshow.com/movies/chennai/buytickets/ET00478890/20260720"
    )


def test_provider_sends_the_headers_bms_requires():
    provider = BmsProvider(client=ScraperClient())
    headers = provider._headers(resolve_seed_city("chennai"), "ET00478890")

    # BMS 400s ("blocked through send") without its own app headers.
    assert headers["x-app-code"] == "WEB"
    assert headers["x-region-code"] == "CHEN"
    assert headers["x-region-slug"] == "chennai"
    assert headers["x-geohash"] == "tf3"
    assert "ET00478890" in headers["Referer"]


# ── normalisation ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Dhurandhar", "dhurandhar"),
        ("Dhurandhar (Telugu)", "dhurandhar"),
        ("DHURANDHAR - IMAX 2D", "dhurandhar"),
        ("Kalki 2898 AD (Re-Release) 4K", "kalki 2898 ad"),
    ],
)
def test_norm_title_folds_provider_decorations(raw, expected):
    assert norm_title(raw) == expected


def test_titles_across_providers_compare_as_similar():
    assert title_similarity("Dhurandhar (Telugu)", "Dhurandhar") == 1.0
    assert title_similarity("Dhurandhar", "Pushpa 2") < 0.5


def test_norm_venue_folds_chain_noise():
    assert norm_venue("PVR: Nexus, Koramangala") == "pvr nexus koramangala"
    assert norm_venue("AGS Cinemas: Maduravoyal") == "ags maduravoyal"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("IMAX 3D", "IMAX 3D"),
        ("SCREEN 1 - 4DX", "4DX"),
        ("2D", "2D"),
        ("", ""),
    ],
)
def test_extract_format(raw, expected):
    assert extract_format(raw) == expected


def test_extract_language_takes_the_head_of_the_header_row():
    assert extract_language("Telugu • 2D, IMAX 2D") == "Telugu"
    assert extract_language(None) is None


def test_content_hash_is_stable_and_order_independent():
    a = {"availability": "available", "price": 190.0, "cats": ["x", "y"]}
    b = {"price": 190.0, "cats": ["x", "y"], "availability": "available"}

    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash({**a, "price": 200.0})


# ── time handling ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("07:20 PM", time(19, 20)),
        ("12:00 AM", time(0, 0)),
        ("12:30 PM", time(12, 30)),
        ("11:45 pm", time(23, 45)),
        ("19:20", time(19, 20)),
    ],
)
def test_parse_clock(raw, expected):
    assert parse_clock(raw) == expected


def test_parse_clock_rejects_nonsense():
    with pytest.raises(ValueError, match="unparseable"):
        parse_clock("soon")


def test_show_datetime_is_timezone_aware():
    when = show_datetime("20260720", "07:20 PM")

    assert when.isoformat() == "2026-07-20T19:20:00+05:30"


# ── HTTP client behaviour ────────────────────────────────────────────────
async def test_client_raises_blocked_on_403(monkeypatch):
    client = ScraperClient(host_delay=0, max_retries=0)

    async def fake(url, params, headers):
        return 403, "<html>Attention Required! | Cloudflare</html>"

    monkeypatch.setattr(client, "_request_once", fake)

    with pytest.raises(BlockedError) as exc:
        await client.get_json("https://in.bookmyshow.com/api/whatever")
    assert exc.value.http_status == 403


async def test_client_treats_an_html_body_as_a_bot_wall(monkeypatch):
    client = ScraperClient(host_delay=0, max_retries=0)

    async def fake(url, params, headers):
        return 200, "<html><body>Just a moment...</body></html>"

    monkeypatch.setattr(client, "_request_once", fake)

    with pytest.raises(BlockedError, match="HTML instead of JSON"):
        await client.get_json("https://in.bookmyshow.com/api/whatever")


async def test_client_retries_transient_failures_then_succeeds(monkeypatch):
    client = ScraperClient(host_delay=0, max_retries=2)
    attempts = {"n": 0}

    async def fake(url, params, headers):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return 503, "upstream hiccup"
        return 200, '{"data": {"ok": true}}'

    monkeypatch.setattr(client, "_request_once", fake)
    monkeypatch.setattr("scrapers.http.backoff_delay", lambda *a, **k: 0)

    status, payload = await client.get_json("https://in.bookmyshow.com/api/whatever")

    assert status == 200
    assert payload == {"data": {"ok": True}}
    assert attempts["n"] == 3


async def test_client_gives_up_after_max_retries(monkeypatch):
    client = ScraperClient(host_delay=0, max_retries=1)

    async def fake(url, params, headers):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(client, "_request_once", fake)
    monkeypatch.setattr("scrapers.http.backoff_delay", lambda *a, **k: 0)

    with pytest.raises(ProviderError, match="failed after 2 attempts"):
        await client.get_text("https://in.bookmyshow.com/api/whatever")


async def test_provider_falls_back_to_seed_cities_when_blocked(monkeypatch):
    provider = BmsProvider(client=ScraperClient(host_delay=0, max_retries=0))

    async def blocked(*args, **kwargs):
        raise BlockedError("HTTP 403", 403)

    monkeypatch.setattr(provider.client, "get_json", blocked)

    cities = await provider.get_cities()

    # A blocked region sync must not leave the bot with no cities at all.
    assert any(c.region_code == "CHEN" for c in cities)


async def test_get_showtimes_normalises_and_links(monkeypatch, bms_payload):
    provider = BmsProvider(client=ScraperClient(host_delay=0))

    async def fake_get_json(url, params=None, headers=None):
        assert params["eventCode"] == "ET00478890"
        assert params["regionCode"] == "CHEN"
        return 200, bms_payload

    monkeypatch.setattr(provider.client, "get_json", fake_get_json)

    result = await provider.get_showtimes(
        "ET00478890", RawCity(region_code="CHEN", name="Chennai", slug="chennai")
    )

    assert len(result.shows) == 3
    assert result.http_status == 200
    assert all("in.bookmyshow.com" in s.booking_url for s in result.shows)

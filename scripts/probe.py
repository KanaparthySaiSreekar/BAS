"""Live smoke test against BookMyShow. Run this first, on the box that will scrape.

    python -m scripts.probe --url "https://in.bookmyshow.com/movies/chennai/dhurandhar/ET00478890"
    python -m scripts.probe --event ET00478890 --city chennai --date 20260720

It prints what the adapter actually parsed, so you can tell three failure
modes apart without reading any code:

* **blocked**  - the IP or TLS fingerprint is walled off. Try it from a
  residential connection, or install the `impersonate` extra and set
  `SCRAPE_IMPERSONATE=true`.
* **no shows** - the request worked but booking has not opened for that date.
* **parse drift** - a 200 with shows we cannot read means BookMyShow moved
  the widget tree; re-capture it per docs/CAPTURE.md.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from core.logging import setup_logging
from core.tz import parse_date_code
from scrapers.base import BlockedError, ProviderError
from scrapers.bms import BmsProvider, parse_bms_url, resolve_seed_city
from scrapers.http import ScraperClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe BookMyShow for showtimes")
    parser.add_argument("--url", help="A BookMyShow movie URL to read codes from")
    parser.add_argument("--event", help="Event code, e.g. ET00478890")
    parser.add_argument("--city", default="chennai", help="City slug, e.g. hyderabad")
    parser.add_argument("--date", help="Date code YYYYMMDD (default: whatever BMS shows)")
    parser.add_argument(
        "--impersonate",
        action="store_true",
        help="Use curl_cffi Chrome impersonation (needs the 'impersonate' extra)",
    )
    return parser


async def main() -> int:
    setup_logging("INFO")
    args = build_parser().parse_args()

    event_code, city_slug, date_code = args.event, args.city, args.date
    if args.url:
        parsed = parse_bms_url(args.url)
        event_code = event_code or parsed["event_code"]
        city_slug = parsed["city_slug"] or city_slug
        date_code = date_code or parsed["date_code"]

    if not event_code:
        print("Need an event code: pass --event ET######## or --url <movie link>")
        return 2

    city = resolve_seed_city(city_slug)
    if city is None:
        print(f"Unknown city slug {city_slug!r}. Known: chennai, mumbai, delhi-ncr, "
              "bengaluru, hyderabad, kolkata, pune, kochi")
        return 2

    day = parse_date_code(date_code) if date_code else None
    provider = BmsProvider(client=ScraperClient(impersonate=args.impersonate or None))

    print(f"→ {event_code} in {city.name} ({city.region_code})"
          f"{f' on {date_code}' if date_code else ''}\n")
    try:
        result = await provider.get_showtimes(event_code, city, day)
    except BlockedError as exc:
        print(f"BLOCKED: {exc}")
        print("\nThis is the expected failure from a datacenter IP. Options:")
        print("  1. run from a residential connection (your homelab)")
        print("  2. pip install -e '.[impersonate]' && re-run with --impersonate")
        return 1
    except ProviderError as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        await provider.aclose()

    print(f"Movie:  {result.movie.title}  [{result.movie.language or 'language unknown'}]")
    print(f"Dates:  {', '.join(f'{d.date_code}({d.status})' for d in result.dates) or 'none'}")
    print(f"Shows:  {len(result.shows)}\n")

    for show in sorted(result.shows, key=lambda s: (s.venue_name, s.show_datetime)):
        price = (
            f"₹{show.price_min:.0f}-{show.price_max:.0f}"
            if show.price_min is not None
            else "price n/a"
        )
        print(
            f"  {show.show_datetime:%a %d %b %I:%M %p}  "
            f"{show.format or '-':<10} {show.availability:<13} {price:<12} "
            f"{show.venue_name}"
        )

    if not result.shows:
        print("  (no shows - either booking has not opened, or the parser has drifted)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

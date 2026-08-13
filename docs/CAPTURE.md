# Capturing provider endpoints

Neither BookMyShow nor District publishes an API. Both are consumed by their
own web and mobile apps over private JSON endpoints, which change without
notice. This is how to (re-)capture them.

You need this in two situations:

1. **A parser stopped finding shows.** The request still returns 200 but
   `scripts/probe.py` prints `Shows: 0` for a film you can see on the site.
   The widget tree moved.
2. **You are wiring up District**, whose endpoint is not in this repo because
   it has never been published anywhere.

---

## 1. BookMyShow (already captured)

The adapter in `scrapers/bms.py` uses:

```http
GET https://in.bookmyshow.com/api/movies-data/v4/showtimes-by-event/primary-dynamic
    ?eventCode=ET00478890
    &dateCode=20260720          # optional; omit for "whatever BMS shows"
    &regionCode=CHEN
    &isDesktop=true
    &xLocationShared=false
    &lat=13.056&lon=80.206
    &memberId=&lsId=&subCode=

Accept: application/json, text/plain, */*
Referer: https://in.bookmyshow.com/movies/chennai/buytickets/ET00478890/
User-Agent: Mozilla/5.0 (Macintosh; ...) Chrome/145.0.0.0 Safari/537.36
x-app-code: WEB
x-region-code: CHEN
x-region-slug: chennai
x-geohash: tf3
x-latitude: 13.056
x-longitude: 80.206
x-location-selection: manual
x-lsid:
```

The `x-*` headers are not optional. Without them the endpoint answers

```json
{"statusCode":400,"errcode":"0xa","description":"blocked through send"}
```

which looks like a ban but is really a malformed request.

### Response shape

The payload is a widget tree, not a domain object:

| What | Where |
| --- | --- |
| Movie title | `data.bottomSheetData["format-selector"].widgets[].data[]` where `styleId == "bottomsheet-subtitle"` |
| Language | `data.topStickyWidgets[]` type `horizontal-text-list` → the component text containing `•` |
| Date strip | `data.topStickyWidgets[]` type `horizontal-block-list` → `item.id` is the date code, `item.styleId` is `date-selected` / `date-default` / `date-disabled` |
| Venues | `data.showtimeWidgets[]` type `groupList` → `venueGroup` → `venue-card` → `additionalData.venueCode` / `venueName` |
| Showtimes | `venue-card.showtimes[]` → `title` (e.g. `07:20 PM`), `screenAttr` |
| Session detail | `showtime.additionalData` → `sessionId`, `showDateCode` (or `cutOffDateTime`), `showTimeCode`, `attributes` |
| Seats | `additionalData.categories[]` → `priceDesc`, `curPrice`, `availStatus` |

`availStatus` is a digit-as-string:

| Value | Meaning | Normalised to |
| --- | --- | --- |
| `"0"` | Sold out | `sold_out` |
| `"1"` | Almost full | `almost_full` |
| `"2"` | Filling fast | `filling_fast` |
| `"3"` | Available | `available` |

A `date-disabled` tab means booking has not opened for that date yet — that
transition is what `booking_open` alerts fire on.

---

## 2. Re-capturing from Chrome DevTools

1. Open the movie's booking page, e.g.
   `https://in.bookmyshow.com/movies/chennai/dhurandhar/buytickets/ET00478890`.
2. DevTools → **Network** → filter **Fetch/XHR**.
3. Pick a city, click a date, then a showtime. Watch for requests whose path
   contains `showtimes`, `venue`, `session`, `quickbook`, `movies-data`, or
   `graphql`.
4. Right-click the interesting one → **Copy → Copy as cURL**. That gives you
   the exact host, path, query params and headers, including anything
   `Authorization`-shaped.
5. Save the response body to `tests/fixtures/` and write a parser test against
   it before touching the adapter. Every parser in this repo is a pure
   function over a recorded payload for exactly this reason.

### Mobile apps

The Android apps often expose cleaner JSON than the web:

1. Run **mitmproxy** (or HTTP Toolkit) and point the phone's Wi-Fi proxy at it.
2. Install the mitm CA certificate on the device.
3. If the app uses **certificate pinning** — likely for District — bypass it
   with Frida/objection on a rooted device or emulator, or fall back to the
   web app.

---

## 3. District by Zomato (not captured yet)

What is confirmed is only the URL surface:

```
https://www.district.in/movies/{city}-movie-tickets
https://www.district.in/movies/{slug}-movie-tickets-{MV######}
https://www.district.in/movies/{slug}-movie-tickets-in-{city}-{MV######}
https://www.district.in/movies/cinemas-in-{city}
```

Movie ids look like `MV194537`; city slugs are human-readable (`mumbai`,
`delhi-ncr`, `bengaluru`, `hyderabad`). Images come from `b.zmtcdn.com`.

The best documentation lead is the inherited events-API doc repository
`github.com/Eternal-District/events-api-doc` (formerly
`only-much-louder/insider-api-doc`, archived September 2025), since District
absorbed Paytm Insider. Note the naming collision: the marketing CDP
"Insider" (useinsider.com) is unrelated.

### Wiring it up

`scrapers/district.py` is scaffolded so that finishing it is a small job:

1. Capture the showtimes request per the steps above.
2. Fill in `SHOWTIMES_ENDPOINT`, `SHOWTIMES_PARAMS` and `SHOWTIMES_HEADERS`.
   The params are `.format()` templates over `{movie_id}`, `{city}`, `{date}`.
3. Implement `parse_showtimes_payload` to return `ShowtimesResult`, walking
   the tree into `RawShow`s the way `scrapers/bms.py` does.
4. Save a recorded response to `tests/fixtures/district_showtimes.json` and
   mirror `tests/test_bms_parser.py`.
5. Enable the source: `UPDATE sources SET enabled = true WHERE name = 'district';`

Nothing else changes. The scheduler, matcher and notifier only ever see
normalised `RawShow`s, so District alerts start working the moment the
adapter returns them. `DistrictProvider.enabled` stays `False` until
`SHOWTIMES_ENDPOINT` is set, so an unconfigured District cannot break a
BookMyShow alert.

### Cross-provider identity

The same film and the same screen carry different names and ids on each
provider. `movie_links` and `theatre_links` exist for that mapping;
`scrapers/normalize.py` provides `norm_title`, `norm_venue` and
`title_similarity` to propose candidates, but a human should confirm them —
"Dhurandhar (Telugu)" versus "Dhurandhar" is easy, two different re-releases
of the same title are not.

---

## 4. When you are blocked rather than broken

`scripts/probe.py` tells the two apart. A `BLOCKED` result means the IP or
the TLS fingerprint is walled off, not that the parser is wrong:

* Run from a residential connection — a datacenter IP gets a Cloudflare 403
  from BookMyShow almost immediately. (The public `@TellMyShow_bot` was
  killed exactly this way.)
* `pip install -e ".[impersonate]"` and set `SCRAPE_IMPERSONATE=true`. This
  swaps httpx for `curl_cffi`, which replays Chrome's JA3/JA4 TLS and HTTP/2
  fingerprints and clears fingerprint-based blocking.
* Slow down. `SCRAPE_HOST_DELAY_S` and the adaptive scheduler exist so that
  normal operation looks nothing like a scraper.

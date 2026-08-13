# ShowTing — self-hosted movie-ticket alerts

Watch BookMyShow for the shows you care about and get a Telegram message the
moment tickets go live. Built to run on a homelab box for ₹0/month recurring:
Telegram's Bot API is free and unlimited, and the only other moving parts are
Postgres and a polite scraper.

> **Status:** MVP complete and tested — BookMyShow adapter, alert wizard,
> fan-out matcher, notifier, HTTP API, migrations, Docker deployment.
> District is scaffolded but not wired up (its API has never been published;
> see [docs/CAPTURE.md](docs/CAPTURE.md)).

---

## The one idea that matters

**Scrape once per (movie × city × date), then fan out to every alert.**

Ten thousand people watching the same blockbuster in Hyderabad cost exactly
one HTTP request, not ten thousand. Everything else — the schema, the
scheduler, the dedup guard — follows from that. A test asserts it directly:
25 watchers × 3 shows produce 75 notifications from a single provider call
(`tests/test_matcher.py::test_one_scrape_fans_out_to_many_users`).

```
alerts ─┐
        ├─► scheduler ──► targets: (movie, city, date), deduplicated
        │                    │
        │                    ▼
        │              scraper adapter ──► normalised RawShows
        │                    │
        │                    ▼
        │              snapshot + hash diff ──► events
        │                    │                  booking_open / new_show /
        │                    │                  sold_out_reopened / filling_fast
        │                    ▼
        └──────────────► matcher ──► notifications (deduped) ──► Telegram
```

---

## Quick start (development)

```bash
git clone https://github.com/KanaparthySaiSreekar/BAS.git showting && cd showting
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env          # add TELEGRAM_BOT_TOKEN from @BotFather
alembic upgrade head
python -m bot.main            # long-polling bot
python -m workers.runner      # scraper + matcher + notifier
uvicorn app.main:app --reload # HTTP API (optional in dev)
```

Before anything else, check that BookMyShow answers *from the machine that
will do the scraping*:

```bash
python -m scripts.probe --url "https://in.bookmyshow.com/movies/chennai/dhurandhar/ET00478890"
```

```
Movie:  Dhurandhar  [Telugu]
Dates:  20260720(bookable), 20260721(bookable), 20260722(not_open)
Shows:  37

  Mon 20 Jul 12:00 PM  IMAX 2D    available     ₹60-210      AGS Cinemas: Maduravoyal
  Mon 20 Jul 07:20 PM  2D         filling_fast  ₹150-190     Rakki Cinemas: OMR
```

A `BLOCKED` result is expected from a datacenter IP and means the IP or TLS
fingerprint is walled off — not that anything is broken. See
[Staying unblocked](#staying-unblocked).

## Deployment (homelab)

```bash
cp .env.example .env          # fill in tokens, set TELEGRAM_MODE=webhook
docker compose -f deploy/docker-compose.yml --env-file .env up -d
# with the tunnel:
docker compose -f deploy/docker-compose.yml --profile tunnel up -d
```

Five services from one image: `db`, `migrate` (runs once), `api`, `worker`,
and optionally `cloudflared`. The API binds to `127.0.0.1` only — the tunnel
reaches it, the LAN does not. Telegram needs a valid certificate on the
webhook URL, which Cloudflare Tunnel terminates for you: no port forwarding,
no certbot, no open ports.

Polling and webhook are mutually exclusive. Either run the `bot` service
(`--profile polling`) with `TELEGRAM_MODE=polling`, or set
`TELEGRAM_MODE=webhook` and let the API receive updates. Not both.

On a single box you can also skip the separate worker with
`RUN_WORKERS_IN_API=true`, though keeping them apart means a blocked scraper
can never take the bot down with it.

---

## Using the bot

| Command | What it does |
| --- | --- |
| `/start` | Register and see what the bot does |
| `/new` | The alert wizard |
| `/myalerts` | List alerts, with inline pause / delete |
| `/help` | How it works |
| `/deleteme` | Erase your account and everything derived from it |

The wizard walks **city → movie → theatre → format → date → showtime →
triggers**. Every step has an explicit *Any* option, which is stored as a
`NULL` — that is how "All theatres" works, and it is what lets one rule cover
a whole city.

The fastest way in is pasting a BookMyShow link. It carries the provider's own
event code, so there is no search and no fuzzy matching to get wrong, and it
works for films the system has never seen.

### Triggers

| Trigger | Fires when |
| --- | --- |
| `booking_open` | A date that had no shows at all now has some — the FDFS moment |
| `new_show` | An extra screening appears on an already-live date |
| `sold_out_reopened` | A sold-out show becomes bookable again (returns, released blocks) |
| `filling_fast` | Availability degrades from available to filling fast / almost full |

Late-night windows wrap midnight properly: asking for 11pm–2am matches a
12:15 AM show, which is exactly what FDFS watchers want.

---

## How the BookMyShow adapter works

BMS publishes no official API. Its web app talks to a private JSON endpoint
that answers ordinary HTTPS requests carrying the headers the browser sends:

```
GET /api/movies-data/v4/showtimes-by-event/primary-dynamic
    ?eventCode=ET00478890&dateCode=20260720&regionCode=CHEN&...
    x-app-code: WEB
    x-region-code / x-region-slug / x-geohash / x-latitude / x-longitude
```

Those `x-*` headers are not optional — without them the endpoint returns
`{"errcode":"0xa","description":"blocked through send"}`, which looks like a
ban but is just a malformed request.

The response is a widget tree rather than a domain object, so all of the
tree-walking lives in pure functions (`parse_movie`, `parse_dates`,
`parse_shows`) that are tested against a recorded payload with no network
involved. When BMS moves the tree, one test file tells you exactly what broke.
Full field map: [docs/CAPTURE.md](docs/CAPTURE.md).

### Adding District

`scrapers/district.py` is scaffolded with everything that can be written
without the endpoint — URL/ID parsing, city slugs, deep links — and exactly
one gap: `SHOWTIMES_ENDPOINT` and `parse_showtimes_payload`. Capture the
request, fill those in, enable the source, and District alerts work: the
scheduler, matcher and notifier only ever see normalised shows and never
learn which provider they came from.

### Staying unblocked

BookMyShow sits behind CDN-level protection, and IP blocking is real — the
public `@TellMyShow_bot` was killed exactly this way. The defences here:

- **Adaptive polling.** 30s inside the midnight drop window, 2 minutes for
  today, 5 for the next two days, 15 otherwise. Normal operation does not
  look like a scraper.
- **Per-host delay** and jittered exponential backoff on every retry.
- **Blocked ≠ error.** A 403 parks that target for 30 minutes
  (`SCRAPE_BLOCK_BACKOFF_S`) instead of retrying. Asking again immediately is
  how an IP gets banned outright.
- **HTML where JSON was promised** is treated as a bot wall, not a parse bug.
- **TLS impersonation** when needed: `pip install -e ".[impersonate]"` and
  `SCRAPE_IMPERSONATE=true` swaps httpx for `curl_cffi`, replaying Chrome's
  JA3/JA4 fingerprint.

---

## HTTP API

The dashboard is designed to run as a **Telegram Mini App**, so it
authenticates with the signed `initData` blob Telegram already gives the
browser — no passwords, no email flow, no session store. Clients send
`Authorization: tma <initData>`; the server verifies the HMAC against the bot
token and rejects anything tampered with, signed by another token, or older
than a day.

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/healthz` | Liveness + database |
| `GET` | `/api/cities` | Seeds the built-in city list if empty |
| `GET` | `/api/movies?q=` | Title search |
| `GET` | `/api/theatres?city_id=&movie_id=` | Venues, optionally only those showing a film |
| `GET` | `/api/formats?city_id=&movie_id=` | Formats actually seen (2D, IMAX 2D, 4DX…) |
| `GET/POST` | `/api/alerts` | List / create (quota enforced, `409` when full) |
| `PATCH/DELETE` | `/api/alerts/{id}` | Owner-scoped; other users get `404` |
| `GET` | `/api/alerts/log` | Recent notifications |
| `GET` | `/api/admin/stats`, `/api/admin/scrape_runs` | Requires `X-Admin-Token` |
| `POST` | `/telegram/webhook` | Verifies Telegram's secret-token header |

---

## Layout

```
app/         FastAPI: routers, schemas, Mini App auth
bot/         aiogram: FSM wizard, commands, message rendering
core/        config, IST time, rate limiting, DB engine, logging
models/      SQLAlchemy models (Postgres, with SQLite variants for tests)
scrapers/    provider interface, BMS adapter, District scaffold, HTTP client
services/    alert + catalog use-cases shared by the bot and the API
workers/     ingest/diff, matcher, notifier, scheduler, runner loop
alembic/     migrations
deploy/      Dockerfile, compose stack, cloudflared config
scripts/     probe.py - live smoke test
tests/       121 tests, no network and no Postgres required
```

`services/` is an addition to the original plan: both the bot and the API
create alerts, and quota rules, wildcard semantics and the erasure path
should exist in exactly one place.

---

## Testing

```bash
pytest              # 121 tests, ~12s, no services needed
ruff check .
```

Everything runs against in-memory SQLite with an injected fake provider. The
suite covers the parts that are expensive to get wrong:

- **Parsers** against a recorded payload — format extraction from noisy
  strings, availability roll-up, `cutOffDateTime` date fallback, IST datetimes.
- **Diffing** — booking-open vs new-show, idempotent re-ingest, snapshots
  written only on real change, sold-out reopening.
- **Matching** — every wildcard, midnight-wrapping time windows, horizon
  clamping, cross-user isolation, and the fan-out economics.
- **Dedup** — replaying identical events queues nothing the second time.
- **Delivery** — rate limiting, blocked users, HTML escaping of hostile
  provider text, one bad send not stopping a batch.
- **Auth** — tampered, foreign-signed and expired `initData` all rejected.
- **Migrations** — the migration's tables, columns, constraints and indexes
  are compared against the models, so drift fails the build rather than
  production.

Three real bugs were caught this way while building: `theatre_id IN (NULL, x)`
silently dropping every "All theatres" alert (SQL `NULL IN` is never true), a
lazy relationship access raising `MissingGreenlet` under asyncio, and a
unique-index/unique-constraint mismatch between the migration and the models.

---

## Configuration

Everything is environment-driven; see [.env.example](.env.example). The knobs
worth knowing:

| Variable | Default | Why you would change it |
| --- | --- | --- |
| `TELEGRAM_MODE` | `polling` | `webhook` in production |
| `SCRAPE_HORIZON_DAYS` | `10` | How far ahead open-ended alerts look |
| `DROP_WINDOW_START/END` | `23:45`/`00:30` | When ticket drops actually happen |
| `DROP_WINDOW_INTERVAL_S` | `30` | Aggressiveness during a drop |
| `SCRAPE_IMPERSONATE` | `false` | Turn on when BMS starts 403ing |
| `SCRAPE_BLOCK_BACKOFF_S` | `1800` | How long a blocked target sleeps |
| `NOTIFY_RATE_PER_S` | `25` | Telegram's ceiling is ~30/s |
| `DEFAULT_ALERT_QUOTA` | `5` | Alerts per user |
| `ADMIN_API_TOKEN` | *(empty)* | Empty disables `/api/admin/*` entirely |

---

## Roadmap

**Shipped (MVP).** BMS adapter, alert wizard, fan-out matching, adaptive
polling, dedup, Telegram delivery, quotas, HTTP API, migrations, Docker.

**Next (v1).** District adapter once captured; cross-provider movie/theatre
linking (tables and similarity helpers are already there); a React or Mini App
dashboard; email and [ntfy](https://ntfy.sh) as backup channels.

**Later (v2).** Price-drop alerts, multi-city rules, language and screen-type
filters, and the peer ticket marketplace. WhatsApp stays out: its only
compliant path charges per business-initiated template message
(India marketing ≈ ₹0.86, utility ≈ ₹0.12), and the unofficial libraries get
numbers permanently banned. Telegram is free and unlimited — ship there.

---

## Legal and privacy

This is an unofficial tool, unaffiliated with BookMyShow or District.

- It reads **publicly visible showtime facts** — title, venue, time, format,
  availability, price band — and does not copy a provider's database
  wholesale. Bulk-copying a listings database is what got the defendant
  permanently restrained in *OLX India v. Padawan* (Delhi High Court).
- Every notification **deep-links to the provider's own booking page**. The
  goal is to send people to buy tickets, not to intercept them.
- Volumes are low and polite by construction: adaptive intervals, per-host
  delays, aggressive caching, hard backoff when told no.
- **Personal data is minimal** — a Telegram ID, an optional username, and
  your alert rules. `/deleteme` erases the account, its alerts, notifications
  and delivery logs immediately, which is the posture the DPDP Act 2023
  expects.

India has no statute squarely governing scraping, and no Indian precedent
legitimising it either; ToS and robots.txt enforceability is untested in
court. Run this at hobby scale, for yourself, and stop if you are asked to.
**This is not legal advice.**

## Credits

The BookMyShow endpoint contract was decoded with reference to
[aviiciii/bms-ticket-notifier](https://github.com/aviiciii/bms-ticket-notifier),
whose single-user checker established the v4 `showtimes-by-event` request
shape and the `availStatus` semantics this adapter builds on.

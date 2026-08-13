"""Decide what to scrape and how often.

Targets are derived from active alerts, deduplicated to (source, movie, city,
date). Polling is adaptive because the value of a fetch is wildly uneven: at
00:00 IST on a release-eve, a 30-second gap is the difference between getting
FDFS seats and not; at 3pm on a Tuesday for a film releasing next month, once
every 15 minutes is generous.

Cadence, fastest first:

* inside the midnight drop window, for a soon-ish date  -> `drop_window_interval_s`
* the show date is today                                -> 2 minutes
* the show date is within 2 days                        -> 5 minutes
* everything else                                       -> `scrape_default_interval_s`

Consecutive failures multiply the interval, and a `blocked` result parks the
target for `scrape_block_backoff_s` - if BookMyShow has already said no,
asking again immediately is how an IP gets banned outright.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.logging import get_logger
from core.tz import in_window, now_ist, parse_hhmm
from models.alerts import STATUS_ACTIVE, Alert
from models.catalog import SOURCE_BMS, City, Movie

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Target:
    """One unit of scraping work, shared by every alert that wants it."""

    source: str
    movie_id: int
    city_id: int
    day: date

    def key(self) -> str:
        return f"{self.source}:{self.movie_id}:{self.city_id}:{self.day.isoformat()}"


@dataclass
class TargetState:
    """Runtime scheduling state; lives in the worker process."""

    next_run_at: datetime
    failures: int = 0
    blocked_until: datetime | None = None
    last_run_at: datetime | None = None
    consecutive_empty: int = 0

    def record_success(self, now: datetime, interval: float) -> None:
        self.failures = 0
        self.blocked_until = None
        self.last_run_at = now
        self.next_run_at = now + timedelta(seconds=interval)

    def record_failure(self, now: datetime, interval: float, *, blocked: bool) -> None:
        self.failures += 1
        self.last_run_at = now
        if blocked:
            self.blocked_until = now + timedelta(seconds=settings.scrape_block_backoff_s)
            self.next_run_at = self.blocked_until
        else:
            # Exponential, capped, so a broken target degrades quietly.
            penalty = min(2**self.failures, 16)
            self.next_run_at = now + timedelta(seconds=interval * penalty)


def in_drop_window(moment: datetime | None = None) -> bool:
    """Are we in the nightly ticket-drop window (crosses midnight IST)?"""
    moment = moment or now_ist()
    return in_window(
        moment.time(),
        parse_hhmm(settings.drop_window_start),
        parse_hhmm(settings.drop_window_end),
    )


def next_interval(target_day: date, now: datetime | None = None) -> float:
    """Seconds to wait before fetching this target again."""
    now = now or now_ist()
    days_out = (target_day - now.date()).days

    if in_drop_window(now) and days_out <= 3:
        interval = float(settings.drop_window_interval_s)
    elif days_out <= 0:
        interval = 120.0
    elif days_out <= 2:
        interval = 300.0
    else:
        interval = float(settings.scrape_default_interval_s)

    return max(interval, float(settings.scrape_min_interval_s))


def expand_alert_dates(
    alert: Alert, *, today: date | None = None, horizon_days: int | None = None
) -> list[date]:
    """The dates one alert needs watched, clamped to the scrape horizon."""
    today = today or now_ist().date()
    horizon = horizon_days if horizon_days is not None else settings.scrape_horizon_days
    last = today + timedelta(days=horizon)

    start = max(alert.date_from or today, today)
    end = min(alert.date_to or last, last)
    if start > end:
        return []
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


async def build_targets(
    session: AsyncSession, *, today: date | None = None
) -> list[Target]:
    """Collapse every active alert into a deduplicated work list."""
    today = today or now_ist().date()
    alerts = (
        (await session.execute(select(Alert).where(Alert.status == STATUS_ACTIVE)))
        .scalars()
        .all()
    )

    targets: set[Target] = set()
    for alert in alerts:
        source = alert.source_pref or SOURCE_BMS
        for day in expand_alert_dates(alert, today=today):
            targets.add(
                Target(
                    source=source, movie_id=alert.movie_id, city_id=alert.city_id, day=day
                )
            )
    return sorted(targets, key=lambda t: (t.day, t.movie_id, t.city_id))


@dataclass
class ScheduleBook:
    """Tracks when each target may next run."""

    states: dict[str, TargetState] = field(default_factory=dict)

    def due(self, targets: list[Target], now: datetime | None = None) -> list[Target]:
        now = now or now_ist()
        ready: list[Target] = []
        live_keys = set()
        for target in targets:
            key = target.key()
            live_keys.add(key)
            state = self.states.get(key)
            if state is None:
                # A brand-new target is always fetched at once: it usually
                # means a user just created an alert and is watching.
                self.states[key] = TargetState(next_run_at=now)
                ready.append(target)
            elif state.next_run_at <= now:
                ready.append(target)

        # Forget targets nobody is watching any more.
        for stale in set(self.states) - live_keys:
            del self.states[stale]
        return ready

    def record(
        self, target: Target, *, status: str, now: datetime | None = None
    ) -> None:
        now = now or now_ist()
        state = self.states.setdefault(target.key(), TargetState(next_run_at=now))
        interval = next_interval(target.day, now)
        if status == "blocked":
            state.record_failure(now, interval, blocked=True)
        elif status == "error":
            state.record_failure(now, interval, blocked=False)
        else:
            state.record_success(now, interval)
            state.consecutive_empty = state.consecutive_empty + 1 if status == "empty" else 0


async def resolve_target(
    session: AsyncSession, target: Target
) -> tuple[Movie, City] | None:
    """Load the catalog rows a target refers to, or None if they vanished."""
    movie = await session.get(Movie, target.movie_id)
    city = await session.get(City, target.city_id)
    if movie is None or city is None:
        log.warning("dropping target %s: movie or city missing", target.key())
        return None
    return movie, city

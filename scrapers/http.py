"""A polite, retrying HTTP client for the scrapers.

Two backends behind one interface:

* **httpx** (default) - fine while providers answer plain requests.
* **curl_cffi** (optional `impersonate` extra) - replays Chrome's TLS/JA3 and
  HTTP2 fingerprints. Switch to it via `SCRAPE_IMPERSONATE=true` the day
  BookMyShow starts returning Cloudflare 403s to ordinary clients.

Both honour a per-host delay, rotate User-Agents, back off exponentially, and
raise `BlockedError` when the far end walls us off, so the scheduler can put
the target to sleep instead of hammering a host that has already said no.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any
from urllib.parse import urlsplit

import httpx

from core.config import settings
from core.logging import get_logger
from core.ratelimit import PerKeyLimiter, backoff_delay
from scrapers.base import BlockedError, ProviderError

log = get_logger(__name__)

# Real desktop Chrome strings; the version must stay consistent with the
# sec-ch-ua header a provider may cross-check.
USER_AGENTS = [
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
    ),
]

BLOCKED_STATUSES = {401, 403, 429}
RETRY_STATUSES = {408, 425, 500, 502, 503, 504}


def pick_user_agent() -> str:
    return random.choice(USER_AGENTS)


class ScraperClient:
    """Shared HTTP surface for all providers."""

    def __init__(
        self,
        *,
        timeout: float | None = None,
        host_delay: float | None = None,
        max_retries: int | None = None,
        impersonate: bool | None = None,
    ) -> None:
        self.timeout = timeout if timeout is not None else settings.scrape_timeout_s
        self.max_retries = (
            max_retries if max_retries is not None else settings.scrape_max_retries
        )
        self.impersonate = (
            impersonate if impersonate is not None else settings.scrape_impersonate
        )
        self._host_limiter = PerKeyLimiter(
            host_delay if host_delay is not None else settings.scrape_host_delay_s
        )
        self._httpx: httpx.AsyncClient | None = None
        self._curl: Any = None

    # ── backends ─────────────────────────────────────────────────────
    async def _get_httpx(self) -> httpx.AsyncClient:
        if self._httpx is None:
            self._httpx = httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
                headers={"Accept-Language": "en-US,en;q=0.9"},
            )
        return self._httpx

    def _get_curl(self) -> Any:
        if self._curl is None:
            try:
                from curl_cffi import requests as curl_requests
            except ImportError as exc:  # pragma: no cover - depends on extras
                raise ProviderError(
                    "SCRAPE_IMPERSONATE is on but curl_cffi is missing; "
                    "install the 'impersonate' extra"
                ) from exc
            self._curl = curl_requests.AsyncSession(
                timeout=self.timeout, impersonate=settings.scrape_impersonate_profile
            )
        return self._curl

    async def _request_once(
        self, url: str, params: dict[str, Any] | None, headers: dict[str, str]
    ) -> tuple[int, str]:
        """Return (status_code, body_text) without interpreting either."""
        if self.impersonate:
            session = self._get_curl()
            resp = await session.get(url, params=params, headers=headers)
            return resp.status_code, resp.text
        client = await self._get_httpx()
        resp = await client.get(url, params=params, headers=headers)
        return resp.status_code, resp.text

    # ── public API ───────────────────────────────────────────────────
    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        """GET and parse JSON, retrying transient failures.

        Raises `BlockedError` on 401/403/429 and `ProviderError` when the
        response is not JSON or all retries are exhausted.
        """
        status, text = await self.get_text(url, params=params, headers=headers)
        import json

        try:
            return status, json.loads(text)
        except (ValueError, TypeError) as exc:
            snippet = (text or "")[:200].replace("\n", " ")
            # An HTML body where JSON was promised is almost always an
            # interstitial bot wall rather than a genuine parse failure.
            if "<html" in (text or "")[:500].lower():
                raise BlockedError(
                    f"{url} returned HTML instead of JSON (bot wall?): {snippet}", status
                ) from exc
            raise ProviderError(f"{url} returned non-JSON body: {snippet}") from exc

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        host = urlsplit(url).netloc
        merged = {"User-Agent": pick_user_agent(), **(headers or {})}
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            await self._host_limiter.acquire(host)
            try:
                status, text = await self._request_once(url, params, merged)
            except Exception as exc:  # network/TLS/timeout
                last_error = exc
                log.warning("%s attempt %d failed: %s", url, attempt + 1, exc)
            else:
                if status in BLOCKED_STATUSES:
                    # Not worth burning retries locally - the far end has
                    # decided about us, not about this request.
                    raise BlockedError(f"{url} returned HTTP {status}", status)
                if status in RETRY_STATUSES:
                    last_error = ProviderError(f"{url} returned HTTP {status}")
                    log.warning("%s attempt %d: HTTP %d", url, attempt + 1, status)
                else:
                    return status, text

            if attempt < self.max_retries:
                await asyncio.sleep(backoff_delay(attempt))

        raise ProviderError(f"{url} failed after {self.max_retries + 1} attempts: {last_error}")

    async def aclose(self) -> None:
        if self._httpx is not None:
            await self._httpx.aclose()
            self._httpx = None
        if self._curl is not None:  # pragma: no cover - depends on extras
            close = getattr(self._curl, "close", None)
            if close is not None:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            self._curl = None

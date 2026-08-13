"""Provider lookup. One shared client, one instance per provider."""

from __future__ import annotations

from models.catalog import SOURCE_BMS, SOURCE_DISTRICT
from scrapers.base import BaseProvider
from scrapers.bms import BmsProvider
from scrapers.district import DistrictProvider
from scrapers.http import ScraperClient

_PROVIDERS: dict[str, BaseProvider] = {}
_CLIENT: ScraperClient | None = None


def _client() -> ScraperClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = ScraperClient()
    return _CLIENT


def get_provider(name: str) -> BaseProvider:
    """Return (and memoise) the adapter for a source name."""
    if name not in _PROVIDERS:
        if name == SOURCE_BMS:
            _PROVIDERS[name] = BmsProvider(client=_client())
        elif name == SOURCE_DISTRICT:
            _PROVIDERS[name] = DistrictProvider(client=_client())
        else:
            raise KeyError(f"unknown provider: {name}")
    return _PROVIDERS[name]


def available_providers() -> list[str]:
    """Providers that can actually be scraped right now."""
    names = [SOURCE_BMS]
    district = get_provider(SOURCE_DISTRICT)
    if getattr(district, "enabled", False):
        names.append(SOURCE_DISTRICT)
    return names


def register_provider(provider: BaseProvider) -> None:
    """Override an adapter - used by tests to inject a fake."""
    _PROVIDERS[provider.name] = provider


async def close_providers() -> None:
    global _CLIENT
    for provider in list(_PROVIDERS.values()):
        await provider.aclose()
    _PROVIDERS.clear()
    _CLIENT = None

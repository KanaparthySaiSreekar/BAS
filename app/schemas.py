"""Pydantic request/response models for the HTTP API."""

from __future__ import annotations

from datetime import date, datetime, time

from pydantic import BaseModel, ConfigDict, Field, model_validator

from models.alerts import ALL_EVENT_TYPES, DEFAULT_EVENT_TYPES


class CityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    region_code: str
    name: str
    slug: str


class MovieOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_code: str
    title: str
    language: str | None = None
    release_date: date | None = None


class TheatreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    venue_code: str
    name: str
    city_id: int | None = None


class AlertIn(BaseModel):
    """A rule. Omitted filters mean "All" - they become NULL columns."""

    city_id: int
    movie_id: int
    theatre_id: int | None = None
    format: str | None = None
    language: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    time_from: time | None = None
    time_to: time | None = None
    alert_types: list[str] = Field(default_factory=lambda: list(DEFAULT_EVENT_TYPES))

    @model_validator(mode="after")
    def check(self) -> AlertIn:
        unknown = set(self.alert_types) - set(ALL_EVENT_TYPES)
        if unknown:
            raise ValueError(f"unknown alert types: {sorted(unknown)}")
        if not self.alert_types:
            raise ValueError("at least one alert type is required")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


class AlertPatch(BaseModel):
    status: str | None = None
    alert_types: list[str] | None = None
    theatre_id: int | None = None
    format: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    time_from: time | None = None
    time_to: time | None = None

    @model_validator(mode="after")
    def check(self) -> AlertPatch:
        if self.status is not None and self.status not in ("active", "paused"):
            raise ValueError("status must be 'active' or 'paused'")
        if self.alert_types is not None:
            unknown = set(self.alert_types) - set(ALL_EVENT_TYPES)
            if unknown:
                raise ValueError(f"unknown alert types: {sorted(unknown)}")
        return self


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    city_id: int
    movie_id: int
    theatre_id: int | None
    format: str | None
    language: str | None
    date_from: date | None
    date_to: date | None
    time_from: time | None
    time_to: time | None
    alert_types: list[str]
    status: str
    created_at: datetime | None = None
    last_fired_at: datetime | None = None
    movie_title: str = ""
    city_name: str = ""
    theatre_name: str = ""


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    alert_id: int
    show_id: int
    event_type: str
    status: str
    payload: dict
    created_at: datetime | None = None


class ScrapeRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    target: dict
    status: str
    items_found: int
    events_raised: int
    http_status: int | None
    error: str | None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class HealthOut(BaseModel):
    status: str
    database: str
    version: str = "0.1.0"

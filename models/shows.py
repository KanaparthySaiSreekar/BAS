"""Shows, availability snapshots and scrape bookkeeping."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, JSONType, TZDateTime
from models.catalog import City, Movie, Theatre

# Availability, normalised across providers. BMS ships these as availStatus
# digits ("0" sold out .. "3" available).
AVAIL_SOLD_OUT = "sold_out"
AVAIL_ALMOST_FULL = "almost_full"
AVAIL_FILLING_FAST = "filling_fast"
AVAIL_AVAILABLE = "available"
AVAIL_UNKNOWN = "unknown"

# Ordered worst -> best, so "more available than" is a plain comparison.
# `unknown` sorts below everything and never wins a max().
AVAILABILITY_ORDER = {
    AVAIL_UNKNOWN: -1,
    AVAIL_SOLD_OUT: 0,
    AVAIL_ALMOST_FULL: 1,
    AVAIL_FILLING_FAST: 2,
    AVAIL_AVAILABLE: 3,
}


class Show(Base):
    """One screening: movie x theatre x datetime x format."""

    __tablename__ = "shows"
    __table_args__ = (
        UniqueConstraint(
            "source_id",
            "movie_id",
            "theatre_id",
            "show_datetime",
            "format",
            name="uq_shows_identity",
        ),
        Index("ix_shows_movie_city_time", "movie_id", "city_id", "show_datetime"),
        Index("ix_shows_theatre_time", "theatre_id", "show_datetime"),
        Index("ix_shows_date_code", "date_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id", ondelete="CASCADE"))
    theatre_id: Mapped[int] = mapped_column(ForeignKey("theatres.id", ondelete="CASCADE"))
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"))

    show_datetime: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    date_code: Mapped[str] = mapped_column(String(8), nullable=False)
    format: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    language: Mapped[str | None] = mapped_column(String(64))
    session_id: Mapped[str | None] = mapped_column(String(32))
    booking_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")

    first_seen_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )

    movie: Mapped[Movie] = relationship(lazy="selectin")
    theatre: Mapped[Theatre] = relationship(lazy="selectin")
    city: Mapped[City] = relationship(lazy="selectin")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Show {self.movie_id}@{self.theatre_id} {self.show_datetime:%Y-%m-%d %H:%M}>"


class ShowSnapshot(Base):
    """Point-in-time availability/pricing for a show; diffed to raise events."""

    __tablename__ = "show_snapshots"
    __table_args__ = (Index("ix_show_snapshots_show_time", "show_id", "captured_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    show_id: Mapped[int] = mapped_column(ForeignKey("shows.id", ondelete="CASCADE"))
    captured_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )
    availability: Mapped[str] = mapped_column(String(16), default=AVAIL_UNKNOWN, nullable=False)
    seats_avail: Mapped[int | None] = mapped_column(Integer)
    price_min: Mapped[float | None] = mapped_column(Numeric(10, 2))
    price_max: Mapped[float | None] = mapped_column(Numeric(10, 2))
    # Per seat-category detail: [{name, price, availability}]
    categories: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    # Hash of the meaningful fields; equal hash => nothing changed.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ScrapeRun(Base):
    """One fetch of one (movie, city, date) target - the observability trail."""

    __tablename__ = "scrape_runs"
    __table_args__ = (Index("ix_scrape_runs_started", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    target: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    # ok | empty | blocked | error
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    items_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    events_raised: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)

"""Provider catalog: sources, cities, theatres, movies and cross-provider links."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, JSONType, StrListType, TimestampMixin

SOURCE_BMS = "bms"
SOURCE_DISTRICT = "district"


class Source(Base, TimestampMixin):
    """A ticketing back-end we watch (BookMyShow, District, ...)."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    base_url: Mapped[str] = mapped_column(String(255), nullable=False)
    config: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Source {self.name}>"


class City(Base, TimestampMixin):
    __tablename__ = "cities"
    __table_args__ = (
        UniqueConstraint("source_id", "region_code", name="uq_cities_source_region"),
        Index("ix_cities_slug", "slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    region_code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    # BMS sends an `x-geohash` header derived from the selected city.
    geohash: Mapped[str | None] = mapped_column(String(16))
    aliases: Mapped[list] = mapped_column(StrListType, default=list, nullable=False)

    source: Mapped[Source] = relationship(lazy="selectin")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<City {self.name} ({self.region_code})>"


class Theatre(Base, TimestampMixin):
    __tablename__ = "theatres"
    __table_args__ = (
        UniqueConstraint("source_id", "venue_code", name="uq_theatres_source_venue"),
        Index("ix_theatres_city", "city_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    venue_code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    norm_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    city_id: Mapped[int | None] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"))
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)

    city: Mapped[City | None] = relationship(lazy="selectin")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Theatre {self.name}>"


class Movie(Base, TimestampMixin):
    __tablename__ = "movies"
    __table_args__ = (
        UniqueConstraint("source_id", "event_code", name="uq_movies_source_event"),
        Index("ix_movies_norm_title", "norm_title"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    # BMS event code (ET00478890) or District movie id (MV194537).
    event_code: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    norm_title: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str | None] = mapped_column(String(64))
    release_date: Mapped[date | None] = mapped_column(Date)
    poster_url: Mapped[str | None] = mapped_column(String(512))

    source: Mapped[Source] = relationship(lazy="selectin")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Movie {self.title} ({self.event_code})>"


class MovieLink(Base, TimestampMixin):
    """Same film on two providers (BMS ET-code <-> District MV-id)."""

    __tablename__ = "movie_links"
    __table_args__ = (UniqueConstraint("movie_a_id", "movie_b_id", name="uq_movie_links_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    movie_a_id: Mapped[int] = mapped_column(ForeignKey("movies.id", ondelete="CASCADE"))
    movie_b_id: Mapped[int] = mapped_column(ForeignKey("movies.id", ondelete="CASCADE"))
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    # "manual" | "fuzzy_title" | "title+release_date"
    method: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)


class TheatreLink(Base, TimestampMixin):
    """Same screen on two providers, matched by name + geo or by hand."""

    __tablename__ = "theatre_links"
    __table_args__ = (
        UniqueConstraint("theatre_a_id", "theatre_b_id", name="uq_theatre_links_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    theatre_a_id: Mapped[int] = mapped_column(ForeignKey("theatres.id", ondelete="CASCADE"))
    theatre_b_id: Mapped[int] = mapped_column(ForeignKey("theatres.id", ondelete="CASCADE"))
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    method: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)

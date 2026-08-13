"""Users, alert rules, and the notification/delivery trail."""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, JSONType, StrListType, TimestampMixin, TZDateTime

# ── Alert event types ────────────────────────────────────────────────────
# Booking just opened for a (movie, city, date) that had nothing before.
EVENT_BOOKING_OPEN = "booking_open"
# A new screening appeared for a date that was already live.
EVENT_NEW_SHOW = "new_show"
# Sold out -> anything bookable again (returns/blocked seats released).
EVENT_SOLD_OUT_REOPENED = "sold_out_reopened"
# Availability degraded to filling fast / almost full - "book now" nudge.
EVENT_FILLING_FAST = "filling_fast"

ALL_EVENT_TYPES = (
    EVENT_BOOKING_OPEN,
    EVENT_NEW_SHOW,
    EVENT_SOLD_OUT_REOPENED,
    EVENT_FILLING_FAST,
)
DEFAULT_EVENT_TYPES = [EVENT_BOOKING_OPEN, EVENT_NEW_SHOW]

STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Telegram IDs already exceed 2^31, so this must be a bigint.
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    email: Mapped[str | None] = mapped_column(String(255))
    tz: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata", nullable=False)
    quota_max: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    alerts: Mapped[list[Alert]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )


class Alert(Base, TimestampMixin):
    """A user's rule. NULL in a filter column means "All" (the wildcard)."""

    __tablename__ = "alerts"
    __table_args__ = (
        Index("ix_alerts_fanout", "status", "city_id", "movie_id"),
        Index("ix_alerts_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source_pref: Mapped[str | None] = mapped_column(String(32))
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"))
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id", ondelete="CASCADE"))
    # NULL = any theatre / format / language.
    theatre_id: Mapped[int | None] = mapped_column(ForeignKey("theatres.id", ondelete="CASCADE"))
    format: Mapped[str | None] = mapped_column(String(64))
    language: Mapped[str | None] = mapped_column(String(64))
    # NULL date_to = "any upcoming date" up to the scrape horizon.
    date_from: Mapped[date | None] = mapped_column(Date)
    date_to: Mapped[date | None] = mapped_column(Date)
    # NULL time window = any showtime.
    time_from: Mapped[time | None] = mapped_column(Time)
    time_to: Mapped[time | None] = mapped_column(Time)
    alert_types: Mapped[list] = mapped_column(StrListType, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=STATUS_ACTIVE, nullable=False)
    last_fired_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    user: Mapped[User] = relationship(back_populates="alerts", lazy="selectin")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Alert #{self.id} user={self.user_id} movie={self.movie_id}>"


class Notification(Base):
    """A matched (alert, show, event) pair, queued for delivery.

    The unique constraint is the dedup guard: a show that flickers in and out
    of a listing can only ever produce one notification per event type, even
    across process restarts.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("alert_id", "show_id", "event_type", name="uq_notifications_dedup"),
        Index("ix_notifications_pending", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"))
    show_id: Mapped[int] = mapped_column(ForeignKey("shows.id", ondelete="CASCADE"))
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    # pending | sent | failed | skipped
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )


class DeliveryLog(Base):
    """One send attempt on one channel."""

    __tablename__ = "delivery_log"
    __table_args__ = (Index("ix_delivery_log_notification", "notification_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    notification_id: Mapped[int] = mapped_column(
        ForeignKey("notifications.id", ondelete="CASCADE")
    )
    channel: Mapped[str] = mapped_column(String(32), default="telegram", nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_msg_id: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )

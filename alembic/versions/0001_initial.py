"""Initial schema.

Revision ID: 0001_initial
Create Date: 2026-08-13

The column types come from `models.base`, so the migration and the models
agree by construction: JSONB on Postgres, JSON on SQLite.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from models.base import JSONType, StrListType, TZDateTime

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(32), nullable=False, unique=True),
        sa.Column("base_url", sa.String(255), nullable=False),
        sa.Column("config", JSONType, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "cities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("region_code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("slug", sa.String(128), nullable=False),
        sa.Column("lat", sa.Float()),
        sa.Column("lon", sa.Float()),
        sa.Column("geohash", sa.String(16)),
        sa.Column("aliases", StrListType, nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("source_id", "region_code", name="uq_cities_source_region"),
    )
    op.create_index("ix_cities_slug", "cities", ["slug"])

    op.create_table(
        "theatres",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("venue_code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("norm_name", sa.String(255), nullable=False),
        sa.Column("city_id", sa.Integer(), sa.ForeignKey("cities.id", ondelete="SET NULL")),
        sa.Column("lat", sa.Float()),
        sa.Column("lon", sa.Float()),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("source_id", "venue_code", name="uq_theatres_source_venue"),
    )
    op.create_index("ix_theatres_city", "theatres", ["city_id"])

    op.create_table(
        "movies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_code", sa.String(32), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("norm_title", sa.String(255), nullable=False),
        sa.Column("language", sa.String(64)),
        sa.Column("release_date", sa.Date()),
        sa.Column("poster_url", sa.String(512)),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("source_id", "event_code", name="uq_movies_source_event"),
    )
    op.create_index("ix_movies_norm_title", "movies", ["norm_title"])

    op.create_table(
        "movie_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "movie_a_id",
            sa.Integer(),
            sa.ForeignKey("movies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "movie_b_id",
            sa.Integer(),
            sa.ForeignKey("movies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("movie_a_id", "movie_b_id", name="uq_movie_links_pair"),
    )

    op.create_table(
        "theatre_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "theatre_a_id",
            sa.Integer(),
            sa.ForeignKey("theatres.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "theatre_b_id",
            sa.Integer(),
            sa.ForeignKey("theatres.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("theatre_a_id", "theatre_b_id", name="uq_theatre_links_pair"),
    )

    op.create_table(
        "shows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "movie_id",
            sa.Integer(),
            sa.ForeignKey("movies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "theatre_id",
            sa.Integer(),
            sa.ForeignKey("theatres.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "city_id",
            sa.Integer(),
            sa.ForeignKey("cities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("show_datetime", TZDateTime, nullable=False),
        sa.Column("date_code", sa.String(8), nullable=False),
        sa.Column("format", sa.String(64), nullable=False),
        sa.Column("language", sa.String(64)),
        sa.Column("session_id", sa.String(32)),
        sa.Column("booking_url", sa.String(512), nullable=False),
        sa.Column(
            "first_seen_at", TZDateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "last_seen_at", TZDateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "source_id",
            "movie_id",
            "theatre_id",
            "show_datetime",
            "format",
            name="uq_shows_identity",
        ),
    )
    op.create_index(
        "ix_shows_movie_city_time", "shows", ["movie_id", "city_id", "show_datetime"]
    )
    op.create_index("ix_shows_theatre_time", "shows", ["theatre_id", "show_datetime"])
    op.create_index("ix_shows_date_code", "shows", ["date_code"])

    op.create_table(
        "show_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "show_id",
            sa.Integer(),
            sa.ForeignKey("shows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("captured_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.Column("availability", sa.String(16), nullable=False),
        sa.Column("seats_avail", sa.Integer()),
        sa.Column("price_min", sa.Numeric(10, 2)),
        sa.Column("price_max", sa.Numeric(10, 2)),
        sa.Column("categories", JSONType, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
    )
    op.create_index(
        "ix_show_snapshots_show_time", "show_snapshots", ["show_id", "captured_at"]
    )

    op.create_table(
        "scrape_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target", JSONType, nullable=False),
        sa.Column("started_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", TZDateTime),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("items_found", sa.Integer(), nullable=False),
        sa.Column("events_raised", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer()),
        sa.Column("error", sa.Text()),
    )
    op.create_index("ix_scrape_runs_started", "scrape_runs", ["started_at"])

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        # Telegram IDs already exceed 2^31. Uniqueness is carried by the
        # unique index below, matching how the model declares it.
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String(64)),
        sa.Column("email", sa.String(255)),
        sa.Column("tz", sa.String(64), nullable=False),
        sa.Column("quota_max", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_users_telegram_id", "users", ["telegram_id"], unique=True)

    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_pref", sa.String(32)),
        sa.Column(
            "city_id",
            sa.Integer(),
            sa.ForeignKey("cities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "movie_id",
            sa.Integer(),
            sa.ForeignKey("movies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # NULL in these columns is the "All" wildcard.
        sa.Column("theatre_id", sa.Integer(), sa.ForeignKey("theatres.id", ondelete="CASCADE")),
        sa.Column("format", sa.String(64)),
        sa.Column("language", sa.String(64)),
        sa.Column("date_from", sa.Date()),
        sa.Column("date_to", sa.Date()),
        sa.Column("time_from", sa.Time()),
        sa.Column("time_to", sa.Time()),
        sa.Column("alert_types", StrListType, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("last_fired_at", TZDateTime),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_alerts_fanout", "alerts", ["status", "city_id", "movie_id"])
    op.create_index("ix_alerts_user", "alerts", ["user_id"])

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "alert_id",
            sa.Integer(),
            sa.ForeignKey("alerts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "show_id",
            sa.Integer(),
            sa.ForeignKey("shows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("payload", JSONType, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", TZDateTime, server_default=sa.func.now(), nullable=False),
        # The dedup guard: one notification per (alert, show, event) forever.
        sa.UniqueConstraint(
            "alert_id", "show_id", "event_type", name="uq_notifications_dedup"
        ),
    )
    op.create_index("ix_notifications_pending", "notifications", ["status", "created_at"])

    op.create_table(
        "delivery_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("provider_msg_id", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("sent_at", TZDateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_delivery_log_notification", "delivery_log", ["notification_id"])


def downgrade() -> None:
    for table in (
        "delivery_log",
        "notifications",
        "alerts",
        "users",
        "scrape_runs",
        "show_snapshots",
        "shows",
        "theatre_links",
        "movie_links",
        "movies",
        "theatres",
        "cities",
        "sources",
    ):
        op.drop_table(table)

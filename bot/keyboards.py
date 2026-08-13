"""Inline keyboards and the callback-data vocabulary."""

from __future__ import annotations

from datetime import date, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core.tz import now_ist
from models.alerts import (
    EVENT_BOOKING_OPEN,
    EVENT_FILLING_FAST,
    EVENT_NEW_SHOW,
    EVENT_SOLD_OUT_REOPENED,
)
from models.catalog import City, Movie, Theatre

# Callback prefixes. Telegram caps callback_data at 64 bytes, so these stay short.
CB_CITY = "c"
CB_MOVIE = "m"
CB_THEATRE = "t"
CB_FORMAT = "f"
CB_DATE = "d"
CB_TIME = "w"
CB_TYPE = "e"
CB_DONE = "ok"
CB_CANCEL = "x"
CB_ALERT_TOGGLE = "at"
CB_ALERT_DELETE = "ad"
CB_NEW_ALERT = "new"
CB_NOOP = "-"

ANY = "any"

TIME_WINDOWS = {
    "morning": ("🌅 Morning (6am–12pm)", "06:00", "12:00"),
    "afternoon": ("☀️ Afternoon (12pm–4pm)", "12:00", "16:00"),
    "evening": ("🌆 Evening (4pm–7pm)", "16:00", "19:00"),
    "night": ("🌃 Night (7pm–11pm)", "19:00", "23:00"),
    # The FDFS window deliberately wraps past midnight.
    "latenight": ("🌙 Late night (11pm–3am)", "23:00", "03:00"),
}

EVENT_LABELS = {
    EVENT_BOOKING_OPEN: "🎟️ Booking opens",
    EVENT_NEW_SHOW: "🆕 New show added",
    EVENT_SOLD_OUT_REOPENED: "🟢 Sold out → seats back",
    EVENT_FILLING_FAST: "🟠 Filling fast",
}


def _rows(buttons: list[InlineKeyboardButton], per_row: int) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + per_row] for i in range(0, len(buttons), per_row)]


def cancel_row() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text="✖️ Cancel", callback_data=CB_CANCEL)]


def cities_keyboard(cities: list[City]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=city.name, callback_data=f"{CB_CITY}:{city.id}")
        for city in cities
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 2), cancel_row()])


def movies_keyboard(movies: list[Movie]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=f"{movie.title}"[:60], callback_data=f"{CB_MOVIE}:{movie.id}"
        )
        for movie in movies
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 1), cancel_row()])


def theatres_keyboard(theatres: list[Theatre]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text="🎦 All theatres", callback_data=f"{CB_THEATRE}:{ANY}")
    ]
    buttons += [
        InlineKeyboardButton(text=t.name[:60], callback_data=f"{CB_THEATRE}:{t.id}")
        for t in theatres
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 1), cancel_row()])


def formats_keyboard(formats: list[str]) -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text="🎬 Any format", callback_data=f"{CB_FORMAT}:{ANY}")]
    buttons += [
        InlineKeyboardButton(text=fmt, callback_data=f"{CB_FORMAT}:{fmt}")
        for fmt in formats
        # Callback data is capped at 64 bytes; skip anything absurd.
        if len(fmt) <= 40
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 2), cancel_row()])


def dates_keyboard(days: int = 7, today: date | None = None) -> InlineKeyboardMarkup:
    today = today or now_ist().date()
    buttons = [
        InlineKeyboardButton(text="📅 Any upcoming date", callback_data=f"{CB_DATE}:{ANY}")
    ]
    for offset in range(days):
        day = today + timedelta(days=offset)
        label = "Today" if offset == 0 else "Tomorrow" if offset == 1 else f"{day:%a %d %b}"
        buttons.append(
            InlineKeyboardButton(text=label, callback_data=f"{CB_DATE}:{day.isoformat()}")
        )
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 2), cancel_row()])


def times_keyboard() -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text="🕒 Any showtime", callback_data=f"{CB_TIME}:{ANY}")]
    buttons += [
        InlineKeyboardButton(text=label, callback_data=f"{CB_TIME}:{key}")
        for key, (label, _, _) in TIME_WINDOWS.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 1), cancel_row()])


def event_types_keyboard(selected: list[str]) -> InlineKeyboardMarkup:
    """Multi-select toggles; the tick mirrors current state."""
    buttons = [
        InlineKeyboardButton(
            text=f"{'✅' if key in selected else '☐'} {label}",
            callback_data=f"{CB_TYPE}:{key}",
        )
        for key, label in EVENT_LABELS.items()
    ]
    confirm = [InlineKeyboardButton(text="✅ Create alert", callback_data=CB_DONE)]
    return InlineKeyboardMarkup(inline_keyboard=[*_rows(buttons, 1), confirm, cancel_row()])


def alert_actions_keyboard(alert_id: int, paused: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="▶️ Resume" if paused else "⏸️ Pause",
                    callback_data=f"{CB_ALERT_TOGGLE}:{alert_id}",
                ),
                InlineKeyboardButton(
                    text="🗑️ Delete", callback_data=f"{CB_ALERT_DELETE}:{alert_id}"
                ),
            ]
        ]
    )


def start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔔 Create an alert", callback_data=CB_NEW_ALERT)]
        ]
    )

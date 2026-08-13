"""Message rendering shared by the bot and the notifier."""

from __future__ import annotations

from datetime import datetime
from html import escape

from core.tz import to_ist
from models.alerts import (
    EVENT_BOOKING_OPEN,
    EVENT_FILLING_FAST,
    EVENT_NEW_SHOW,
    EVENT_SOLD_OUT_REOPENED,
    Alert,
)
from models.shows import (
    AVAIL_ALMOST_FULL,
    AVAIL_AVAILABLE,
    AVAIL_FILLING_FAST,
    AVAIL_SOLD_OUT,
)

EVENT_HEADLINES = {
    EVENT_BOOKING_OPEN: "🎟️ <b>Booking is open!</b>",
    EVENT_NEW_SHOW: "🆕 <b>New show added</b>",
    EVENT_SOLD_OUT_REOPENED: "🟢 <b>Seats are back</b>",
    EVENT_FILLING_FAST: "🟠 <b>Filling fast</b>",
}

AVAILABILITY_LABELS = {
    AVAIL_AVAILABLE: "🟢 Available",
    AVAIL_FILLING_FAST: "🟠 Filling fast",
    AVAIL_ALMOST_FULL: "🟡 Almost full",
    AVAIL_SOLD_OUT: "🔴 Sold out",
}

ANY = "Any"


def _clock(value: str | datetime) -> str:
    when = datetime.fromisoformat(value) if isinstance(value, str) else value
    return to_ist(when).strftime("%a %d %b, %I:%M %p")


def render_notification(payload: dict, event_type: str) -> str:
    """The alert card a user receives, in Telegram HTML."""
    lines = [EVENT_HEADLINES.get(event_type, "🔔 <b>Update</b>"), ""]
    lines.append(f"<b>{escape(payload.get('movie') or 'Movie')}</b>")

    bits = [payload.get("format"), payload.get("language")]
    subtitle = " · ".join(escape(b) for b in bits if b)
    if subtitle:
        lines.append(subtitle)

    lines.append("")
    lines.append(f"📍 {escape(payload.get('theatre') or '')}")
    if payload.get("city"):
        lines.append(f"🏙️ {escape(payload['city'])}")
    if payload.get("show_datetime"):
        lines.append(f"🕒 {escape(_clock(payload['show_datetime']))} IST")

    availability = payload.get("availability")
    if availability in AVAILABILITY_LABELS:
        previous = payload.get("previous_availability")
        label = AVAILABILITY_LABELS[availability]
        if previous in AVAILABILITY_LABELS:
            label = f"{AVAILABILITY_LABELS[previous]} → {label}"
        lines.append(f"💺 {label}")

    url = payload.get("booking_url")
    if url:
        lines.append("")
        lines.append(f'👉 <a href="{escape(url, quote=True)}">Book now</a>')
    return "\n".join(lines)


def render_alert(alert: Alert, *, movie: str = "", city: str = "", theatre: str = "") -> str:
    """One-line-ish summary of a rule, for /myalerts and the wizard."""
    status = "▶️" if alert.status == "active" else "⏸️"
    when = ANY
    if alert.date_from and alert.date_to:
        when = (
            f"{alert.date_from:%d %b}"
            if alert.date_from == alert.date_to
            else f"{alert.date_from:%d %b} – {alert.date_to:%d %b}"
        )
    elif alert.date_from:
        when = f"from {alert.date_from:%d %b}"

    window = ANY
    if alert.time_from or alert.time_to:
        start = alert.time_from.strftime("%I:%M %p") if alert.time_from else "00:00"
        end = alert.time_to.strftime("%I:%M %p") if alert.time_to else "23:59"
        window = f"{start} – {end}"

    return (
        f"{status} <b>{escape(movie or 'Movie')}</b> · {escape(city or ANY)}\n"
        f"   🎦 {escape(theatre or 'All theatres')} · "
        f"{escape(alert.format or ANY)} · {escape(alert.language or ANY)}\n"
        f"   📅 {escape(when)} · 🕒 {escape(window)}\n"
        f"   🔔 {escape(', '.join(alert.alert_types or []))}"
    )

"""The alert-creation wizard: city -> movie -> theatre -> format -> date -> time -> events.

Every step offers an explicit "Any" option, which becomes a NULL in the alert
row - that is how ShowTing's "All" wildcards are represented, and what lets one
rule cover a whole city.

The fastest path in is pasting a BookMyShow link: it carries the provider's own
event code, so there is no search and no fuzzy matching to get wrong.
"""

from __future__ import annotations

from datetime import date

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.keyboards import (
    ANY,
    CB_CANCEL,
    CB_CITY,
    CB_DATE,
    CB_DONE,
    CB_FORMAT,
    CB_MOVIE,
    CB_THEATRE,
    CB_TIME,
    CB_TYPE,
    TIME_WINDOWS,
    cities_keyboard,
    dates_keyboard,
    event_types_keyboard,
    formats_keyboard,
    movies_keyboard,
    theatres_keyboard,
    times_keyboard,
)
from core.db import session_scope
from core.logging import get_logger
from core.tz import parse_hhmm
from models.alerts import DEFAULT_EVENT_TYPES
from services.alerts import QuotaExceeded, create_alert, get_or_create_user
from services.catalog import (
    formats_for_movie,
    list_cities,
    movie_from_link,
    search_movies,
    theatres_for_movie,
)

log = get_logger(__name__)
router = Router(name="wizard")


class NewAlert(StatesGroup):
    city = State()
    movie = State()
    theatre = State()
    format = State()
    date = State()
    time = State()
    events = State()


async def start_wizard(message: Message, state: FSMContext) -> None:
    async with session_scope() as session:
        cities = await list_cities(session)
    await state.clear()
    await state.set_state(NewAlert.city)
    await message.answer(
        "🏙️ <b>Which city?</b>",
        reply_markup=cities_keyboard(cities),
        parse_mode="HTML",
    )


@router.callback_query(F.data == CB_CANCEL)
async def cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text("Cancelled. Send /new to start again.")
    await callback.answer()


@router.callback_query(NewAlert.city, F.data.startswith(f"{CB_CITY}:"))
async def choose_city(callback: CallbackQuery, state: FSMContext) -> None:
    city_id = int(callback.data.split(":", 1)[1])
    async with session_scope() as session:
        cities = await list_cities(session)
    city = next((c for c in cities if c.id == city_id), None)
    if city is None:
        await callback.answer("That city is no longer available.", show_alert=True)
        return

    await state.update_data(city_id=city.id, city_name=city.name)
    await state.set_state(NewAlert.movie)
    await callback.message.edit_text(
        f"🎬 <b>Which movie in {city.name}?</b>\n\n"
        "Paste the BookMyShow link for the movie, or type part of its name.\n\n"
        "<i>Tip: the link looks like</i>\n"
        "<code>in.bookmyshow.com/movies/chennai/dhurandhar/ET00478890</code>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(NewAlert.movie, F.text)
async def choose_movie(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    text = (message.text or "").strip()

    async with session_scope() as session:
        cities = await list_cities(session)
        city = next((c for c in cities if c.id == data.get("city_id")), None)
        if city is None:
            await message.answer("Something went wrong - send /new to start again.")
            await state.clear()
            return

        if "bookmyshow.com" in text or "district.in" in text:
            movie, error = await movie_from_link(session, text, city)
            if error or movie is None:
                await message.answer(error or "Could not read that link.")
                return
            await _movie_chosen(message, state, session, city.id, movie.id, movie.title)
            return

        matches = await search_movies(session, text)

    if not matches:
        await message.answer(
            "No movie by that name yet. Paste its BookMyShow link instead - "
            "that always works, even for a film we have never seen before."
        )
        return
    if len(matches) == 1:
        async with session_scope() as session:
            await _movie_chosen(
                message, state, session, data["city_id"], matches[0].id, matches[0].title
            )
        return

    await message.answer("Pick the movie:", reply_markup=movies_keyboard(matches))


@router.callback_query(NewAlert.movie, F.data.startswith(f"{CB_MOVIE}:"))
async def choose_movie_from_list(callback: CallbackQuery, state: FSMContext) -> None:
    movie_id = int(callback.data.split(":", 1)[1])
    data = await state.get_data()
    async with session_scope() as session:
        from models.catalog import Movie

        movie = await session.get(Movie, movie_id)
        if movie is None:
            await callback.answer("That movie is gone.", show_alert=True)
            return
        await _movie_chosen(
            callback.message, state, session, data["city_id"], movie.id, movie.title
        )
    await callback.answer()


async def _movie_chosen(
    message: Message,
    state: FSMContext,
    session,
    city_id: int,
    movie_id: int,
    title: str,
) -> None:
    await state.update_data(movie_id=movie_id, movie_title=title)
    await state.set_state(NewAlert.theatre)
    theatres = await theatres_for_movie(session, city_id, movie_id)
    hint = (
        "" if theatres else "\n\n<i>We have not scraped this film yet, so pick "
        "“All theatres” for now.</i>"
    )
    await message.answer(
        f"🎦 <b>{title}</b>\n\nWhich theatre?{hint}",
        reply_markup=theatres_keyboard(theatres),
        parse_mode="HTML",
    )


@router.callback_query(NewAlert.theatre, F.data.startswith(f"{CB_THEATRE}:"))
async def choose_theatre(callback: CallbackQuery, state: FSMContext) -> None:
    raw = callback.data.split(":", 1)[1]
    theatre_id = None if raw == ANY else int(raw)
    await state.update_data(theatre_id=theatre_id)
    data = await state.get_data()

    async with session_scope() as session:
        formats = await formats_for_movie(session, data["city_id"], data["movie_id"])

    await state.set_state(NewAlert.format)
    await callback.message.edit_text(
        "🎬 <b>Which format?</b>",
        reply_markup=formats_keyboard(formats),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(NewAlert.format, F.data.startswith(f"{CB_FORMAT}:"))
async def choose_format(callback: CallbackQuery, state: FSMContext) -> None:
    raw = callback.data.split(":", 1)[1]
    await state.update_data(format=None if raw == ANY else raw)
    await state.set_state(NewAlert.date)
    await callback.message.edit_text(
        "📅 <b>Which date?</b>", reply_markup=dates_keyboard(), parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(NewAlert.date, F.data.startswith(f"{CB_DATE}:"))
async def choose_date(callback: CallbackQuery, state: FSMContext) -> None:
    raw = callback.data.split(":", 1)[1]
    if raw == ANY:
        await state.update_data(date_from=None, date_to=None)
    else:
        await state.update_data(date_from=raw, date_to=raw)
    await state.set_state(NewAlert.time)
    await callback.message.edit_text(
        "🕒 <b>Which showtime?</b>", reply_markup=times_keyboard(), parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(NewAlert.time, F.data.startswith(f"{CB_TIME}:"))
async def choose_time(callback: CallbackQuery, state: FSMContext) -> None:
    raw = callback.data.split(":", 1)[1]
    if raw == ANY:
        await state.update_data(time_from=None, time_to=None)
    else:
        _, start, end = TIME_WINDOWS[raw]
        await state.update_data(time_from=start, time_to=end)

    await state.update_data(alert_types=list(DEFAULT_EVENT_TYPES))
    await state.set_state(NewAlert.events)
    await callback.message.edit_text(
        "🔔 <b>Tell me when...</b>\n\nTap to toggle, then create the alert.",
        reply_markup=event_types_keyboard(list(DEFAULT_EVENT_TYPES)),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(NewAlert.events, F.data.startswith(f"{CB_TYPE}:"))
async def toggle_event_type(callback: CallbackQuery, state: FSMContext) -> None:
    key = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("alert_types") or [])
    if key in selected:
        selected.remove(key)
    else:
        selected.append(key)
    await state.update_data(alert_types=selected)
    await callback.message.edit_reply_markup(reply_markup=event_types_keyboard(selected))
    await callback.answer()


@router.callback_query(NewAlert.events, F.data == CB_DONE)
async def confirm(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if not data.get("alert_types"):
        await callback.answer("Pick at least one trigger.", show_alert=True)
        return

    async with session_scope() as session:
        user = await get_or_create_user(
            session, callback.from_user.id, callback.from_user.username
        )
        try:
            await create_alert(
                session,
                user,
                city_id=data["city_id"],
                movie_id=data["movie_id"],
                theatre_id=data.get("theatre_id"),
                format=data.get("format"),
                date_from=_as_date(data.get("date_from")),
                date_to=_as_date(data.get("date_to")),
                time_from=_as_time(data.get("time_from")),
                time_to=_as_time(data.get("time_to")),
                alert_types=data["alert_types"],
            )
        except QuotaExceeded as exc:
            await callback.answer()
            await callback.message.edit_text(
                f"You already have {exc.limit} alerts, which is the limit. "
                "Delete one with /myalerts and try again."
            )
            await state.clear()
            return

    await state.clear()
    await callback.message.edit_text(
        f"✅ <b>Alert created</b> for <b>{data.get('movie_title', 'your movie')}</b> "
        f"in {data.get('city_name', '')}.\n\n"
        "I will message you the moment it matches. /myalerts to manage.",
        parse_mode="HTML",
    )
    await callback.answer("Alert created")


def _as_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _as_time(value: str | None):
    return parse_hhmm(value) if value else None

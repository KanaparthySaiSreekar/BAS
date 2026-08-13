"""Commands: /start, /new, /myalerts, /help, /deleteme."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.format import render_alert
from bot.keyboards import (
    CB_ALERT_DELETE,
    CB_ALERT_TOGGLE,
    CB_NEW_ALERT,
    alert_actions_keyboard,
    start_keyboard,
)
from bot.wizard import start_wizard
from core.db import session_scope
from core.logging import get_logger
from services.alerts import (
    delete_alert,
    get_alert,
    get_or_create_user,
    list_alert_views,
    purge_user,
    toggle_alert,
)

log = get_logger(__name__)
router = Router(name="commands")

WELCOME = (
    "🎬 <b>Never miss another FDFS.</b>\n\n"
    "I watch BookMyShow and message you the moment tickets for your movie go "
    "live - by city, theatre, format, date and showtime.\n\n"
    "<b>Commands</b>\n"
    "/new - create an alert\n"
    "/myalerts - view, pause or delete your alerts\n"
    "/help - how it works\n"
    "/deleteme - erase all your data\n\n"
    "<i>Unofficial and unaffiliated with BookMyShow or District. I only read "
    "publicly visible showtimes and link you to the official booking page.</i>"
)

HELP = (
    "<b>How it works</b>\n\n"
    "1. Create an alert: city → movie → theatre → format → date → showtime.\n"
    "2. Every filter has an “Any” option - that is a wildcard, so one alert can "
    "cover a whole city.\n"
    "3. I poll BookMyShow on a schedule that tightens around midnight, when "
    "tickets usually drop, and message you with a direct booking link.\n\n"
    "<b>Triggers</b>\n"
    "🎟️ Booking opens - the first shows appear for a date\n"
    "🆕 New show added - an extra screening on a live date\n"
    "🟢 Seats are back - a sold-out show frees up\n"
    "🟠 Filling fast - your show is going\n\n"
    "<b>Privacy</b>\n"
    "I store your Telegram ID and your alert rules, nothing else. /deleteme "
    "erases all of it immediately."
)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    async with session_scope() as session:
        await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await message.answer(WELCOME, parse_mode="HTML", reply_markup=start_keyboard())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP, parse_mode="HTML")


@router.message(Command("new"))
async def cmd_new(message: Message, state: FSMContext) -> None:
    async with session_scope() as session:
        await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await start_wizard(message, state)


@router.callback_query(F.data == CB_NEW_ALERT)
async def cb_new(callback: CallbackQuery, state: FSMContext) -> None:
    await start_wizard(callback.message, state)
    await callback.answer()


@router.message(Command("myalerts"))
async def cmd_myalerts(message: Message) -> None:
    async with session_scope() as session:
        user = await get_or_create_user(
            session, message.from_user.id, message.from_user.username
        )
        views = await list_alert_views(session, user.id)

    if not views:
        await message.answer(
            "You have no alerts yet. /new to create one.", reply_markup=start_keyboard()
        )
        return

    for view in views:
        await message.answer(
            render_alert(
                view.alert, movie=view.movie, city=view.city, theatre=view.theatre
            ),
            parse_mode="HTML",
            reply_markup=alert_actions_keyboard(
                view.alert.id, paused=view.alert.status != "active"
            ),
        )


@router.callback_query(F.data.startswith(f"{CB_ALERT_TOGGLE}:"))
async def cb_toggle(callback: CallbackQuery) -> None:
    alert_id = int(callback.data.split(":", 1)[1])
    async with session_scope() as session:
        user = await get_or_create_user(session, callback.from_user.id)
        alert = await get_alert(session, alert_id, user.id)
        if alert is None:
            await callback.answer("Alert not found.", show_alert=True)
            return
        await toggle_alert(session, alert)
        paused = alert.status != "active"

    await callback.message.edit_reply_markup(
        reply_markup=alert_actions_keyboard(alert_id, paused=paused)
    )
    await callback.answer("Paused" if paused else "Resumed")


@router.callback_query(F.data.startswith(f"{CB_ALERT_DELETE}:"))
async def cb_delete(callback: CallbackQuery) -> None:
    alert_id = int(callback.data.split(":", 1)[1])
    async with session_scope() as session:
        user = await get_or_create_user(session, callback.from_user.id)
        alert = await get_alert(session, alert_id, user.id)
        if alert is None:
            await callback.answer("Alert not found.", show_alert=True)
            return
        await delete_alert(session, alert)

    await callback.message.edit_text("🗑️ Alert deleted.")
    await callback.answer("Deleted")


@router.message(Command("deleteme"))
async def cmd_deleteme(message: Message, state: FSMContext) -> None:
    """DPDP-minded erasure: everything derived from this user, gone."""
    await state.clear()
    async with session_scope() as session:
        user = await get_or_create_user(session, message.from_user.id)
        await purge_user(session, user)
    await message.answer(
        "🧹 Deleted. Your alerts, notifications and account are gone.\n"
        "Send /start any time to begin again."
    )

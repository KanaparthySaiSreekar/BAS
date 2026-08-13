"""Telegram webhook endpoint.

Telegram echoes the secret we registered in the
`X-Telegram-Bot-Api-Secret-Token` header; anything else is rejected outright,
so an exposed tunnel URL alone is not enough to inject updates.
"""

from __future__ import annotations

from aiogram.types import Update
from fastapi import APIRouter, Header, HTTPException, Request, status

from core.config import settings
from core.logging import get_logger

log = get_logger(__name__)
router = APIRouter(tags=["telegram"])


@router.post(settings.webhook_path)
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str = Header(default=""),
) -> dict:
    import hmac

    secret = settings.telegram_webhook_secret
    if secret and not hmac.compare_digest(x_telegram_bot_api_secret_token, secret):
        log.warning("rejected webhook call with a bad secret token")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="bad secret token"
        )

    bot = getattr(request.app.state, "bot", None)
    dispatcher = getattr(request.app.state, "dispatcher", None)
    if bot is None or dispatcher is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="bot is not configured on this instance",
        )

    update = Update.model_validate(await request.json(), context={"bot": bot})
    # Feeding the update inline keeps ordering per chat; aiogram answers fast
    # because every handler defers its slow work to the workers.
    await dispatcher.feed_update(bot, update)
    return {"ok": True}

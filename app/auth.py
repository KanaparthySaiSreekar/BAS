"""Authentication for the HTTP API.

The dashboard is meant to run as a Telegram Mini App, so the browser already
holds a signed `initData` blob from Telegram. Verifying it gives us an
authenticated user with no passwords, no email flow and no session store:

    secret_key = HMAC_SHA256(key="WebAppData", message=bot_token)
    expected   = HMAC_SHA256(key=secret_key, message=data_check_string)

where `data_check_string` is every field except `hash`, sorted by key and
joined with newlines. This is Telegram's documented scheme.

Clients send it as `Authorization: tma <initData>`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.db import get_session
from models.alerts import User
from services.alerts import get_or_create_user

# Reject anything older than a day, so a leaked blob has a short life.
MAX_INIT_DATA_AGE_S = 24 * 60 * 60


class InvalidInitData(Exception):
    pass


def verify_init_data(
    init_data: str, bot_token: str, *, max_age_s: int = MAX_INIT_DATA_AGE_S
) -> dict:
    """Validate a Telegram Mini App `initData` string and return its fields."""
    if not init_data:
        raise InvalidInitData("empty initData")
    if not bot_token:
        raise InvalidInitData("bot token is not configured")

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        raise InvalidInitData("no hash in initData")

    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected, received_hash):
        raise InvalidInitData("signature mismatch")

    auth_date = int(pairs.get("auth_date", "0") or 0)
    if max_age_s and (time.time() - auth_date) > max_age_s:
        raise InvalidInitData("initData has expired")

    user_field = pairs.get("user")
    if user_field:
        try:
            pairs["user"] = json.loads(user_field)
        except json.JSONDecodeError as exc:
            raise InvalidInitData("user field is not valid JSON") from exc
    return pairs


async def current_user(
    authorization: str = Header(default=""),
    session: AsyncSession = Depends(get_session),
) -> User:
    """FastAPI dependency: the Mini App user behind this request."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "tma" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="expected 'Authorization: tma <initData>'",
            headers={"WWW-Authenticate": "tma"},
        )
    try:
        fields = verify_init_data(token, settings.telegram_bot_token)
    except InvalidInitData as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
        ) from exc

    user_info = fields.get("user") or {}
    telegram_id = user_info.get("id")
    if not telegram_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="initData has no user"
        )
    return await get_or_create_user(session, int(telegram_id), user_info.get("username"))


async def require_admin(x_admin_token: str = Header(default="")) -> None:
    """Guard for the operational endpoints."""
    expected = settings.admin_api_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ADMIN_API_TOKEN is not configured",
        )
    if not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="bad admin token"
        )

"""Alert CRUD for the dashboard / Mini App."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.schemas import AlertIn, AlertOut, AlertPatch, NotificationOut
from core.db import get_session
from models.alerts import User
from services.alerts import (
    QuotaExceeded,
    create_alert,
    delete_alert,
    get_alert,
    list_alert_views,
    recent_notifications,
)

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertOut])
async def list_alerts(
    user: User = Depends(current_user), session: AsyncSession = Depends(get_session)
) -> list[AlertOut]:
    views = await list_alert_views(session, user.id)
    return [
        AlertOut(
            **{
                **AlertOut.model_validate(view.alert).model_dump(),
                "movie_title": view.movie,
                "city_name": view.city,
                "theatre_name": view.theatre,
            }
        )
        for view in views
    ]


@router.post("", response_model=AlertOut, status_code=status.HTTP_201_CREATED)
async def add_alert(
    payload: AlertIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> AlertOut:
    try:
        alert = await create_alert(session, user, **payload.model_dump())
    except QuotaExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"alert quota of {exc.limit} reached",
        ) from exc
    return AlertOut.model_validate(alert)


@router.patch("/{alert_id}", response_model=AlertOut)
async def update_alert(
    alert_id: int,
    payload: AlertPatch,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> AlertOut:
    alert = await get_alert(session, alert_id, user.id)
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such alert")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(alert, field, value)
    await session.flush()
    return AlertOut.model_validate(alert)


@router.delete("/{alert_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_alert(
    alert_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    alert = await get_alert(session, alert_id, user.id)
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such alert")
    await delete_alert(session, alert)


@router.get("/log", response_model=list[NotificationOut])
async def alert_log(
    limit: int = 20,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> list[NotificationOut]:
    rows = await recent_notifications(session, user.id, limit=min(limit, 100))
    return [NotificationOut.model_validate(row) for row in rows]

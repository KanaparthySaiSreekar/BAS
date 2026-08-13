"""Operational endpoints: scrape health and manual triggers."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import require_admin
from app.schemas import ScrapeRunOut
from core.db import get_session
from models.alerts import Alert, Notification, User
from models.shows import ScrapeRun, Show

router = APIRouter(
    prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


@router.get("/scrape_runs", response_model=list[ScrapeRunOut])
async def scrape_runs(
    limit: int = Query(default=50, le=200),
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[ScrapeRunOut]:
    query = select(ScrapeRun).order_by(ScrapeRun.started_at.desc()).limit(limit)
    if status:
        query = query.where(ScrapeRun.status == status)
    rows = (await session.execute(query)).scalars().all()
    return [ScrapeRunOut.model_validate(row) for row in rows]


@router.get("/stats")
async def stats(session: AsyncSession = Depends(get_session)) -> dict:
    """A glanceable health summary for the dashboard or Uptime Kuma."""

    async def count(model) -> int:
        return (await session.execute(select(func.count(model.id)))).scalar_one()

    blocked = (
        await session.execute(
            select(func.count(ScrapeRun.id)).where(ScrapeRun.status == "blocked")
        )
    ).scalar_one()
    pending = (
        await session.execute(
            select(func.count(Notification.id)).where(Notification.status == "pending")
        )
    ).scalar_one()

    return {
        "users": await count(User),
        "alerts": await count(Alert),
        "shows": await count(Show),
        "notifications": await count(Notification),
        "notifications_pending": pending,
        "scrape_runs": await count(ScrapeRun),
        "scrape_runs_blocked": blocked,
    }

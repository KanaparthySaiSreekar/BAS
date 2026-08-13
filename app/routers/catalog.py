"""Public catalog lookups that power the alert form."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import CityOut, MovieOut, TheatreOut
from core.db import get_session
from services.catalog import (
    formats_for_movie,
    list_cities,
    search_movies,
    theatres_for_movie,
    theatres_in_city,
)

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/cities", response_model=list[CityOut])
async def get_cities(session: AsyncSession = Depends(get_session)) -> list[CityOut]:
    return [CityOut.model_validate(city) for city in await list_cities(session)]


@router.get("/movies", response_model=list[MovieOut])
async def get_movies(
    q: str = Query(min_length=1, description="Title fragment"),
    limit: int = Query(default=10, le=50),
    session: AsyncSession = Depends(get_session),
) -> list[MovieOut]:
    movies = await search_movies(session, q, limit=limit)
    return [MovieOut.model_validate(movie) for movie in movies]


@router.get("/theatres", response_model=list[TheatreOut])
async def get_theatres(
    city_id: int,
    movie_id: int | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[TheatreOut]:
    theatres = (
        await theatres_for_movie(session, city_id, movie_id)
        if movie_id is not None
        else await theatres_in_city(session, city_id)
    )
    return [TheatreOut.model_validate(theatre) for theatre in theatres]


@router.get("/formats", response_model=list[str])
async def get_formats(
    city_id: int, movie_id: int, session: AsyncSession = Depends(get_session)
) -> list[str]:
    return await formats_for_movie(session, city_id, movie_id)

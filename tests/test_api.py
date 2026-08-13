"""HTTP API: Mini App auth, alert CRUD, quotas, admin guard."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import InvalidInitData, verify_init_data
from app.main import app
from core.config import settings
from core.db import get_session

BOT_TOKEN = "123456:TEST-TOKEN-abcdefghijklmnop"


def make_init_data(
    telegram_id: int = 8_123_456_789,
    *,
    token: str = BOT_TOKEN,
    auth_date: int | None = None,
    username: str = "tester",
) -> str:
    """Build a correctly signed initData blob, the way Telegram would."""
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAEtest",
        "user": json.dumps(
            {"id": telegram_id, "first_name": "Test", "username": username}
        ),
    }
    data_check_string = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    return urlencode(fields)


@pytest.fixture
def auth_header(monkeypatch) -> dict[str, str]:
    monkeypatch.setattr(settings, "telegram_bot_token", BOT_TOKEN)
    return {"Authorization": f"tma {make_init_data()}"}


@pytest.fixture
async def client(session):
    """An ASGI client whose requests share the in-memory test session."""

    async def override_session():
        yield session

    app.dependency_overrides[get_session] = override_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()


# ── initData verification ────────────────────────────────────────────────
def test_valid_init_data_is_accepted():
    fields = verify_init_data(make_init_data(), BOT_TOKEN)

    assert fields["user"]["id"] == 8_123_456_789
    assert fields["user"]["username"] == "tester"


def test_tampered_init_data_is_rejected():
    blob = make_init_data()
    tampered = blob.replace("tester", "attacker")

    with pytest.raises(InvalidInitData, match="signature mismatch"):
        verify_init_data(tampered, BOT_TOKEN)


def test_init_data_signed_with_another_token_is_rejected():
    blob = make_init_data(token="999999:SOMEONE-ELSES-TOKEN")

    with pytest.raises(InvalidInitData, match="signature mismatch"):
        verify_init_data(blob, BOT_TOKEN)


def test_expired_init_data_is_rejected():
    stale = make_init_data(auth_date=int(time.time()) - 90_000)

    with pytest.raises(InvalidInitData, match="expired"):
        verify_init_data(stale, BOT_TOKEN)


def test_init_data_without_hash_is_rejected():
    with pytest.raises(InvalidInitData):
        verify_init_data("auth_date=1&user=%7B%7D", BOT_TOKEN)


# ── endpoints ────────────────────────────────────────────────────────────
async def test_healthz_reports_database(client):
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "up", "version": "0.1.0"}


async def test_alerts_require_authentication(client):
    assert (await client.get("/api/alerts")).status_code == 401
    assert (
        await client.get("/api/alerts", headers={"Authorization": "Bearer nope"})
    ).status_code == 401


async def test_cities_endpoint_seeds_on_empty_database(client):
    response = await client.get("/api/cities")

    assert response.status_code == 200
    names = {city["name"] for city in response.json()}
    assert "Chennai" in names and "Hyderabad" in names


async def test_alert_lifecycle(client, auth_header, city, movie):
    created = await client.post(
        "/api/alerts",
        headers=auth_header,
        json={"city_id": city.id, "movie_id": movie.id, "format": "IMAX 2D"},
    )
    assert created.status_code == 201
    alert_id = created.json()["id"]

    listed = await client.get("/api/alerts", headers=auth_header)
    assert listed.status_code == 200
    assert listed.json()[0]["movie_title"] == "Dhurandhar"
    assert listed.json()[0]["city_name"] == "Chennai"

    paused = await client.patch(
        f"/api/alerts/{alert_id}", headers=auth_header, json={"status": "paused"}
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    removed = await client.delete(f"/api/alerts/{alert_id}", headers=auth_header)
    assert removed.status_code == 204
    assert (await client.get("/api/alerts", headers=auth_header)).json() == []


async def test_alert_validation_rejects_unknown_trigger(client, auth_header, city, movie):
    response = await client.post(
        "/api/alerts",
        headers=auth_header,
        json={
            "city_id": city.id,
            "movie_id": movie.id,
            "alert_types": ["definitely_not_a_trigger"],
        },
    )

    assert response.status_code == 422


async def test_alert_validation_rejects_backwards_dates(client, auth_header, city, movie):
    response = await client.post(
        "/api/alerts",
        headers=auth_header,
        json={
            "city_id": city.id,
            "movie_id": movie.id,
            "date_from": "2026-09-10",
            "date_to": "2026-09-01",
        },
    )

    assert response.status_code == 422


async def test_quota_is_enforced(client, auth_header, city, movie, monkeypatch):
    monkeypatch.setattr(settings, "default_alert_quota", 2)
    body = {"city_id": city.id, "movie_id": movie.id}

    assert (await client.post("/api/alerts", headers=auth_header, json=body)).status_code == 201
    assert (await client.post("/api/alerts", headers=auth_header, json=body)).status_code == 201
    third = await client.post("/api/alerts", headers=auth_header, json=body)

    assert third.status_code == 409
    assert "quota" in third.json()["detail"]


async def test_users_cannot_touch_each_others_alerts(client, auth_header, city, movie, monkeypatch):
    created = await client.post(
        "/api/alerts", headers=auth_header, json={"city_id": city.id, "movie_id": movie.id}
    )
    alert_id = created.json()["id"]

    other = {"Authorization": f"tma {make_init_data(telegram_id=555_000_111)}"}

    assert (await client.get("/api/alerts", headers=other)).json() == []
    assert (await client.delete(f"/api/alerts/{alert_id}", headers=other)).status_code == 404
    assert (
        await client.patch(
            f"/api/alerts/{alert_id}", headers=other, json={"status": "paused"}
        )
    ).status_code == 404


async def test_admin_requires_a_token(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_api_token", "s3cret")

    assert (await client.get("/api/admin/stats")).status_code == 403
    assert (
        await client.get("/api/admin/stats", headers={"X-Admin-Token": "wrong"})
    ).status_code == 403

    ok = await client.get("/api/admin/stats", headers={"X-Admin-Token": "s3cret"})
    assert ok.status_code == 200
    assert set(ok.json()) >= {"users", "alerts", "shows", "notifications_pending"}


async def test_admin_disabled_when_unconfigured(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_api_token", "")

    response = await client.get("/api/admin/stats", headers={"X-Admin-Token": "anything"})

    assert response.status_code == 503


async def test_webhook_rejects_a_bad_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "telegram_webhook_secret", "hunter2")

    response = await client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "guess"},
        json={"update_id": 1},
    )

    assert response.status_code == 403

# Single image, three roles (api / worker / bot) chosen by the compose command.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Kolkata

# WORKDIR is deliberately not /app: the project has a top-level `app` package
# and the two would shadow each other on sys.path.
WORKDIR /srv/showting

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
# Install dependencies first so a code change does not re-resolve them.
RUN pip install --no-cache-dir \
        "fastapi>=0.115" "uvicorn[standard]>=0.32" "aiogram>=3.13" \
        "sqlalchemy[asyncio]>=2.0.35" "asyncpg>=0.29" "alembic>=1.13" \
        "pydantic>=2.9" "pydantic-settings>=2.5" "httpx>=0.27" \
        "apscheduler>=3.10,<4"

COPY . .

RUN useradd --create-home --uid 10001 showting \
    && chown -R showting:showting /srv/showting
USER showting

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

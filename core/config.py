"""Central configuration, loaded from environment / .env."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # ── Core ──────────────────────────────────────────────────────────
    env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://showting:showting@localhost:5432/showting"

    # ── Telegram ──────────────────────────────────────────────────────
    telegram_bot_token: str = ""
    # Secret echoed back by Telegram in X-Telegram-Bot-Api-Secret-Token.
    telegram_webhook_secret: str = ""
    # Public https base for webhook mode, e.g. https://showting.kanapa.space
    public_base_url: str = ""
    # "polling" (dev) or "webhook" (prod). They are mutually exclusive.
    telegram_mode: str = "polling"

    # ── Scraping ──────────────────────────────────────────────────────
    # How many days ahead an open-ended alert ("any upcoming date") looks.
    scrape_horizon_days: int = 10
    # Floor on how often a single (movie, city, date) target may be hit.
    scrape_min_interval_s: int = 20
    scrape_default_interval_s: int = 900
    scrape_timeout_s: float = 15.0
    # Politeness: minimum gap between two requests to the same host.
    scrape_host_delay_s: float = 1.5
    scrape_max_retries: int = 3
    scrape_concurrency: int = 2
    # Use curl_cffi Chrome impersonation instead of httpx (needs the
    # `impersonate` extra). Turn on when BMS starts blocking plain TLS.
    scrape_impersonate: bool = False
    scrape_impersonate_profile: str = "chrome124"
    # Consecutive failures after which a target is backed off hard.
    scrape_block_backoff_s: int = 1800

    # Local ticket-drop window: BMS drops are usually just after midnight IST.
    drop_window_start: str = "23:45"
    drop_window_end: str = "00:30"
    drop_window_interval_s: int = 30

    # ── Notifications ─────────────────────────────────────────────────
    # Telegram allows ~30 msg/s globally; stay under it.
    notify_rate_per_s: float = 25.0
    notify_burst: int = 25
    notify_batch_size: int = 200

    # ── Product limits ────────────────────────────────────────────────
    default_alert_quota: int = 5
    admin_telegram_ids: list[int] = Field(default_factory=list)
    # Guards the operational endpoints under /api/admin.
    admin_api_token: str = ""

    # Run scheduler + workers inside the API process (single-box homelab
    # mode). Set false when running a dedicated `worker` container.
    run_workers_in_api: bool = False

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def webhook_path(self) -> str:
        return "/telegram/webhook"

    @property
    def webhook_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}{self.webhook_path}"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

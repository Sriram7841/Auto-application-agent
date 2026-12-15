from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

IST = ZoneInfo("Asia/Kolkata")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/autoapply.db"
    secret_key: str = "change-me-in-production"
    encryption_key: str = ""  # Fernet key; derived from secret_key if empty
    google_client_id: str = ""
    frontend_origins: str = "*"
    frontend_dist: str = "../frontend/dist"

    # Scheduler window (IST)
    run_hour: int = 7
    run_minute: int = 0
    deadline_hour: int = 8
    deadline_minute: int = 0
    enable_scheduler: bool = True
    run_now_minutes: int = 60
    max_concurrent_users: int = 2

    # Human-like pacing between actions (seconds)
    min_delay: float = 8.0
    max_delay: float = 22.0
    headless: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()


def normalize_db_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    if url.startswith("sqlite:///"):
        url = "sqlite+aiosqlite:///" + url[len("sqlite:///"):]
    return url

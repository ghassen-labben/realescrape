from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REALESCRAPE_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://realescrape:realescrape@localhost:5432/realescrape"
    artifact_ttl_days: int = 21
    http_timeout_seconds: float = 15.0
    http_max_bytes: int = 5 * 1024 * 1024
    http_user_agent: str = (
        "Mozilla/5.0 (compatible; RealescrapeBot/0.1; "
        "+https://github.com/ghassen-labben/realescrape)"
    )
    block_private_ips: bool = True
    samsar_score_threshold: float = 0.60
    stale_unsold_days: int = 21
    cors_allow_origins: list[str] = [
        "http://localhost:4200",
        "http://127.0.0.1:4200",
    ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

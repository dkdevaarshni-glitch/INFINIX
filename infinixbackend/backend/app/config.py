"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings validated at application startup."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    SECRET_KEY: str = Field(..., min_length=16)
    DB_PATH: str = Field(default="../database/smartcanteen.db")
    GEMINI_API_KEY: str = Field(default="")
    GEMINI_MODEL: str = Field(default="gemini-2.5-flash")
    CORS_ORIGINS: str = Field(default="http://localhost:5173")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=60, ge=1, le=1440)
    ENVIRONMENT: str = Field(default="development")
    SCHEDULER_ENABLED: bool = Field(default=True)
    JWT_ALGORITHM: str = Field(default="HS256")

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, v: str) -> str:
        stripped = v.strip()
        if len(stripped) < 16:
            raise ValueError("SECRET_KEY must be at least 16 characters long")
        return stripped

    @property
    def resolved_db_path(self) -> Path:
        raw = Path(self.DB_PATH)
        if raw.is_absolute():
            return raw
        return (BACKEND_DIR / raw).resolve()

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def gemini_configured(self) -> bool:
        return bool(self.GEMINI_API_KEY and self.GEMINI_API_KEY.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated application settings."""
    return Settings()

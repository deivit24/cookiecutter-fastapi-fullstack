"""Typed application settings, read from environment variables."""

from functools import cached_property
from typing import Literal

from pydantic import EmailStr, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE = "changethis"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    ENVIRONMENT: Literal["local", "test", "production"] = "local"
    PROJECT_NAME: str = "{{ cookiecutter.project_name }}"
    API_V1_PREFIX: str = "/api/v1"

    # Security
    SECRET_KEY: str = _INSECURE
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14
    EMAIL_VERIFY_TOKEN_EXPIRE_HOURS: int = 48
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 60
    REQUIRE_EMAIL_VERIFICATION: bool = True

    # Rate limiting (auth endpoints)
    RATE_LIMIT_ENABLED: bool = True

    # URLs
    FRONTEND_URL: str = "http://localhost:5173"
    BACKEND_CORS_ORIGINS: list[str] = ["http://localhost:5173"]

    # Database
    POSTGRES_HOST: str = "postgres"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = _INSECURE
    POSTGRES_DB: str = "app"

    # Redis / Celery
    REDIS_URL: str = "redis://redis:6379/0"
    CELERY_BROKER_URL: str = "redis://redis:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/2"

    # Email
    EMAIL_BACKEND: Literal["smtp", "console", "memory"] = "smtp"
    SMTP_HOST: str = "mailpit"
    SMTP_PORT: int = 1025
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_STARTTLS: bool = False
    SMTP_SSL: bool = False
    EMAILS_FROM: EmailStr = "noreply@{{ cookiecutter.domain_name }}"

    # S3 / MinIO (leave S3_ENDPOINT_URL empty to use AWS S3)
    S3_ENDPOINT_URL: str | None = None
    S3_PUBLIC_ENDPOINT_URL: str | None = None
    S3_ACCESS_KEY: str | None = None
    S3_SECRET_KEY: str | None = None
    S3_REGION: str = "us-east-1"
    S3_BUCKET: str = "media"

    @computed_field  # type: ignore[prop-decorator]
    @cached_property
    def DATABASE_URL(self) -> str:
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @model_validator(mode="after")
    def _refuse_insecure_production(self) -> "Settings":
        if self.ENVIRONMENT == "production":
            for name in ("SECRET_KEY", "POSTGRES_PASSWORD"):
                if getattr(self, name) == _INSECURE:
                    raise ValueError(f"{name} must be changed in production")
        return self


settings = Settings()

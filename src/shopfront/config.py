"""Settings, read from the environment. Secrets are `SecretStr` so that they never print."""

import re
from functools import lru_cache
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SHOPFRONT_", env_file=".env", extra="ignore")

    database_url: SecretStr
    public_url: str = Field(description="Where this service is reachable, e.g. https://bot.example")

    bot_token: SecretStr
    telegram_api: str = "https://api.telegram.org"
    telegram_mode: Literal["webhook", "polling"] = "webhook"
    telegram_secret: SecretStr = Field(min_length=24, max_length=256)
    owner_ids: Annotated[frozenset[int], NoDecode] = Field(min_length=1)
    provider_token: SecretStr | None = None
    staff_language: Literal["uk", "en"] = "uk"

    shop_url: str
    shop_key: SecretStr
    shop_secret: SecretStr
    webhook_secret: SecretStr = Field(min_length=24)

    init_data_max_age: int = Field(default=15 * 60, ge=30, le=24 * 3600)
    session_hours: int = Field(default=12, ge=1, le=72)
    quote_minutes: int = Field(default=15, ge=1, le=60)
    # The plugin holds goods for a day at most, and the hold is ten minutes longer than this.
    pay_minutes: int = Field(default=30, ge=5, le=24 * 60 - 10)
    reminder_hours: int = Field(default=20, ge=1, le=24 * 14)
    scan_minutes: int = Field(default=60, ge=5, le=24 * 60)

    @field_validator("owner_ids", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(int(part) for part in value.split(",") if part.strip())
        return value

    @field_validator("public_url", "shop_url", "telegram_api")
    @classmethod
    def _https_only(cls, value: str) -> str:
        parts = urlsplit(value)
        if not parts.hostname or parts.query or parts.fragment or parts.username:
            raise ValueError("must be a plain address such as https://shop.example")
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
            raise ValueError("must start with https:// (plain http works only on this computer)")
        return value.rstrip("/")

    @field_validator("telegram_secret")
    @classmethod
    def _header_safe(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value.get_secret_value()):
            raise ValueError("Telegram allows only letters, digits, _ and - here")
        return value

    @model_validator(mode="after")
    def _different_secrets(self) -> Self:
        if self.telegram_secret.get_secret_value() == self.webhook_secret.get_secret_value():
            raise ValueError("SHOPFRONT_TELEGRAM_SECRET and SHOPFRONT_WEBHOOK_SECRET must differ")
        return self

    @property
    def app_url(self) -> str:
        return f"{self.public_url}/app/"

    @property
    def takes_cards(self) -> bool:
        return bool(self.provider_token and self.provider_token.get_secret_value())


@lru_cache
def load() -> Settings:
    return Settings()  # the values come from the environment

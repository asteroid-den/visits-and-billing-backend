from functools import cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.logs import LogFormat


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The services of docker-compose.yml set both; these defaults fit a local run against them
    database_url: SecretStr = SecretStr("postgresql+asyncpg://visits:visits@127.0.0.1:5432/visits")
    rabbit_url: SecretStr = SecretStr("amqp://guest:guest@127.0.0.1:5672/")

    # Seconds. The relay polls the outbox this often when it has nothing left to publish
    outbox_poll_interval: float = Field(default=1.0, gt=0)
    outbox_batch_size: int = Field(default=100, ge=1)
    # A failed publish waits base * 2^(attempts - 1) seconds before the next one, at most the cap
    outbox_retry_base: float = Field(default=1.0, gt=0)
    outbox_retry_cap: float = Field(default=60.0, gt=0)
    # How long one publish may wait for the broker's confirm
    outbox_publish_timeout: float = Field(default=5.0, gt=0)
    # Seconds between attempts to connect to the broker when it is down at startup
    broker_connect_retry: float = Field(default=5.0, gt=0)
    # Deliveries of one message before the broker moves it to the dead-letter queue
    consumer_delivery_limit: int = Field(default=5, ge=1)

    # /docs, /redoc and /openapi.json
    docs_enabled: bool = True
    host: str = "0.0.0.0"  # noqa: S104 - inside the container
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: LogFormat = "console"


@cache
def get_settings() -> Settings:
    return Settings()

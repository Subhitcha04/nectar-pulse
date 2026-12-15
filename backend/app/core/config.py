from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    # Reads real environment variables first, then .env (so Docker env_file and CI both work).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "nectar"
    mysql_password: str            # required: no default on purpose (no secrets in code)
    mysql_database: str = "nectar"

    redis_url: str = "redis://127.0.0.1:6379/0"

    jwt_secret: str                # required
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 7

    cors_origins: str = "http://localhost:5173"
    gemini_api_key: str = ""

    # PITFALL: build URLs with URL.create, never an f-string. A password containing @ : / or #
    # silently breaks a hand-built "mysql://user:pass@host" string.
    def _url(self, driver: str) -> URL:
        return URL.create(
            driver,
            username=self.mysql_user,
            password=self.mysql_password,
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        )

    @property
    def async_database_url(self) -> URL:
        return self._url("mysql+asyncmy")

    @property
    def sync_database_url(self) -> URL:
        return self._url("mysql+pymysql")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDIAHUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "MediaHub"
    environment: str = "development"
    database_url: str = "sqlite:///./data/mediahub.db"
    admin_token: str = ""
    log_level: str = "INFO"
    package_storage_dir: str = "/data/packages"
    public_base_url: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

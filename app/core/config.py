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
    version: str = "0.4.0"
    environment: str = "development"
    database_url: str = "sqlite:///./data/mediahub.db"
    admin_token: str = ""
    log_level: str = "INFO"
    package_storage_dir: str = "/data/packages"
    public_base_url: str = ""
    # 生产环境默认关闭 /docs 与 /openapi.json，可通过环境变量显式开启
    enable_api_docs: bool | None = None

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    @property
    def docs_enabled(self) -> bool:
        if self.enable_api_docs is not None:
            return self.enable_api_docs
        return not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

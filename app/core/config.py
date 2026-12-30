from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version as distribution_version

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _package_version() -> str:
    """Read the installed distribution version; pyproject.toml remains canonical."""
    try:
        return distribution_version("mediahub")
    except PackageNotFoundError:
        return "unknown"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDIAHUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "MediaHub"
    version: str = Field(default_factory=_package_version)
    environment: str = "development"
    database_url: str = "sqlite:///./data/mediahub.db"
    providers_dir: str = "/providers"
    provider_runner_url: str = ""
    provider_runner_token: str = ""
    admin_token: str = ""
    publish_token: str = ""
    trusted_proxies: str = ""
    auto_probe_enabled: bool = True
    auto_probe_interval_hours: int = Field(default=12, ge=1, le=168)
    auto_probe_limit: int = Field(default=200, ge=1, le=5000)
    log_level: str = "INFO"
    # 生产环境默认关闭 /docs 与 /openapi.json，可通过环境变量显式开启
    enable_api_docs: bool | None = None

    @model_validator(mode="after")
    def validate_separate_credentials(self) -> "Settings":
        configured = [
            self.admin_token,
            self.publish_token,
            self.provider_runner_token,
        ]
        nonempty = [token for token in configured if token]
        if len(nonempty) != len(set(nonempty)):
            raise ValueError(
                "MEDIAHUB_ADMIN_TOKEN、MEDIAHUB_PUBLISH_TOKEN 与 "
                "MEDIAHUB_PROVIDER_RUNNER_TOKEN 必须使用互不相同的值"
            )
        return self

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

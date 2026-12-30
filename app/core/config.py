from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDIAHUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "MediaHub"
    version: str = "0.9.0"
    environment: str = "development"
    database_url: str = "sqlite:///./data/mediahub.db"
    providers_dir: str = "/providers"
    provider_runner_url: str = ""
    provider_runner_token: str = ""
    admin_token: str = ""
    publish_token: str = ""
    auto_probe_enabled: bool = True
    auto_probe_interval_hours: int = Field(default=12, ge=1, le=168)
    auto_probe_limit: int = Field(default=200, ge=1, le=5000)
    log_level: str = "INFO"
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

    def validate_production_security(self) -> None:
        """Fail startup when production secrets are weak, missing or reused."""
        if not self.is_production:
            return
        if len(self.admin_token) < 32:
            raise RuntimeError("生产环境必须设置至少 32 个字符的 MEDIAHUB_ADMIN_TOKEN")
        if not self.provider_runner_url:
            raise RuntimeError("生产环境必须配置独立 Provider Runner 地址")
        if len(self.provider_runner_token) < 32:
            raise RuntimeError("生产环境必须设置至少 32 个字符的 MEDIAHUB_PROVIDER_RUNNER_TOKEN")
        secrets = {
            "MEDIAHUB_ADMIN_TOKEN": self.admin_token,
            "MEDIAHUB_PROVIDER_RUNNER_TOKEN": self.provider_runner_token,
        }
        if self.publish_token:
            if len(self.publish_token) < 32:
                raise RuntimeError("MEDIAHUB_PUBLISH_TOKEN 必须为空或至少 32 个字符")
            secrets["MEDIAHUB_PUBLISH_TOKEN"] = self.publish_token
        names = list(secrets)
        values = list(secrets.values())
        for index, value in enumerate(values):
            if any(value == other for other in values[index + 1:]):
                raise RuntimeError(
                    "MEDIAHUB_ADMIN_TOKEN、MEDIAHUB_PROVIDER_RUNNER_TOKEN、"
                    "MEDIAHUB_PUBLISH_TOKEN 必须使用互不相同的随机令牌"
                )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

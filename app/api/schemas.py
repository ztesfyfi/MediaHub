from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.url_safety import validate_source_url

SourceType = Literal["cms_xml", "cms_json", "tvbox_config", "spider", "javascript", "other"]
SourceStatus = Literal["candidate", "active", "quarantined", "disabled"]


class SourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_type: SourceType
    url: str = Field(min_length=8, max_length=2048)
    source_group: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return value.strip()

    @field_validator("url")
    @classmethod
    def safe_url(cls, value: str) -> str:
        return validate_source_url(value)


class SourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    source_type: SourceType | None = None
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    source_group: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    status: SourceStatus | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("url")
    @classmethod
    def safe_url(cls, value: str | None) -> str | None:
        return validate_source_url(value) if value is not None else None


class SourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    source_type: str
    url: str
    source_group: str | None
    status: str
    enabled: bool
    quality_score: int | None = None
    quality_tier: str = "unrated"
    duplicate_of: int | None = None
    content_fingerprint: str | None = None
    notes: str | None
    last_checked_at: datetime | None
    last_check_level: str | None
    last_check_status: str | None = None
    created_at: datetime
    updated_at: datetime


class ProbeResult(BaseModel):
    status: str
    level: str
    http_status: int | None = None
    response_ms: int
    message: str
    detected_format: str | None = None
    detected_type: str | None = None
    site_count: int = 0
    searchable: bool | None = None
    quality_score: int | None = None
    quality_tier: str | None = None
    recorded: bool = True



class SourceBulkImportRequest(BaseModel):
    content: str = Field(min_length=1, max_length=512 * 1024)
    source_type: SourceType = "other"
    source_group: str | None = Field(default="批量导入", max_length=120)



class SourceBulkActionRequest(BaseModel):
    action: Literal["enable", "quarantine", "delete"]
    ids: list[int] = Field(min_length=1, max_length=500)

    @field_validator("ids")
    @classmethod
    def unique_ids(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("来源 ID 不允许重复")
        return value

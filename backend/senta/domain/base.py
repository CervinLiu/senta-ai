"""领域实体基类。所有实体带内部 ID、schema_version 与 UTC 时间戳。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from senta.core.clock import utc_now
from senta.core.hashing import stable_hash


class SdaEntity(BaseModel):
    model_config = ConfigDict(use_enum_values=True, validate_assignment=True)

    internal_id: str = Field(default_factory=lambda: __import__("secrets").token_hex(12))
    schema_version: str = "1.0"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    def touch(self) -> None:
        self.updated_at = utc_now()

    def to_dict(self) -> dict:
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: dict):
        return cls.model_validate(data)

    def content_hash(self) -> str:
        """内容哈希（排除 internal_id 与时间戳），用于去重与缓存。"""
        data = self.model_dump(mode="json")
        data.pop("internal_id", None)
        data.pop("created_at", None)
        data.pop("updated_at", None)
        return stable_hash(data)

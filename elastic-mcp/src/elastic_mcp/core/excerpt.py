"""Persisted excerpt contract from lab-1 section 06."""

from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

from pydantic import Field, field_validator

from elastic_mcp.core.excerpt_core_view import ExcerptCoreView


class Excerpt(ExcerptCoreView):
    excerpt_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    document_id: str
    current_path: str
    title: Annotated[str, Field(min_length=1, max_length=500)]
    category: Annotated[str, Field(min_length=1, max_length=200)]
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    indexed_at: datetime

    @field_validator("document_id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("document_id must be a canonical UUID")
        return value

    @field_validator("current_path")
    @classmethod
    def valid_path(cls, value: str) -> str:
        parts = value.split("/")
        if (
            len(value) > 1024
            or not value.startswith("data/")
            or len(parts) < 2
            or any(part in {"", ".", ".."} for part in parts)
            or any(char in value for char in ("\\", ":", "\x00"))
            or any(ord(char) < 32 for char in value)
            or PurePosixPath(value).is_absolute()
        ):
            raise ValueError("Expected a relative file path inside data/")
        return value

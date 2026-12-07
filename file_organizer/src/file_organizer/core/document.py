"""Persistent catalog document contract from lab-1 section 06."""

from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str
    original_path: str
    current_path: str
    title: Annotated[str, Field(min_length=1, max_length=500)]
    category: Annotated[str, Field(min_length=1, max_length=200)]
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    indexing_status: Literal["not_indexed", "pending_sync", "indexed", "error"]
    note: str = ""

    @field_validator("document_id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("document_id must be a canonical UUID")
        return value

    @field_validator("original_path", "current_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        if (
            len(value) > 1024
            or len(value.split("/")) < 2
            or PurePosixPath(value).is_absolute()
            or any(part in {"", ".", ".."} for part in value.split("/"))
            or any(char in value for char in ("\\", ":", "\x00"))
            or any(ord(char) < 32 for char in value)
            or value.split("/")[0] not in {"input", "data"}
        ):
            raise ValueError("Expected a relative workspace input/ or data/ file path")
        return value

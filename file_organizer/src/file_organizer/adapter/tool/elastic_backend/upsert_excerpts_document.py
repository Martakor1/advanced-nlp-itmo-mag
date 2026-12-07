"""Explicit agent input schema, independent of the remote server's Python package."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from file_organizer.adapter.tool.elastic_backend.excerpt_input import ExcerptInput


class UpsertExcerptsDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: Annotated[str, Field(min_length=1, max_length=36)]
    current_path: Annotated[str, Field(min_length=1, max_length=1024)]
    title: Annotated[str, Field(min_length=1, max_length=500)]
    category: Annotated[str, Field(min_length=1, max_length=200)]
    excerpts: Annotated[list[ExcerptInput], Field(min_length=1, max_length=20)]

    @field_validator("document_id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("document_id must be a canonical UUID")
        return value

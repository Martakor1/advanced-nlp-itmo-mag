"""MCP request for an excerpt set already verified against the file by the client."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from elastic_mcp.core.excerpt import Excerpt
from elastic_mcp.core.excerpt_core_view import ExcerptCoreView


class UpsertExcerptsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str
    current_path: Annotated[str, Field(max_length=1024)]
    title: Annotated[str, Field(min_length=1, max_length=500)]
    category: Annotated[str, Field(min_length=1, max_length=200)]
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    excerpts: Annotated[list[ExcerptCoreView], Field(min_length=1, max_length=20)]

    @field_validator("document_id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return Excerpt.valid_id(value)

    @field_validator("current_path")
    @classmethod
    def valid_path(cls, value: str) -> str:
        return Excerpt.valid_path(value)

    @model_validator(mode="after")
    def unique_ranges(self) -> Self:
        ranges = set()
        for excerpt in self.excerpts:
            start, end = excerpt.start_line, excerpt.end_line
            if (start, end) in ranges:
                raise ValueError("Duplicate excerpt range")
            ranges.add((start, end))
        return self

    def to_model(
        self,
        indexed_at: datetime | None = None,
    ) -> list[Excerpt]:
        timestamp = indexed_at if indexed_at is not None else datetime.now(UTC)
        excerpts = []
        for selected in self.excerpts:
            key = [self.document_id, self.content_hash, selected.start_line, selected.end_line]
            identifier = hashlib.sha256(json.dumps(key).encode()).hexdigest()
            excerpts.append(
                Excerpt(
                    excerpt_id=identifier,
                    document_id=self.document_id,
                    current_path=self.current_path,
                    title=self.title,
                    category=self.category,
                    content_hash=self.content_hash,
                    indexed_at=timestamp,
                    **selected.model_dump(),
                )
            )
        return excerpts

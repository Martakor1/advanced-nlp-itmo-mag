"""Local agent-facing contract for a selected excerpt."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class ExcerptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_line: Annotated[int, Field(ge=1)]
    end_line: Annotated[int, Field(ge=1)]
    summary: Annotated[
        str,
        Field(
            max_length=500,
            description="Explain the useful topic or fact captured by this source section.",
        ),
    ] = ""

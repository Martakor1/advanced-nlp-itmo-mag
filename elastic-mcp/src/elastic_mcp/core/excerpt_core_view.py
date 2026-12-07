from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExcerptCoreView(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_line: Annotated[int, Field(ge=1)]
    end_line: Annotated[int, Field(ge=1)]
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    summary: Annotated[str, Field(max_length=500)] = ""

    @model_validator(mode="after")
    def ordered_range(self) -> Self:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self

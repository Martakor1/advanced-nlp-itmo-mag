"""Framework-independent success/error observation returned by tools."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from file_organizer.core.tool_error import ToolError


@dataclass(frozen=True, slots=True)
class ToolResult:
    ok: bool
    data: dict[str, Any] | None = None
    error: ToolError | None = None

    @classmethod
    def success(cls, **data: Any) -> ToolResult:
        return cls(ok=True, data=data)

    @classmethod
    def failure(cls, code: str, message: str) -> ToolResult:
        return cls(ok=False, error=ToolError(code=code, message=message))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

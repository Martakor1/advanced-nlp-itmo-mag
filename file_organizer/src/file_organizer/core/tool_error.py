"""Structured error returned by an application tool."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolError:
    code: str
    message: str

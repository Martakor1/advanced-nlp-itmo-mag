"""Translate invalid tool arguments into a shared observation."""

import json

from pydantic import ValidationError
from pydantic.v1 import ValidationError as ValidationErrorV1

from file_organizer.core.tool_result import ToolResult


def handle_pydantic_validation_error(error: ValidationError | ValidationErrorV1) -> str:
    errors = (
        error.errors(include_input=False, include_url=False)
        if isinstance(error, ValidationError)
        else error.errors()
    )
    details = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in errors)
    result = ToolResult.failure("invalid_arguments", details)
    return json.dumps(result.to_dict(), ensure_ascii=False)

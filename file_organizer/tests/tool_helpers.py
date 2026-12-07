"""Invoke registered instance-bound tools using only user arguments."""

import json
from typing import Any

from file_organizer.adapter.tool.filesystem_tools import FilesystemTools


def invoke_tool(toolkit: FilesystemTools, name: str, **arguments: Any) -> dict[str, Any]:
    selected = next(tool for tool in toolkit.tools if tool.name == name)
    result = selected.invoke(arguments)
    return json.loads(result) if isinstance(result, str) else result

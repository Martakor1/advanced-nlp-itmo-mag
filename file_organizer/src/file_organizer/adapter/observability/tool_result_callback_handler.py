"""Teach Langfuse that a failed ToolResult is a tool error in the trace."""

import json
from typing import Any
from uuid import UUID

from langchain_core.messages import ToolMessage
from langfuse.langchain import CallbackHandler


class ToolResultCallbackHandler(CallbackHandler):
    """Adjust a trace-only copy; the model still receives the original observation."""

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        if isinstance(output, ToolMessage) and isinstance(output.content, str):
            try:
                result = json.loads(output.content)
            except json.JSONDecodeError:
                result = None
            if isinstance(result, dict) and result.get("ok") is False:
                output = output.model_copy(update={"status": "error"})
        super().on_tool_end(output, run_id=run_id, parent_run_id=parent_run_id, **kwargs)

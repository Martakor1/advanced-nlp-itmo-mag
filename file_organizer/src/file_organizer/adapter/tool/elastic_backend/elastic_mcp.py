"""Discover and invoke known MCP operations; no agent tools or file access here."""

import asyncio
import json
import math
from copy import copy
from typing import Any

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import Connection

from file_organizer.core.tool_result import ToolResult


class MCPConnectionError(RuntimeError):
    """The configured MCP server could not provide required excerpt operations."""


class ElasticsearchMCPAdapter:
    """Keep remote capabilities private and invoke only the supported operations.

    get_tools performs MCP initialization/list_tools. Its LangChain tool objects
    are transport handles, never registered with the agent. Each call opens its
    own MCP session, retaining the existing timeout and error behavior.
    """

    REQUIRED_ARGUMENTS = {
        "upsert_excerpts": {"document"},
        "search_excerpts": {"query"},
        "sync_document_path": {"document_id", "current_path"},
    }

    def __init__(
        self,
        connection: Connection,
        discovery_timeout_seconds: float = 15,
        tool_timeout_seconds: float = 20,
        max_output_chars: int = 12_000,
    ) -> None:
        for value in (discovery_timeout_seconds, tool_timeout_seconds):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("MCP timeouts must be finite and positive.")
        if type(max_output_chars) is not int or max_output_chars <= 0:
            raise ValueError("MCP output limit must be a positive integer.")
        self.discovery_timeout_seconds = discovery_timeout_seconds
        self.tool_timeout_seconds = tool_timeout_seconds
        self.max_output_chars = max_output_chars
        self._remote_tools: dict[str, BaseTool] = {}
        self._client = MultiServerMCPClient(
            {"elasticsearch": copy(connection)},
            handle_tool_errors=False,
        )

    async def discover_tools(self) -> list[BaseTool]:
        """Run MCP list_tools and check the required operations before using them."""
        try:
            async with asyncio.timeout(self.discovery_timeout_seconds):
                tools = await self._client.get_tools(server_name="elasticsearch")
        except TimeoutError:
            raise MCPConnectionError(
                f"Elasticsearch MCP discovery exceeded {self.discovery_timeout_seconds:g}s. "
                "Check MCP_URL/transport and whether the server is running."
            ) from None
        except Exception as exc:
            raise MCPConnectionError(
                f"Elasticsearch MCP discovery failed ({type(exc).__name__}). "
                "Check server availability, transport and authentication."
            ) from None
        if not tools:
            raise MCPConnectionError("Elasticsearch MCP server advertised no tools.")
        remote = {tool.name: tool for tool in tools}
        if len(remote) != len(tools):
            raise MCPConnectionError("Elasticsearch MCP server advertised duplicate tool names.")
        missing = self.REQUIRED_ARGUMENTS.keys() - remote.keys()
        if missing:
            raise MCPConnectionError(
                "MCP server is missing operations: " + ", ".join(sorted(missing))
            )
        for name, arguments in self.REQUIRED_ARGUMENTS.items():
            if not arguments <= remote[name].args.keys():
                raise MCPConnectionError(f"MCP operation {name} has an incompatible input schema.")
        self._remote_tools = remote
        return tools

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a known operation with bounded output and safe error observations."""
        if name not in self.REQUIRED_ARGUMENTS or name not in self._remote_tools:
            return ToolResult.failure(
                "mcp_unavailable",
                "Required MCP operation is unavailable; reconnect first.",
            ).to_dict()
        try:
            async with asyncio.timeout(self.tool_timeout_seconds):
                result = await self._remote_tools[name].ainvoke(arguments)
            encoded = json.dumps(result, ensure_ascii=False, default=str)
            truncated = len(encoded) > self.max_output_chars
            return ToolResult.success(
                tool=name,
                result=encoded[: self.max_output_chars] if truncated else json.loads(encoded),
                truncated=truncated,
            ).to_dict()
        except TimeoutError:
            return ToolResult.failure(
                "timeout",
                f"Elasticsearch MCP tool exceeded {self.tool_timeout_seconds:g}s.",
            ).to_dict()
        except Exception as exc:
            return ToolResult.failure(
                "mcp_tool_error",
                f"Elasticsearch MCP tool failed ({type(exc).__name__}).",
            ).to_dict()

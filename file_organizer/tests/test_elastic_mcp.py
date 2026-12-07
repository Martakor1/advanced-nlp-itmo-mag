"""MCP discovery and transport remain separate from the agent-facing tools."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.tools import StructuredTool

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import (
    ElasticsearchMCPAdapter,
    MCPConnectionError,
)
from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend


def adapter(**kwargs):
    return ElasticsearchMCPAdapter(
        {"transport": "streamable_http", "url": "http://unused.invalid/mcp"},
        **kwargs,
    )


def remote_tools(search=None):
    async def upsert_excerpts(document: dict) -> dict:
        return {"count": len(document.get("excerpts", []))}

    async def search_excerpts(query: str, limit: int = 3) -> str:
        return query

    async def sync_document_path(document_id: str, current_path: str) -> dict:
        return {"matched": 1}

    return [
        StructuredTool.from_function(coroutine=method, name=name, description="Remote fixture.")
        for name, method in (
            ("upsert_excerpts", upsert_excerpts),
            ("search_excerpts", search or search_excerpts),
            ("sync_document_path", sync_document_path),
        )
    ]


async def test_real_stdio_discovery_and_tool_call(tmp_path):
    fixture = Path(__file__).parent / "fixtures/mcp_server.py"
    elastic = ElasticsearchMCPAdapter(
        {"transport": "stdio", "command": sys.executable, "args": [str(fixture)]},
        discovery_timeout_seconds=30,
        tool_timeout_seconds=30,
    )
    discovered = await elastic.discover_tools()
    assert {t.name for t in discovered} >= set(elastic.REQUIRED_ARGUMENTS)
    result = await elastic.call("search_excerpts", {"query": "index", "limit": 2})
    assert result["ok"] and "data/search.md" in json.dumps(result["data"]["result"])
    failed = await elastic.call("search_excerpts", {"query": "fail"})
    assert failed["error"]["code"] == "mcp_tool_error"
    assert "secret-fixture-value" not in json.dumps(failed)
    # Even an advertised extra operation is not part of this client's allowed API.
    assert not (await elastic.call("failing", {}))["ok"]
    files = FilesystemBackend(tmp_path)
    files.ensure_directory("data")
    text = "Exact source.\r\n"
    (tmp_path / "data/a.txt").write_bytes(text.encode())
    toolkit = ElasticTools(elastic, files)
    toolkit._excerpts.make("data/a.txt", 1, 1)
    document_id = str(uuid4())
    (tmp_path / "catalog.json").write_text(
        json.dumps(
            [
                {
                    "document_id": document_id,
                    "original_path": "input/a.txt",
                    "current_path": "data/a.txt",
                    "title": "Fixture",
                    "category": "test",
                    "content_hash": hashlib.sha256(text.encode()).hexdigest(),
                    "indexing_status": "not_indexed",
                }
            ]
        ),
        encoding="utf-8",
    )
    written = await toolkit.tools[0].ainvoke(
        {
            "document": {
                "document_id": document_id,
                "current_path": "data/a.txt",
                "title": "Fixture",
                "category": "test",
                "excerpts": [{"start_line": 1, "end_line": 1}],
            }
        }
    )
    assert written["ok"]
    assert json.loads(written["data"]["result"][0]["text"])["count"] == 1


async def test_discovery_timeout():
    elastic = adapter(discovery_timeout_seconds=0.01)

    async def slow(**kwargs):
        await asyncio.sleep(1)

    elastic._client.get_tools = slow
    with pytest.raises(MCPConnectionError, match="discovery exceeded"):
        await elastic.discover_tools()


async def test_discovery_failure_does_not_expose_secrets():
    elastic = adapter()
    elastic._client.get_tools = AsyncMock(side_effect=RuntimeError("Authorization: secret-key"))
    with pytest.raises(MCPConnectionError) as caught:
        await elastic.discover_tools()
    assert "secret-key" not in str(caught.value)


@pytest.mark.parametrize("kind", ["empty", "missing", "duplicate", "schema"])
async def test_invalid_capabilities_fail_discovery(kind):
    tools = remote_tools()
    if kind == "empty":
        tools = []
    elif kind == "missing":
        tools.pop()
    elif kind == "duplicate":
        tools.append(tools[0])
    else:

        async def wrong(foo: str) -> str:
            return foo

        tools[1] = StructuredTool.from_function(
            coroutine=wrong,
            name="search_excerpts",
            description="Wrong schema.",
        )
    elastic = adapter()
    elastic._client.get_tools = AsyncMock(return_value=tools)
    with pytest.raises(MCPConnectionError):
        await elastic.discover_tools()
    assert not (await elastic.call("search_excerpts", {"query": "index"}))["ok"]


async def test_call_timeout_is_an_observation():
    async def slow(query: str, limit: int = 3) -> str:
        await asyncio.sleep(1)
        return query

    elastic = adapter(tool_timeout_seconds=0.01)
    elastic._client.get_tools = AsyncMock(return_value=remote_tools(slow))
    await elastic.discover_tools()
    assert (await elastic.call("search_excerpts", {"query": "index"}))["error"]["code"] == "timeout"


async def test_output_is_bounded():
    async def large(query: str, limit: int = 3) -> str:
        return "я" * 1000

    elastic = adapter(max_output_chars=50)
    elastic._client.get_tools = AsyncMock(return_value=remote_tools(large))
    await elastic.discover_tools()
    result = await elastic.call("search_excerpts", {"query": "index"})
    assert result["data"]["truncated"] and len(result["data"]["result"]) == 50

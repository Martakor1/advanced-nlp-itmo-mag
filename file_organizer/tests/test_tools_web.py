"""Tool boundary contracts and bounded HTTP behavior, without external services."""

from __future__ import annotations

import asyncio
import inspect
import json

import httpx
import pytest
from langchain_core.tools import StructuredTool
from pydantic import BaseModel
from pydantic.v1 import BaseModel as BaseModelV1
from tool_helpers import invoke_tool

from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool


def as_dict(observation):
    return json.loads(observation) if isinstance(observation, str) else observation


@pytest.fixture
def local_tools(tmp_path):
    (tmp_path / "input").mkdir()
    (tmp_path / "input" / "notes.md").write_text("First\nSecond\n", encoding="utf-8")
    files = FilesystemBackend(tmp_path)
    web = WebFetcherTool(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text="Page"))
    )
    return FilesystemTools(files, web)


def test_exactly_eight_described_typed_tools(local_tools):
    assert {tool.name for tool in local_tools.tools} == {
        "cat",
        "head",
        "tail",
        "grep",
        "ls",
        "write",
        "move",
        "web_fetch",
    }
    for tool in local_tools.tools:
        assert tool.description
        schema = tool.tool_call_schema.model_json_schema()
        assert schema["properties"]
        assert "runtime" not in schema["properties"]
        assert not {"backend", "files", "web", "max_output_chars"} & schema["properties"].keys()
        assert "self" not in schema["properties"]
        assert inspect.ismethod(tool.func)
        assert tool.func.__self__ is local_tools
        assert tool.description.startswith(inspect.getdoc(tool.func).split("\n\n")[0])
        assert all(field.get("description") for field in schema["properties"].values())


def test_bound_tools_keep_different_workspaces_isolated(tmp_path):
    first_backend = FilesystemBackend(tmp_path / "first")
    second_backend = FilesystemBackend(tmp_path / "second")
    first_backend.write_text("note.txt", "first collection", "overwrite")
    second_backend.write_text("note.txt", "second collection", "overwrite")
    first = FilesystemTools(first_backend, WebFetcherTool())
    second = FilesystemTools(second_backend, WebFetcherTool())
    assert invoke_tool(first, "cat", path="note.txt")["data"]["text"] == "first collection"
    assert invoke_tool(second, "cat", path="note.txt")["data"]["text"] == "second collection"
    assert invoke_tool(first, "cat", path="note.txt")["data"]["text"] == "first collection"


@pytest.mark.parametrize("n", [0, -1, True, 1.5, "3"])
@pytest.mark.parametrize("name", ["head", "tail"])
def test_invalid_line_count_is_observation(local_tools, name, n):
    result = invoke_tool(local_tools, name, path="input/notes.md", n=n)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_arguments"


def test_missing_argument_is_observation(local_tools):
    result = invoke_tool(local_tools, "cat")
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_arguments"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("handler", ["local", "mcp"])
def test_validation_handler_accepts_pydantic_v1_and_v2(local_tools, legacy, handler):
    class ModernArguments(BaseModel):
        n: int

    class LegacyArguments(BaseModelV1):
        n: int

    selected = StructuredTool.from_function(
        func=lambda n: n,
        name="validation_fixture",
        description="Exercise the framework's validation error handler contract.",
        args_schema=LegacyArguments if legacy else ModernArguments,
        handle_validation_error=(
            local_tools.tools[0].handle_validation_error
            if handler == "local"
            else ElasticTools.handle_tool_validation_error
        ),
    )
    result = json.loads(selected.invoke({"n": "private-validation-input"}))
    assert result["error"]["code"] == "invalid_arguments"
    assert "private-validation-input" not in result["error"]["message"]


def test_tool_delegation_and_async_execution(local_tools):
    result = asyncio.run(
        next(t for t in local_tools.tools if t.name == "head").ainvoke(
            {"path": "input/notes.md", "n": 1}
        )
    )
    assert result["ok"] is True
    assert "First" in result["data"]["text"]
    assert "Second" not in result["data"]["text"]
    assert local_tools.head("input/notes.md", 1) == result
    missing = invoke_tool(local_tools, "cat", path="input/missing.md")
    assert missing["ok"] is False
    assert set(missing) == {"ok", "data", "error"}


def test_web_redirect_text_and_metadata():
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/page"})
        return httpx.Response(
            200, headers={"Content-Type": "text/html; charset=utf-8"}, text="<p>Привет</p>"
        )

    result = (
        WebFetcherTool(transport=httpx.MockTransport(handler))
        .fetch("https://example.test/start")
        .to_dict()
    )
    assert result["ok"] is True
    assert result["data"] == {
        "url": "https://example.test/start",
        "final_url": "https://example.test/page",
        "status": 200,
        "text": "<p>Привет</p>",
        "truncated": False,
    }


@pytest.mark.parametrize(
    "max_bytes, max_output_chars, expected_length",
    [(8, 50, 8), (50, 7, 7)],
)
def test_web_output_is_bounded(tmp_path, max_bytes, max_output_chars, expected_length):
    fetcher = WebFetcherTool(
        max_bytes=max_bytes,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text="x" * 100)),
    )
    toolkit = FilesystemTools(
        FilesystemBackend(tmp_path), fetcher, max_output_chars=max_output_chars
    )
    result = invoke_tool(toolkit, "web_fetch", url="https://example.test/page")
    assert result["ok"] is True
    assert len(result["data"]["text"]) == expected_length
    assert result["data"]["truncated"] is True


def test_fetcher_keeps_http_body_and_tool_limits_unicode_output(tmp_path):
    text = "Я" * 13_000
    fetcher = WebFetcherTool(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=text))
    )
    raw = fetcher.fetch("https://example.test/page")
    assert raw.data["text"] == text and not raw.data["truncated"]
    toolkit = FilesystemTools(FilesystemBackend(tmp_path), fetcher, max_output_chars=7)
    result = invoke_tool(toolkit, "web_fetch", url="https://example.test/page")
    assert result["data"]["text"] == "Я" * 7
    assert result["data"]["truncated"]
    assert result["data"]["status"] == 200


def test_web_http_error_has_status_observation():
    fetcher = WebFetcherTool(transport=httpx.MockTransport(lambda request: httpx.Response(404)))
    result = fetcher.fetch("https://example.test/missing").to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "http_error"
    assert result["data"]["status"] == 404


def test_web_timeout_is_observation():
    def handler(request):
        raise httpx.ReadTimeout("Simulated timeout", request=request)

    result = (
        WebFetcherTool(transport=httpx.MockTransport(handler))
        .fetch("https://example.test/page")
        .to_dict()
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "timeout"
    assert result["data"]["url"] == "https://example.test/page"
    assert result["data"]["status"] is None


def test_web_network_error_is_observation():
    def handler(request):
        raise httpx.ConnectError("No service", request=request)

    fetcher = WebFetcherTool(transport=httpx.MockTransport(handler))
    result = fetcher.fetch("https://example.test/page").to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "http_request_error"


@pytest.mark.parametrize(
    "location", ["file:///etc/passwd", "https://user:secret@example.test/page"]
)
def test_web_redirect_url_is_validated_before_request(location):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": location})

    fetcher = WebFetcherTool(transport=httpx.MockTransport(handler))
    result = fetcher.fetch("https://example.test/start").to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_url"
    assert calls == ["https://example.test/start"]
    assert "secret" not in str(result)


def test_web_redirect_count_is_bounded():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "/again"})

    fetcher = WebFetcherTool(transport=httpx.MockTransport(handler))
    result = fetcher.fetch("https://example.test/start").to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "too_many_redirects"
    assert len(calls) == 6


def test_web_binary_response_is_rejected():
    fetcher = WebFetcherTool(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"Content-Type": "image/png"}, content=b"PNG"
            )
        ),
    )
    result = fetcher.fetch("https://example.test/image").to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "unsupported_content_type"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.test/a",
        "relative.txt",
        "https://user:secret@example.test",
        "http://example.test:99999",
    ],
)
def test_web_invalid_url_does_not_make_request(url):
    def handler(request):
        pytest.fail("Invalid URL must be rejected before networking")

    result = WebFetcherTool(transport=httpx.MockTransport(handler)).fetch(url).to_dict()
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_url"

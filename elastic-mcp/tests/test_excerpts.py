import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sdk_helpers import repository

from elastic_mcp.adapter.in_.server import create_server
from elastic_mcp.core.excerpt import Excerpt
from elastic_mcp.core.storage_error import StorageError
from elastic_mcp.core.upsert_excerpts_request import UpsertExcerptsRequest
from elastic_mcp.usecase.exerpts_usecase import ExcerptsUseCase

INDEXED_AT = datetime(2026, 12, 6, tzinfo=UTC)


def records(request):
    return {e.excerpt_id: e.model_dump(mode="json") for e in request.to_model(INDEXED_AT)}


def document() -> UpsertExcerptsRequest:
    text = "Индекс\r\nBM25\n"
    return UpsertExcerptsRequest(
        document_id=str(uuid4()),
        current_path="data/courses/a.md",
        title="Индекс",
        category="courses",
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
        excerpts=[{"start_line": 1, "end_line": 2, "text": text}],
    )


@pytest.mark.parametrize(
    "change",
    [
        {"current_path": "../secret"},
        {"current_path": "data/../secret"},
        {"current_path": "data/a\\b"},
        {"current_path": "input/a.md"},
        {"document_id": "path-is-not-id"},
        {"content_hash": "invalid"},
        {"excerpts": [{"start_line": 1, "end_line": 1, "text": ""}]},
        {"excerpts": [{"start_line": 2, "end_line": 1, "text": "x"}]},
        {"excerpts": [{"start_line": 0, "end_line": 1, "text": "x"}]},
        {"excerpts": []},
    ],
)
def test_invalid_ranges_and_metadata_rejected(change):
    with pytest.raises(ValidationError):
        UpsertExcerptsRequest.model_validate({**document().model_dump(), **change})


def test_id_is_stable_across_moves_but_changes_with_version():
    doc = document()
    assert records(doc) == records(doc)
    moved = UpsertExcerptsRequest.model_validate(
        {**doc.model_dump(), "current_path": "data/new/a.md"}
    )
    assert list(records(moved)) == list(records(doc))
    changed = "Новый индекс\n"
    updated = UpsertExcerptsRequest.model_validate(
        {
            **doc.model_dump(),
            "content_hash": hashlib.sha256(changed.encode()).hexdigest(),
            "excerpts": [{"start_line": 1, "end_line": 1, "text": changed}],
        }
    )
    assert set(records(updated)).isdisjoint(records(doc))


async def test_rest_upsert_checks_bulk_then_removes_old_selections():
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("_bulk"):
            return httpx.Response(
                200, json={"errors": False, "items": [{"index": {"status": 200}}]}
            )
        if request.method == "PUT":
            return httpx.Response(200, json={"acknowledged": True})
        return httpx.Response(200, json={"failures": [], "version_conflicts": 0})

    repo = repository(handle)
    doc = document()
    first = await repo.upsert(doc.to_model(INDEXED_AT))
    second = await repo.upsert(doc.to_model(INDEXED_AT))
    assert first == second
    assert json.loads(requests[0].content.splitlines()[0]) == json.loads(
        requests[2].content.splitlines()[0]
    )
    assert [r.url.path for r in requests] == [
        "/_bulk",
        "/test/_delete_by_query",
        "/_bulk",
        "/test/_delete_by_query",
    ]
    lines = requests[0].content.decode().splitlines()
    assert json.loads(lines[1])["text"] == doc.excerpts[0].text
    assert requests[0].url.params["refresh"] == "wait_for"
    deletion = json.loads(requests[1].content)
    assert deletion["query"]["bool"]["must_not"][0]["ids"]["values"] == list(records(doc))


@pytest.mark.parametrize(
    "response",
    [
        {"errors": True, "items": [{"index": {"status": 429}}]},
        {"errors": False, "items": [{"index": {"status": 500}}]},
    ],
)
async def test_partial_bulk_failure_is_error_and_never_deletes(response):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=response if request.url.path.endswith("_bulk") else {})

    repo = repository(handle)
    with pytest.raises(StorageError):
        await repo.upsert(document().to_model(INDEXED_AT))
    assert not any("delete_by_query" in str(r.url) for r in requests)


async def test_sync_errors_are_not_success_and_retry_uses_parameters():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"version_conflicts": 1, "failures": []})

    repo = repository(handle)
    with pytest.raises(StorageError):
        await repo.sync_path(str(uuid4()), "data/new.md")
    body = json.loads(requests[-1].content)
    assert body["script"]["params"]["path"] == "data/new.md"


@pytest.mark.parametrize("kind", ["timeout", "http"])
async def test_safe_transport_errors(kind):
    def handle(request):
        if kind == "timeout":
            raise httpx.ReadTimeout("secret")
        return httpx.Response(503, json={"error": "secret"})

    repo = repository(handle)
    with pytest.raises(StorageError) as error:
        await repo.search("index", 3)
    assert "secret" not in str(error.value)


async def test_search_budget_does_not_cut_exact_text():
    doc = document()
    source = next(iter(records(doc).values()))
    source["text"] = "я" * 4000

    def handle(request):
        return httpx.Response(
            200,
            json={
                "hits": {
                    "hits": [{"_id": str(i), "_score": 1, "_source": source} for i in range(10)]
                }
            },
        )

    repo = repository(handle)
    result = await repo.search("индекс", 10)
    assert result["truncated"] and len(result["hits"]) == 2
    assert result["hits"][0]["text"] == source["text"]


async def test_mcp_tool_schema_and_error_boundary():
    class BrokenRepository:
        async def upsert(self, document):
            raise StorageError("Elasticsearch unavailable")

    server = create_server(ExcerptsUseCase(BrokenRepository()))
    tools = await server.list_tools()
    assert {tool.name for tool in tools} == {
        "upsert_excerpts",
        "search_excerpts",
        "sync_document_path",
    }
    schema = next(t for t in tools if t.name == "upsert_excerpts").inputSchema
    assert "document" in schema["properties"]
    with pytest.raises(Exception, match="Elasticsearch unavailable"):
        await server.call_tool("upsert_excerpts", {"document": document().model_dump()})


async def test_mcp_handler_converts_request_to_domain_entities():
    received = []

    class CapturingRepository:
        async def upsert(self, excerpts):
            received.extend(excerpts)
            return {"count": len(excerpts)}

    request = document()
    server = create_server(ExcerptsUseCase(CapturingRepository()))
    await server.call_tool("upsert_excerpts", {"document": request.model_dump()})
    assert len(received) == 1 and isinstance(received[0], Excerpt)
    excerpt = received[0]
    assert excerpt.document_id == request.document_id
    assert excerpt.text == request.excerpts[0].text
    assert excerpt.content_hash == request.content_hash
    assert excerpt.indexed_at.utcoffset().total_seconds() == 0
    assert excerpt.excerpt_id in records(request)


@pytest.mark.parametrize("kind", ["empty", "different_document", "different_version", "duplicate"])
async def test_invalid_domain_batch_never_reaches_elasticsearch(kind):
    requests = []

    def handle(request):
        requests.append(request)
        raise AssertionError("Invalid batch reached Elasticsearch")

    repo = repository(handle)
    entities = document().to_model(INDEXED_AT)
    if kind == "empty":
        entities = []
    elif kind == "different_document":
        entities.append(entities[0].model_copy(update={"document_id": str(uuid4())}))
    elif kind == "different_version":
        entities.append(entities[0].model_copy(update={"content_hash": "0" * 64}))
    else:
        entities.append(entities[0])
    with pytest.raises(ValueError):
        await repo.upsert(entities)
    assert requests == []

import hashlib
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import ElasticsearchMCPAdapter
from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.filesystem_error import FilesystemError


@pytest.fixture
def setup(tmp_path):
    files = FilesystemBackend(tmp_path)
    files.ensure_directory("data")
    files.ensure_directory("input")
    raw = "Индекс\r\nBM25\n".encode()
    (tmp_path / "data/a.txt").write_bytes(raw)
    client = AsyncMock(spec=ElasticsearchMCPAdapter)
    toolkit = ElasticTools(client, files)
    document = {
        "document_id": str(uuid4()),
        "current_path": "data/a.txt",
        "title": "Индекс",
        "category": "course",
        "excerpts": [{"start_line": 1, "end_line": 2, "summary": ""}],
    }
    toolkit._excerpts.make("data/a.txt", 1, 2)
    (tmp_path / "catalog.json").write_text(
        json.dumps(
            [
                {
                    **{key: value for key, value in document.items() if key != "excerpts"},
                    "original_path": "input/a.txt",
                    "content_hash": hashlib.sha256(raw).hexdigest(),
                    "indexing_status": "not_indexed",
                }
            ]
        ),
        encoding="utf-8",
    )
    client.call.return_value = {
        "ok": True,
        "data": {
            "result": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "document_id": document["document_id"],
                            "count": 1,
                        }
                    ),
                }
            ]
        },
        "error": None,
    }
    return toolkit, client, document


async def invoke(toolkit, name, args):
    result = await next(t for t in toolkit.tools if t.name == name).ainvoke(args)
    return json.loads(result) if isinstance(result, str) else result


async def test_explicit_schemas_and_verified_document_forwarding(setup):
    toolkit, client, document = setup
    assert {t.name for t in toolkit.tools} == {
        "elastic_upsert_excerpts",
        "elastic_search_excerpts",
        "elastic_sync_document_path",
    }
    assert all("self" not in t.args and t.description for t in toolkit.tools)
    result = await invoke(toolkit, "elastic_upsert_excerpts", {"document": document})
    assert result["ok"]
    raw = (toolkit._files.root / "data/a.txt").read_bytes()
    client.call.assert_awaited_once_with(
        "upsert_excerpts",
        {
            "document": {
                **document,
                "content_hash": hashlib.sha256(raw).hexdigest(),
                "excerpts": [{**document["excerpts"][0], "text": raw.decode("utf-8")}],
            }
        },
    )


@pytest.mark.parametrize("kind", ["text", "hash", "path", "missing", "range", "duplicate"])
async def test_invalid_document_never_reaches_mcp(setup, kind):
    toolkit, client, document = setup
    if kind == "text":
        document["excerpts"][0]["text"] = "invented"
    elif kind == "hash":
        document["content_hash"] = "0" * 64
    elif kind == "path":
        document["current_path"] = "../secret"
    elif kind == "missing":
        document["current_path"] = "data/missing.txt"
    elif kind == "range":
        document["excerpts"][0]["end_line"] = 99
    else:
        document["excerpts"].append(document["excerpts"][0].copy())
    result = await invoke(toolkit, "elastic_upsert_excerpts", {"document": document})
    assert not result["ok"]
    client.call.assert_not_called()


@pytest.mark.parametrize("field", ["title", "category"])
async def test_index_metadata_must_match_catalog_before_mcp(setup, field):
    toolkit, client, document = setup
    before = (toolkit._files.root / "catalog.json").read_bytes()
    expected = document[field]
    document[field] = "Different metadata"
    result = await invoke(toolkit, "elastic_upsert_excerpts", {"document": document})
    assert result["error"]["code"] == "catalog_metadata_mismatch"
    assert field in result["error"]["message"]
    assert expected in result["error"]["message"]
    assert document[field] in result["error"]["message"]
    client.call.assert_not_called()
    assert (toolkit._files.root / "catalog.json").read_bytes() == before


async def test_data_symlink_cannot_index_input_file(setup, tmp_path):
    toolkit, client, document = setup
    target = tmp_path / "input/a.txt"
    target.write_bytes((tmp_path / "data/a.txt").read_bytes())
    try:
        (tmp_path / "data/link.txt").symlink_to(target)
    except OSError:
        pytest.skip("Symlinks not available")
    document["current_path"] = "data/link.txt"
    assert not (await invoke(toolkit, "elastic_upsert_excerpts", {"document": document}))["ok"]
    client.call.assert_not_called()


@pytest.mark.parametrize(
    "args", [{"query": " "}, {"query": "index", "limit": 0}, {"query": "index", "limit": "3"}]
)
async def test_invalid_search_is_local_observation(setup, args):
    toolkit, client, _ = setup
    assert not (await invoke(toolkit, "elastic_search_excerpts", args))["ok"]
    client.call.assert_not_called()


async def test_search_and_sync_use_named_mcp_operations(setup):
    toolkit, client, document = setup
    await invoke(toolkit, "elastic_search_excerpts", {"query": "index", "limit": 2})
    client.call.assert_awaited_with("search_excerpts", {"query": "index", "limit": 2})
    await invoke(
        toolkit,
        "elastic_sync_document_path",
        {
            "document_id": document["document_id"],
            "current_path": "data/a.txt",
        },
    )
    client.call.assert_awaited_with(
        "sync_document_path",
        {
            "document_id": document["document_id"],
            "current_path": "data/a.txt",
        },
    )


async def test_invalid_sync_never_reaches_mcp(setup):
    toolkit, client, document = setup
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {
            "document_id": document["document_id"],
            "current_path": "data/missing.txt",
        },
    )
    assert not result["ok"]
    client.call.assert_not_called()


def read_catalog(toolkit):
    return json.loads((toolkit._files.root / "catalog.json").read_text(encoding="utf-8"))[0]


async def indexed_move(setup):
    toolkit, client, document = setup
    assert (await invoke(toolkit, "elastic_upsert_excerpts", {"document": document}))["ok"]
    before = read_catalog(toolkit)
    source = (toolkit._files.root / document["current_path"]).read_bytes()
    new_path = "data/relocated/a.txt"
    files = FilesystemTools(toolkit._files, WebFetcherTool())
    moved = files.move(document["current_path"], new_path)
    assert moved["ok"]
    assert not (toolkit._files.root / document["current_path"]).exists()
    assert (toolkit._files.root / new_path).read_bytes() == source
    client.reset_mock()
    return toolkit, client, document, before, new_path


def confirmed_sync(document_id, current_path, matched=1):
    return {
        "ok": True,
        "data": {
            "result": {
                "document_id": document_id,
                "current_path": current_path,
                "matched": matched,
                "updated": matched,
            },
            "truncated": False,
        },
        "error": None,
    }


async def test_sync_updates_catalog_before_mcp_and_immediately_on_success(setup):
    toolkit, client, document, before, new_path = await indexed_move(setup)

    async def remote(name, arguments):
        during = read_catalog(toolkit)
        assert during["current_path"] == new_path
        assert during["indexing_status"] == "pending_sync"
        return confirmed_sync(document["document_id"], new_path, matched=2)

    client.call.side_effect = remote
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {"document_id": document["document_id"], "current_path": new_path},
    )
    assert result["ok"]
    assert result["data"]["catalog_updated"]
    assert result["data"]["catalog_status"] == "indexed"
    after = read_catalog(toolkit)
    assert after["current_path"] == new_path
    assert after["indexing_status"] == "indexed"
    for field in ("document_id", "original_path", "title", "category", "content_hash"):
        assert after[field] == before[field]
    client.call.assert_awaited_once_with(
        "sync_document_path", {"document_id": document["document_id"], "current_path": new_path}
    )


async def test_failed_sync_keeps_new_catalog_path_pending_then_retry_marks_indexed(setup):
    toolkit, client, document, before, new_path = await indexed_move(setup)
    arguments = {"document_id": document["document_id"], "current_path": new_path}
    client.call.return_value = {
        "ok": False,
        "data": None,
        "error": {"code": "timeout", "message": "Backend unavailable"},
    }
    failed = await invoke(toolkit, "elastic_sync_document_path", arguments)
    assert failed["ok"] is False
    assert failed["data"]["catalog_status"] == "pending_sync"
    pending = read_catalog(toolkit)
    assert pending["current_path"] == new_path
    assert pending["indexing_status"] == "pending_sync"
    assert "timeout" in pending["note"]
    assert pending["document_id"] == before["document_id"]
    client.call.return_value = confirmed_sync(document["document_id"], new_path)
    retried = await invoke(toolkit, "elastic_sync_document_path", arguments)
    assert retried["ok"]
    assert read_catalog(toolkit)["indexing_status"] == "indexed"
    assert read_catalog(toolkit)["note"] == ""


@pytest.mark.parametrize("kind", ["zero", "wrong_id", "wrong_path", "truncated", "boolean"])
async def test_unconfirmed_sync_is_pending_error_observation(setup, kind):
    toolkit, client, document, _, new_path = await indexed_move(setup)
    response = confirmed_sync(document["document_id"], new_path)
    body = response["data"]["result"]
    if kind == "zero":
        body["matched"] = 0
    elif kind == "wrong_id":
        body["document_id"] = str(uuid4())
    elif kind == "wrong_path":
        body["current_path"] = "data/another.txt"
    elif kind == "boolean":
        body["matched"] = True
    else:
        response["data"]["truncated"] = True
    client.call.return_value = response
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {"document_id": document["document_id"], "current_path": new_path},
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "sync_unconfirmed"
    assert read_catalog(toolkit)["indexing_status"] == "pending_sync"


async def test_changed_moved_file_never_syncs_or_changes_catalog(setup):
    toolkit, client, document, before, new_path = await indexed_move(setup)
    (toolkit._files.root / new_path).write_text("Changed source", encoding="utf-8")
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {"document_id": document["document_id"], "current_path": new_path},
    )
    assert result["error"]["code"] == "catalog_hash_mismatch"
    client.call.assert_not_called()
    assert read_catalog(toolkit) == before


async def test_sync_rejects_another_catalog_documents_path(setup):
    toolkit, client, document, before, new_path = await indexed_move(setup)
    conflict = {**before, "document_id": str(uuid4()), "current_path": new_path}
    (toolkit._files.root / "catalog.json").write_text(
        json.dumps([before, conflict]), encoding="utf-8"
    )
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {"document_id": document["document_id"], "current_path": new_path},
    )
    assert result["error"]["code"] == "catalog_path_conflict"
    client.call.assert_not_called()
    actual = json.loads((toolkit._files.root / "catalog.json").read_text(encoding="utf-8"))
    assert actual == [before, conflict]


async def test_confirmed_sync_reports_catalog_write_failure_separately(setup, monkeypatch):
    toolkit, client, document, _, new_path = await indexed_move(setup)
    client.call.return_value = confirmed_sync(document["document_id"], new_path)

    def failed_mark(*args):
        raise FilesystemError("io_error", "Catalog write failed")

    monkeypatch.setattr(toolkit._catalog, "mark", failed_mark)
    result = await invoke(
        toolkit,
        "elastic_sync_document_path",
        {"document_id": document["document_id"], "current_path": new_path},
    )
    assert result["error"]["code"] == "catalog_update_failed"
    assert result["data"]["index_updated"] is True
    assert result["data"]["catalog_updated"] is False
    assert read_catalog(toolkit)["indexing_status"] == "pending_sync"

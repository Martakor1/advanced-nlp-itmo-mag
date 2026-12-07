import hashlib
import json
from uuid import uuid4

from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.document import Document


def test_empty_document_catalog_record_and_rejected_legacy_shape(tmp_path):
    tool = FilesystemTools(FilesystemBackend(tmp_path), WebFetcherTool())
    document = Document(
        document_id=str(uuid4()),
        original_path="input/empty.txt",
        current_path="data/review/empty.txt",
        title="Пустой файл",
        category="review",
        content_hash=hashlib.sha256(b"").hexdigest(),
        indexing_status="not_indexed",
        note="Документ пуст, выдержки не индексируются",
    )
    content = json.dumps([document.model_dump()], ensure_ascii=False)
    assert tool.write("catalog.json", content, "overwrite")["ok"]
    before = (tmp_path / "catalog.json").read_bytes()
    invalid = tool.write("catalog.json", '[{"path":"data/a.txt"}]', "overwrite")
    assert invalid["error"]["code"] == "invalid_catalog"
    assert (tmp_path / "catalog.json").read_bytes() == before
    assert not tool.write("catalog.json", content, "append")["ok"]
    duplicate = json.dumps([document.model_dump(), document.model_dump()])
    failure = tool.write("catalog.json", duplicate, "overwrite")
    assert not failure["ok"]
    assert document.document_id in failure["error"]["message"]
    assert document.current_path in failure["error"]["message"]
    assert (tmp_path / "catalog.json").read_bytes() == before


def test_catalog_replacement_cannot_drop_existing_document_records(tmp_path):
    tool = FilesystemTools(FilesystemBackend(tmp_path), WebFetcherTool())
    first = Document(
        document_id=str(uuid4()),
        original_path="input/first.md",
        current_path="data/courses/first.md",
        title="First document",
        category="courses",
        content_hash=hashlib.sha256(b"First document\n").hexdigest(),
        indexing_status="not_indexed",
    )
    second = first.model_copy(
        update={
            "document_id": str(uuid4()),
            "original_path": "input/second.md",
            "current_path": "data/courses/second.md",
            "title": "Second document",
        }
    )
    complete = json.dumps([first.model_dump(), second.model_dump()])
    assert tool.write("catalog.json", complete, "overwrite")["ok"]
    before = (tmp_path / "catalog.json").read_bytes()

    first.indexing_status = "indexed"
    partial = json.dumps([first.model_dump()])
    failed = tool.write("catalog.json", partial, "overwrite")
    assert failed["error"]["code"] == "invalid_catalog"
    assert second.document_id in failed["error"]["message"]
    assert second.current_path in failed["error"]["message"]
    assert "preserve all existing" in failed["error"]["message"]
    assert (tmp_path / "catalog.json").read_bytes() == before

    # A full replacement may update statuses/paths and append a new document.
    second.current_path = "data/courses/archive/second.md"
    second.indexing_status = "pending_sync"
    third = first.model_copy(
        update={
            "document_id": str(uuid4()),
            "original_path": "input/third.md",
            "current_path": "data/courses/third.md",
            "title": "Third document",
            "indexing_status": "not_indexed",
        }
    )
    expected = [first.model_dump(), second.model_dump(), third.model_dump()]
    assert tool.write("catalog.json", json.dumps(expected), "overwrite")["ok"]
    assert json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8")) == expected

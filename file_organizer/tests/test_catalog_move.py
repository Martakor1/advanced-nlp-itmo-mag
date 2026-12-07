"""The real application move maintains the catalog without any model write calls."""

import hashlib
import json
from uuid import UUID

import pytest

from file_organizer.core.config import Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent
from file_organizer.core.filesystem_error import FilesystemError


@pytest.fixture
async def agent(tmp_path):
    app = FileOrganizerAgent(Settings(workspace_root=tmp_path, elasticsearch_enabled=False))
    await app.initialize(with_conversation=False)
    yield app
    await app.close()


async def move(agent, source, destination):
    registered = next(tool for tool in agent.local_tools if tool.name == "move")
    return await registered.ainvoke({"source": source, "destination": destination})


def catalog(agent):
    return json.loads((agent.settings.workspace_root / "catalog.json").read_text(encoding="utf-8"))


def add_source(agent, path, raw):
    target = agent.settings.workspace_root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)


async def test_application_move_registers_12_sources_and_2_arrivals_without_model_catalog_write(
    agent,
):
    fixtures = {
        "courses/note.md": ("courses", b"# Search lecture\r\nBM25 and inverted index.\r\n"),
        "projects/note.md": ("projects", b"# Atlas project\nSearch release is due in May.\n"),
        "empty.txt": ("review", b""),
        "ambiguous.md": ("review", b"Course prototype or commercial search project?\n"),
        "algorithms.md": ("courses", b"Binary search lecture\nComplexity is logarithmic.\n"),
        "nlp.md": ("courses", b"NLP seminar\nCompare tokenization methods.\n"),
        "atlas.md": ("projects", b"Atlas API\nImplement the search endpoint.\n"),
        "meeting.md": ("team", b"Team meeting\nReview the release on Friday.\n"),
        "backup.md": ("instructions", b"Backup guide\nVerify restoration weekly.\n"),
        "deploy.md": ("instructions", b"Deployment guide\nCheck health before rollout.\n"),
        "retro.md": ("team", b"Retrospective\nReduce batch size next sprint.\n"),
        "api.md": ("projects", b"API contract\nPagination starts from one.\n"),
    }
    for source, (_, raw) in fixtures.items():
        add_source(agent, "input/" + source, raw)
    returned = {}
    for source, (topic, raw) in fixtures.items():
        destination = f"data/{topic}/{source.rsplit('/', 1)[-1]}"
        result = await move(agent, "input/" + source, destination)
        assert result["ok"] and result["data"]["catalog_updated"]
        document = result["data"]["document"]
        returned[source] = document
        assert str(UUID(document["document_id"])) == document["document_id"]
        assert document["original_path"] == "input/" + source
        assert document["current_path"] == destination
        assert document["category"] == topic
        assert document["content_hash"] == hashlib.sha256(raw).hexdigest()
        assert not (agent.settings.workspace_root / ("input/" + source)).exists()
        assert (agent.settings.workspace_root / destination).read_bytes() == raw
    before = catalog(agent)
    assert len(before) == 12
    assert len({item["document_id"] for item in before}) == 12
    assert returned["courses/note.md"]["document_id"] != returned["projects/note.md"]["document_id"]
    assert returned["empty.txt"]["title"] == "empty.txt"
    assert returned["empty.txt"]["indexing_status"] == "not_indexed"
    assert returned["empty.txt"]["note"]

    for filename in ("arrival-one.md", "arrival-two.txt"):
        add_source(agent, "input/" + filename, ("New source: " + filename + "\n").encode())
    listing = agent.toolkit.ls("input")
    assert {item["name"] for item in listing["data"]["entries"]} >= {
        "arrival-one.md",
        "arrival-two.txt",
    }
    for filename in ("arrival-one.md", "arrival-two.txt"):
        result = await move(agent, "input/" + filename, "data/projects/" + filename)
        assert result["ok"]
    after = catalog(agent)
    assert len(after) == 14
    assert {item["document_id"] for item in before} <= {item["document_id"] for item in after}
    assert all(item in after for item in before)


async def test_application_indexed_move_preserves_identity_and_immediately_marks_pending(agent):
    raw = b"# Search project\nStable navigation identity.\n"
    add_source(agent, "input/project.md", raw)
    initial = await move(agent, "input/project.md", "data/projects/project.md")
    before = initial["data"]["document"]
    agent.catalog_backend.mark(before, "indexed")
    result = await move(agent, "data/projects/project.md", "data/courses/project.md")
    assert result["ok"] and result["data"]["catalog_updated"]
    current = catalog(agent)[0]
    assert current["current_path"] == "data/courses/project.md"
    assert current["indexing_status"] == "pending_sync"
    for field in ("document_id", "original_path", "title", "category", "content_hash"):
        assert current[field] == before[field]
    assert current["category"] == "projects"
    assert not (agent.settings.workspace_root / "data/projects/project.md").exists()
    assert (agent.settings.workspace_root / "data/courses/project.md").read_bytes() == raw


async def test_invalid_catalog_prevents_physical_move(agent):
    add_source(agent, "input/a.md", b"Source text\n")
    (agent.settings.workspace_root / "catalog.json").write_text("{", encoding="utf-8")
    result = await move(agent, "input/a.md", "data/review/a.md")
    assert result["error"]["code"] == "invalid_catalog"
    assert (agent.settings.workspace_root / "input/a.md").exists()
    assert not (agent.settings.workspace_root / "data/review/a.md").exists()


async def test_catalog_commit_failure_reports_completed_physical_move(agent, monkeypatch):
    raw = b"Source text\n"
    add_source(agent, "input/a.md", raw)

    def failed_commit(documents):
        raise FilesystemError("io_error", "Catalog storage is unavailable")

    monkeypatch.setattr(agent.catalog_backend, "commit_move", failed_commit)
    result = await move(agent, "input/a.md", "data/review/a.md")
    assert result["ok"] is False
    assert result["error"]["code"] == "catalog_update_failed"
    assert result["data"]["moved"] is True
    assert result["data"]["catalog_updated"] is False
    assert result["data"]["document_id"] == result["data"]["document"]["document_id"]
    assert not (agent.settings.workspace_root / "input/a.md").exists()
    assert (agent.settings.workspace_root / "data/review/a.md").read_bytes() == raw


async def test_changed_tracked_source_is_rejected_before_move(agent):
    add_source(agent, "input/a.md", b"Original source\n")
    assert (await move(agent, "input/a.md", "data/courses/a.md"))["ok"]
    before = (agent.settings.workspace_root / "catalog.json").read_bytes()
    add_source(agent, "data/courses/a.md", b"Externally changed source\n")
    result = await move(agent, "data/courses/a.md", "data/review/a.md")
    assert result["error"]["code"] == "catalog_hash_mismatch"
    assert (agent.settings.workspace_root / "data/courses/a.md").exists()
    assert not (agent.settings.workspace_root / "data/review/a.md").exists()
    assert (agent.settings.workspace_root / "catalog.json").read_bytes() == before

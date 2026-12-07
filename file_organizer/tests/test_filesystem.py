"""Filesystem tools exercise real I/O through a confined reusable backend."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from tool_helpers import invoke_tool

from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.filesystem_error import FilesystemError
from file_organizer.core.tool_result import ToolResult


@pytest.mark.parametrize("error", [FileNotFoundError("private-host-path"), KeyError("key")])
def test_operation_releases_lock_after_mapped_and_unhandled_errors(tmp_path, error):
    backend = FilesystemBackend(tmp_path)
    expected_type = FilesystemError if isinstance(error, FileNotFoundError) else KeyError
    with pytest.raises(expected_type) as caught:
        with backend.locked_io():
            with backend.locked_io():
                raise error
    if isinstance(error, FileNotFoundError):
        assert caught.value.code == "not_found"
        assert "private-host-path" not in str(caught.value)
    else:
        assert caught.value is error

    def acquire_from_another_thread():
        acquired = backend._lock.acquire(timeout=0.2)
        if acquired:
            backend._lock.release()
        return acquired

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(acquire_from_another_thread).result(timeout=2)


def test_operation_preserves_existing_filesystem_error(tmp_path):
    backend = FilesystemBackend(tmp_path)
    error = FilesystemError("outside_workspace", "Outside workspace.")
    with pytest.raises(FilesystemError) as caught:
        with backend.locked_io():
            raise error
    assert caught.value is error
    with backend.locked_io() as value:
        assert value is None


@pytest.fixture
def fs(tmp_path: Path) -> FilesystemBackend:
    backend = FilesystemBackend(tmp_path / "workspace")
    backend.ensure_directory("input")
    backend.ensure_directory("data")
    return backend


def put(fs: FilesystemBackend, path: str, text: str) -> Path:
    target = fs.root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))
    return target


def invoke(fs: FilesystemBackend, name: str, **arguments):
    return invoke_tool(FilesystemTools(fs, WebFetcherTool()), name, **arguments)


def test_result_contract():
    assert ToolResult.success(text="hello").to_dict() == {
        "ok": True,
        "data": {"text": "hello"},
        "error": None,
    }
    assert ToolResult.failure("missing", "Missing").to_dict() == {
        "ok": False,
        "data": None,
        "error": {"code": "missing", "message": "Missing"},
    }


def test_backend_returns_raw_text_metadata_and_mutation_results(fs):
    # Backend has no LangChain schemas, output truncation or ToolResult envelope.
    assert fs.write_text("meta/catalog.json", "{}", "overwrite") == 2
    assert fs.read_text("meta/catalog.json") == "{}"
    assert fs.normalize_path("meta/../meta/catalog.json") == "meta/catalog.json"
    assert fs.is_file("meta/catalog.json")
    assert fs.list_entries("meta") == [{"name": "catalog.json", "type": "file", "size": 2}]
    put(fs, "input/note.txt", "note")
    assert fs.move("input/note.txt", "data/note.txt") == ("input/note.txt", "data/note.txt")
    assert not (fs.root / "input/note.txt").exists()
    with pytest.raises(FilesystemError) as caught:
        fs.write_text("data/note.txt", "replace", "overwrite")
    assert caught.value.code == "protected_document"


def test_cat_head_tail_unicode_and_newlines(fs):
    text = "Один\r\nДва\nТри"
    put(fs, "input/note.md", text)
    assert invoke(fs, "cat", path="input/note.md")["data"]["text"] == text
    assert invoke(fs, "head", path="input/note.md", n=2)["data"]["text"] == "Один\r\nДва\n"
    assert invoke(fs, "tail", path="input/note.md", n=2)["data"]["text"] == "Два\nТри"
    assert invoke(fs, "head", path="input/note.md", n=100)["data"]["text"] == text


def test_empty_tail(fs):
    put(fs, "input/empty.txt", "")
    assert invoke(fs, "tail", path="input/empty.txt", n=5)["data"]["text"] == ""
    assert invoke(fs, "head", path="input/empty.txt", n=5)["data"]["line_count"] == 0


@pytest.mark.parametrize("n", [0, -1, True, 1.5, "2"])
def test_invalid_line_counts_are_observations(fs, n):
    for name in ("head", "tail"):
        result = invoke(fs, name, path="input/note.md", n=n)
        assert not result["ok"]
        assert result["error"]["code"] == "invalid_arguments"


def test_missing_and_directory_are_observations(fs):
    assert invoke(fs, "cat", path="input/missing.md")["error"]["code"] == "not_found"
    assert invoke(fs, "cat", path="input")["error"]["code"] == "not_file"
    assert invoke(fs, "ls", path="input/missing")["error"]["code"] == "not_found"


def test_fresh_stable_single_level_ls(fs):
    put(fs, "input/z.txt", "z")
    put(fs, "input/a/nested.md", "nested")
    assert [entry["name"] for entry in invoke(fs, "ls", path="input")["data"]["entries"]] == [
        "a",
        "z.txt",
    ]
    put(fs, "input/B.txt", "Ю")
    entries = invoke(fs, "ls", path="input")["data"]["entries"]
    assert [entry["name"] for entry in entries] == ["a", "B.txt", "z.txt"]
    assert entries[1]["size"] == 2
    bounded = invoke_tool(
        FilesystemTools(fs, WebFetcherTool(), max_list_entries=1), "ls", path="input"
    )
    assert len(bounded["data"]["entries"]) == 1 and bounded["data"]["truncated"]


def test_literal_recursive_grep_and_limit(fs):
    put(fs, "input/a.md", "regex a.*b\nsecond a.*b\n")
    put(fs, "input/sub/b.txt", "third a.*b\n")
    args = {"pattern": "a.*b", "path": "input", "recursive": True}
    one = invoke(fs, "grep", **args, max_matches=1)["data"]
    assert one["matches"] == [{"path": "input/a.md", "line_number": 1, "text": "regex a.*b"}]
    assert one["has_more"] is True
    all_matches = invoke(fs, "grep", **args, max_matches=10)["data"]
    assert len(all_matches["matches"]) == 3 and not all_matches["has_more"]
    args["recursive"] = False
    assert len(invoke(fs, "grep", **args)["data"]["matches"]) == 2


def test_grep_skips_invalid_utf8_and_large_files_in_folders(fs):
    (fs.root / "input/binary.txt").write_bytes(b"\xff")
    (fs.root / "input/big.md").write_bytes(b"x" * 20_481)
    put(fs, "input/good.md", "needle")
    result = invoke(fs, "grep", pattern="needle", path="input", recursive=True)["data"]
    assert result["skipped_count"] == 2
    assert {item["reason"] for item in result["skipped"]} == {"invalid_utf8", "file_too_large"}
    assert (
        invoke(fs, "grep", pattern="needle", path="input/binary.txt")["error"]["code"]
        == "invalid_utf8"
    )


def test_output_and_input_limits(fs):
    put(fs, "input/note.md", "needle\nneedle\n")
    assert fs.read_text("input/note.md") == "needle\nneedle\n"
    assert invoke_tool(
        FilesystemTools(fs, WebFetcherTool(), max_output_chars=8), "cat", path="input/note.md"
    )["data"] == {
        "path": "input/note.md",
        "text": "needle\nn",
        "truncated": True,
        "content_hash": hashlib.sha256(b"needle\nneedle\n").hexdigest(),
        "line_count": 2,
    }
    grep = invoke_tool(
        FilesystemTools(fs, WebFetcherTool(), max_output_chars=8),
        "grep",
        pattern="needle",
        path="input/note.md",
    )
    assert grep["data"]["truncated"]
    assert sum(len(match["text"]) for match in grep["data"]["matches"]) <= 8
    (fs.root / "input/big.md").write_bytes(b"x" * 20_481)
    assert invoke(fs, "cat", path="input/big.md")["error"]["code"] == "file_too_large"


@pytest.mark.parametrize("path", ["../outside.txt", "input/../../outside.txt"])
def test_traversal_is_rejected(fs, path):
    for name in ("cat", "ls"):
        assert invoke(fs, name, path=path)["error"]["code"] == "outside_workspace"
    assert (
        invoke(fs, "write", path=path, content="bad", mode="overwrite")["error"]["code"]
        == "outside_workspace"
    )
    # Safety belongs to the backend and also applies outside LangChain tool calls.
    with pytest.raises(FilesystemError) as caught:
        fs.read_text(path)
    assert caught.value.code == "outside_workspace"


def test_external_absolute_paths_are_rejected(fs):
    external = fs.root.parent / "outside.txt"
    external.write_text("secret", encoding="utf-8")
    assert invoke(fs, "cat", path=str(external))["error"]["code"] == "outside_workspace"


def test_external_symlinks_cannot_escape(fs):
    external = fs.root.parent / "outside"
    external.mkdir()
    (external / "secret.md").write_text("secret", encoding="utf-8")
    try:
        (fs.root / "input/link").symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this host.")
    assert invoke(fs, "cat", path="input/link/secret.md")["error"]["code"] == "outside_workspace"
    assert (
        invoke(fs, "write", path="input/link/new.md", content="bad", mode="overwrite")["error"][
            "code"
        ]
        == "outside_workspace"
    )
    assert (
        invoke(fs, "move", source="input/link/secret.md", destination="data/stolen.md")["error"][
            "code"
        ]
        == "outside_workspace"
    )
    assert invoke(fs, "ls", path="input")["data"]["entries"] == [
        {"name": "link", "type": "symlink", "size": None}
    ]
    assert (
        invoke(fs, "grep", pattern="secret", path="input", recursive=True)["data"]["matches"] == []
    )


def test_write_service_artifacts_and_modes(fs):
    args = {"path": "meta/catalog.json", "content": "{}", "mode": "overwrite"}
    assert invoke(fs, "write", **args)["ok"]
    args.update(content="\n", mode="append")
    assert invoke(fs, "write", **args)["ok"]
    assert (fs.root / "meta/catalog.json").read_bytes() == b"{}\n"
    args.update(content="new", mode="overwrite")
    assert invoke(fs, "write", **args)["ok"]
    assert (fs.root / "meta/catalog.json").read_bytes() == b"new"
    args["mode"] = "invalid"
    assert invoke(fs, "write", **args)["error"]["code"] == "invalid_arguments"


def test_write_protects_documents(fs):
    original = put(fs, "input/note.md", "original")
    assert (
        invoke(fs, "write", path="input/note.md", content="changed", mode="overwrite")["error"][
            "code"
        ]
        == "protected_document"
    )
    assert original.read_text(encoding="utf-8") == "original"
    assert invoke(fs, "move", source="input/note.md", destination="data/courses/note.md")["ok"]
    assert (
        invoke(fs, "write", path="data/courses/note.md", content="changed", mode="append")["error"][
            "code"
        ]
        == "protected_document"
    )
    assert invoke(
        fs, "write", path="data/courses/README.md", content="Description", mode="overwrite"
    )["ok"]


def test_move_removes_origin_preserves_bytes_and_supports_reorganization(fs):
    original = put(fs, "input/sub/note.md", "Привет\r\n\nworld\n")
    content = original.read_bytes()
    result = invoke(fs, "move", source="input/sub/note.md", destination="data/courses/note.md")
    assert result == {
        "ok": True,
        "data": {"source": "input/sub/note.md", "destination": "data/courses/note.md"},
        "error": None,
    }
    assert not original.exists()
    assert (fs.root / "data/courses/note.md").read_bytes() == content
    assert invoke(fs, "move", source="data/courses/note.md", destination="data/projects/note.md")[
        "ok"
    ]
    assert not (fs.root / "data/courses/note.md").exists()
    assert (fs.root / "data/projects/note.md").read_bytes() == content


def test_move_name_conflict_does_not_change_either_document(fs):
    source = put(fs, "input/note.md", "new")
    destination = put(fs, "data/note.md", "old")
    assert (
        invoke(fs, "move", source="input/note.md", destination="data/note.md")["error"]["code"]
        == "conflict"
    )
    assert source.read_bytes() == b"new" and destination.read_bytes() == b"old"


@pytest.mark.parametrize(
    ("source", "destination"),
    [
        ("catalog.json", "data/catalog.json"),
        ("input/a.md", "input/b.md"),
        ("data/a.md", "catalog.json"),
    ],
)
def test_move_is_only_for_document_organization(fs, source, destination):
    assert (
        invoke(fs, "move", source=source, destination=destination)["error"]["code"]
        == "invalid_move"
    )

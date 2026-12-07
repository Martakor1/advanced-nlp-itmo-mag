"""Prepare exact excerpts and assemble MCP payloads without model-generated text or hashes."""

import hashlib
from typing import Any

from file_organizer.adapter.tool.elastic_backend.upsert_excerpts_document import (
    UpsertExcerptsDocument,
)
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.core.excerpt_limits import MAX_EXCERPT_CHARS
from file_organizer.core.filesystem_error import FilesystemError


class ExcerptBackend:
    MAX_PREPARED = 256

    def __init__(self, files: FilesystemBackend) -> None:
        self._files = files
        self._prepared: dict[tuple[str, int, int], str] = {}

    def make(self, path: str, start_line: int, end_line: int) -> dict[str, Any]:
        with self._files.locked_io():
            path, source, digest = self._read(path)
            excerpt = self._cut(source, start_line, end_line)
            key = (path, start_line, end_line)
            if key not in self._prepared and len(self._prepared) >= self.MAX_PREPARED:
                self._prepared.pop(next(iter(self._prepared)))
            self._prepared[key] = digest
            return {
                "path": path,
                **excerpt,
                "content_hash": digest,
                "char_count": len(excerpt["text"]),
            }

    def prepare(self, document: UpsertExcerptsDocument) -> dict[str, Any]:
        with self._files.locked_io():
            path, source, digest = self._read(document.current_path)
            excerpts = []
            ranges = set()
            for selection in document.excerpts:
                start, end = selection.start_line, selection.end_line
                if (start, end) in ranges:
                    raise FilesystemError("invalid_excerpts", f"Duplicate range {start}..{end}.")
                ranges.add((start, end))
                prepared_hash = self._prepared.get((path, start, end))
                if prepared_hash is None:
                    raise FilesystemError(
                        "excerpt_not_prepared",
                        f"Call make_excerpt for {path}, lines {start}..{end} before indexing.",
                    )
                if prepared_hash != digest:
                    raise FilesystemError(
                        "source_changed",
                        "File changed after make_excerpt; read it and prepare excerpts again.",
                    )
                excerpts.append({**self._cut(source, start, end), "summary": selection.summary})
            return {
                **document.model_dump(exclude={"excerpts"}),
                "content_hash": digest,
                "excerpts": excerpts,
            }

    def clear(self) -> None:
        with self._files.locked_io():
            self._prepared.clear()

    def _read(self, path: str) -> tuple[str, str, str]:
        normalized = self._files.normalize_path(path)
        if not normalized.startswith("data/") or normalized != path:
            raise FilesystemError("invalid_path", "Use a canonical relative data/... file path.")
        source = self._files.read_text(path)
        raw = source.encode("utf-8")
        if len(raw) > 20480:
            raise FilesystemError("file_too_large", "Source exceeds 20 KiB.")
        if not source:
            raise FilesystemError("empty_document", "Empty files cannot be indexed.")
        return path, source, hashlib.sha256(raw).hexdigest()

    def _cut(self, source: str, start: int, end: int) -> dict[str, Any]:
        lines = source.splitlines(keepends=True)
        if not 1 <= start <= end <= len(lines):
            raise FilesystemError(
                "invalid_excerpts", f"Expected 1 <= start_line <= end_line <= {len(lines)}."
            )
        text = "".join(lines[start - 1 : end])
        if len(text) > MAX_EXCERPT_CHARS:
            size, suggested_end = 0, None
            for number in range(start, end + 1):
                size += len(lines[number - 1])
                if size > MAX_EXCERPT_CHARS:
                    break
                suggested_end = number
            raise FilesystemError(
                "excerpt_too_large",
                f"Range {start}..{end} has {len(text)} characters; maximum {MAX_EXCERPT_CHARS}. "
                f"suggested_end_line={suggested_end}. "
                "This is only a technical size ceiling, not a recommended semantic boundary. "
                "Choose useful self-contained sections within the limit and prepare them. "
                "If suggested_end_line=None, the first line alone exceeds the limit.",
            )
        return {"start_line": start, "end_line": end, "text": text}

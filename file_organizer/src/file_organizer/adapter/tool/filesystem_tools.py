"""Instance methods registered as LangChain tools without runtime injection."""

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from langchain.tools import tool
from langchain_core.tools import BaseTool
from pydantic import Field, TypeAdapter, ValidationError
from pydantic.v1 import ValidationError as ValidationErrorV1

from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_backend.json_catalog_backend import JsonCatalogBackend
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.document import Document
from file_organizer.core.filesystem_error import FilesystemError
from file_organizer.core.tool_result import ToolResult


class FilesystemTools:
    """Own instance-bound tools using one backend and docstring-derived schemas."""

    type _Path = Annotated[str, Field(strict=True, min_length=1, max_length=4096)]
    type _Lines = Annotated[int, Field(strict=True, gt=0)]
    type _Pattern = Annotated[str, Field(strict=True, min_length=1)]
    type _Matches = Annotated[int, Field(strict=True, gt=0, le=200)]
    type _Recursive = Annotated[bool, Field(strict=True)]
    type _Content = Annotated[str, Field(strict=True)]
    type _Url = Annotated[str, Field(strict=True, min_length=1, max_length=8192)]

    def __init__(
        self,
        backend: FilesystemBackend,
        web: WebFetcherTool,
        *,
        max_output_chars: int = 12_000,
        max_list_entries: int = 200,
        catalog_backend: JsonCatalogBackend | None = None,
    ) -> None:
        for value in (max_output_chars, max_list_entries):
            if type(value) is not int or value <= 0:
                raise ValueError("Tool output limits must be positive integers.")
        self._backend = backend
        self._web = web
        self._max_output_chars = max_output_chars
        self._max_list_entries = max_list_entries
        self._catalog = catalog_backend
        self.tools: list[BaseTool] = [
            tool(method, parse_docstring=True)
            for method in (
                self.cat,
                self.head,
                self.tail,
                self.grep,
                self.ls,
                self.write,
                self.move,
                self.web_fetch,
            )
        ]
        for registered_tool in self.tools:
            registered_tool.handle_validation_error = self._handle_validation_error

    def cat(self, path: _Path) -> dict[str, Any]:
        """Read UTF-8 text with its hash, total line_count and a truncation flag.

        line_count counts actual source lines, including blank lines, not visual wrapping.

        Args:
            path: File path relative to workspace.
        """

        def operation() -> ToolResult:
            text = self._backend.read_text(path)
            return self._text_result(
                path,
                text,
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                line_count=len(text.splitlines(keepends=True)),
            )

        return self._observe(operation)

    def head(self, path: _Path, n: _Lines) -> dict[str, Any]:
        """Return the first n lines of a workspace text file in original order.

        Args:
            path: File path relative to workspace.
            n: Positive integer number of lines; short files return all lines.
        """

        def operation() -> ToolResult:
            lines = self._backend.read_text(path).splitlines(keepends=True)
            selected = lines[:n]
            return self._text_result(path, "".join(selected), line_count=len(selected))

        return self._observe(operation)

    def tail(self, path: _Path, n: _Lines) -> dict[str, Any]:
        """Return the last n lines in original order; empty files return empty text.

        Args:
            path: File path relative to workspace.
            n: Positive integer number of lines to return.
        """

        def operation() -> ToolResult:
            lines = self._backend.read_text(path).splitlines(keepends=True)
            selected = lines[-n:]
            return self._text_result(path, "".join(selected), line_count=len(selected))

        return self._observe(operation)

    def grep(
        self,
        pattern: _Pattern,
        path: _Path,
        recursive: _Recursive = False,
        max_matches: _Matches = 100,
    ) -> dict[str, Any]:
        """Find a literal case-sensitive substring, returning paths and 1-based line numbers.

        Args:
            pattern: Literal substring, not a regular expression.
            path: Workspace-relative file or folder to search.
            recursive: Search nested folders when true; symlinks are skipped.
            max_matches: Maximum returned matches, from 1 to 200; has_more reports the rest.
        """

        def operation() -> ToolResult:
            normalized = self._backend.normalize_path(path)
            single_file = self._backend.is_file(normalized)
            files = [normalized] if single_file else self._iter_files(normalized, recursive)
            limit = min(max_matches, self._max_list_entries)
            matches: list[dict[str, Any]] = []
            skipped: list[dict[str, str]] = []
            skipped_count = 0
            used_chars = 0
            has_more = False
            text_truncated = False
            for file in files:
                try:
                    text = self._backend.read_text(file)
                except FilesystemError as exc:
                    if single_file or exc.code not in {"file_too_large", "invalid_utf8"}:
                        raise
                    skipped_count += 1
                    if len(skipped) < 10:
                        skipped.append({"path": file, "reason": exc.code})
                    continue
                for number, line in enumerate(text.splitlines(), start=1):
                    if pattern not in line:
                        continue
                    if len(matches) >= limit or used_chars >= self._max_output_chars:
                        has_more = True
                        break
                    available = self._max_output_chars - used_chars
                    shown = line[:available]
                    text_truncated = text_truncated or len(shown) < len(line)
                    matches.append({"path": file, "line_number": number, "text": shown})
                    used_chars += len(shown)
                if has_more:
                    break
            return ToolResult.success(
                path=normalized,
                matches=matches,
                has_more=has_more,
                truncated=has_more or text_truncated,
                skipped=skipped,
                skipped_count=skipped_count,
            )

        return self._observe(operation)

    def ls(self, path: _Path) -> dict[str, Any]:
        """List the CURRENT single folder level with names, types and sizes in stable order.

        Args:
            path: Folder path relative to workspace; call again to see newly added files.
        """

        def operation() -> ToolResult:
            entries = sorted(
                self._backend.list_entries(path),
                key=lambda item: (item["name"].casefold(), item["name"]),
            )
            return ToolResult.success(
                path=self._backend.normalize_path(path),
                entries=entries[: self._max_list_entries],
                truncated=len(entries) > self._max_list_entries,
            )

        return self._observe(operation)

    def write(
        self, path: _Path, content: _Content, mode: Literal["overwrite", "append"]
    ) -> dict[str, Any]:
        """Write UTF-8 service artifacts, creating parents and preserving original documents.

        Args:
            path: Artifact path inside workspace, outside protected original documents.
            content: Text to write.
            mode: Replace artifact text with overwrite or add text with append.
        """

        def operation() -> ToolResult:
            if self._backend.normalize_path(path) == "catalog.json":
                try:
                    if mode != "overwrite":
                        raise ValueError("Catalog must be written as one complete JSON list")
                    documents = TypeAdapter(list[Document]).validate_python(json.loads(content))
                    by_id: dict[str, str] = {}
                    seen_paths: set[str] = set()
                    for doc in documents:
                        if doc.document_id in by_id:
                            raise ValueError(
                                f"Duplicate document_id {doc.document_id}: "
                                f"{by_id[doc.document_id]} and {doc.current_path}. "
                                "Different documents need distinct UUIDs; preserve IDs "
                                "already saved in the catalog."
                            )
                        if doc.current_path in seen_paths:
                            raise ValueError(f"Duplicate current_path: {doc.current_path}")
                        by_id[doc.document_id] = doc.current_path
                        seen_paths.add(doc.current_path)
                    try:
                        catalog_exists = self._backend.is_file("catalog.json")
                    except FilesystemError as exc:
                        if exc.code != "not_found":
                            raise
                        catalog_exists = False
                    if catalog_exists:
                        previous = TypeAdapter(list[Document]).validate_json(
                            self._backend.read_text("catalog.json")
                        )
                        missing = [
                            f"{item.document_id} ({item.current_path})"
                            for item in previous
                            if item.document_id not in by_id
                        ]
                        if missing:
                            raise ValueError(
                                "The replacement catalog omits existing documents: "
                                + "; ".join(missing)
                                + ". Read the current catalog.json and preserve all existing "
                                "entries when writing the complete updated list. "
                                "No catalog entries were changed."
                            )
                        previous_by_id = {item.document_id: item for item in previous}
                        for item in documents:
                            old = previous_by_id.get(item.document_id)
                            if (
                                old is not None
                                and old.indexing_status == "indexed"
                                and item.indexing_status == "not_indexed"
                                and old.current_path == item.current_path
                                and old.content_hash == item.content_hash
                            ):
                                raise ValueError(
                                    f"{item.document_id} is already indexed. Read the current "
                                    "catalog and preserve its status instead of overwriting "
                                    "it with a stale not_indexed value."
                                )
                except ValidationError as exc:
                    details = "; ".join(
                        f"{'.'.join(str(part) for part in item['loc']) or 'catalog'}: {item['msg']}"
                        for item in exc.errors(include_input=False, include_url=False)
                    )
                    raise FilesystemError(
                        "invalid_catalog", details[: self._max_output_chars]
                    ) from None
                except ValueError as exc:
                    raise FilesystemError(
                        "invalid_catalog", str(exc)[: self._max_output_chars]
                    ) from None
            written = self._backend.write_text(path, content, mode)
            return ToolResult.success(
                path=self._backend.normalize_path(path), mode=mode, bytes_written=written
            )

        return self._observe(operation)

    def move(self, source: _Path, destination: _Path) -> dict[str, Any]:
        """Actually move one document input to data or data to data without changing bytes.

        In the application agent, catalog.json is updated by Python immediately.
        New documents receive a UUID, hash, content-based title and destination category.
        Existing identities/metadata are preserved; indexed moves become pending_sync.
        Read the returned document metadata; do not generate another UUID or rewrite
        the catalog just to register this move. Synchronize indexed paths through MCP.

        Args:
            source: File path in input/ or data/.
            destination: Full file path in data/; existing destinations never get overwritten.
        """

        def operation() -> ToolResult:
            if self._catalog is not None:
                documents, document = self._catalog.plan_move(source, destination)
                origin, target = self._backend.move(source, destination)
                try:
                    self._catalog.commit_move(documents)
                except FilesystemError as exc:
                    failure = ToolResult.failure(
                        "catalog_update_failed", f"File moved, but its catalog update failed: {exc}"
                    )
                    return ToolResult(
                        ok=False,
                        data={
                            "moved": True,
                            "source": origin,
                            "destination": target,
                            "document_id": document.document_id,
                            "document": document.model_dump(),
                            "catalog_updated": False,
                        },
                        error=failure.error,
                    )
                return ToolResult.success(
                    source=origin,
                    destination=target,
                    catalog_updated=True,
                    document=document.model_dump(),
                )
            origin, target = self._backend.move(source, destination)
            return ToolResult.success(source=origin, destination=target)

        return self._observe(operation)

    def web_fetch(self, url: _Url) -> dict[str, Any]:
        """Fetch a known text/HTML URL with timeout and size limits; return URLs, status and text.

        Args:
            url: Absolute HTTP(S) page URL without embedded credentials.
        """
        observation = self._web.fetch(url).to_dict()
        data = observation["data"]
        if data is not None and isinstance(data.get("text"), str):
            text = data["text"]
            data["text"] = text[: self._max_output_chars]
            data["truncated"] = data.get("truncated", False) or len(text) > self._max_output_chars
        return observation

    def _observe(self, operation: Callable[[], ToolResult]) -> dict[str, Any]:
        try:
            with self._backend.locked_io():
                return operation().to_dict()
        except FilesystemError as exc:
            return ToolResult.failure(exc.code, str(exc)).to_dict()

    def _text_result(self, path: str, text: str, **extra: Any) -> ToolResult:
        return ToolResult.success(
            path=self._backend.normalize_path(path),
            text=text[: self._max_output_chars],
            truncated=len(text) > self._max_output_chars,
            **extra,
        )

    def _iter_files(self, path: str, recursive: bool) -> Iterator[str]:
        entries = sorted(
            self._backend.list_entries(path),
            key=lambda item: (item["name"].casefold(), item["name"]),
        )
        for entry in entries:
            child = str(PurePosixPath(path) / entry["name"])
            if entry["type"] == "file":
                yield child
            elif recursive and entry["type"] == "directory":
                yield from self._iter_files(child, recursive=True)

    def _handle_validation_error(self, error: ValidationError | ValidationErrorV1) -> str:
        errors = (
            error.errors(include_input=False, include_url=False)
            if isinstance(error, ValidationError)
            else error.errors()
        )
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in errors
        )
        return json.dumps(
            ToolResult.failure("invalid_arguments", details).to_dict(), ensure_ascii=False
        )

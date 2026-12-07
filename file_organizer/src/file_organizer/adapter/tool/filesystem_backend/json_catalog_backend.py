"""Update indexing state immediately, preserving other catalog records and metadata."""

import hashlib
import json
from pathlib import PurePosixPath
from typing import Any, Literal
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.core.document import Document
from file_organizer.core.filesystem_error import FilesystemError


class JsonCatalogBackend:
    def __init__(self, files: FilesystemBackend) -> None:
        self._files = files

    def verify(self, payload: dict[str, Any]) -> None:
        with self._files.locked_io():
            self._find(self._read(), payload)

    def plan_move(self, source: str, destination: str) -> tuple[list[Document], Document]:
        """Validate complete metadata before a move, without writing the catalog.

        FilesystemTools holds the shared filesystem lock through planning, the
        physical move and commit_move. An absent catalog starts an empty list.
        """
        with self._files.locked_io():
            source = self._files.normalize_path(source)
            destination = self._files.normalize_path(destination)
            if not source.startswith(("input/", "data/")) or not destination.startswith("data/"):
                raise FilesystemError(
                    "invalid_move",
                    "Cataloged moves require input/data source and data destination.",
                )
            text = self._files.read_text(source)
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            try:
                documents = self._read()
            except FilesystemError as exc:
                if exc.code != "not_found":
                    raise
                documents = []
            entry = next((item for item in documents if item.current_path == source), None)
            if any(item.current_path == destination for item in documents):
                raise FilesystemError(
                    "catalog_path_conflict",
                    "Another catalog document already uses the destination.",
                )
            try:
                if entry is None:
                    parts = PurePosixPath(destination).parts
                    title = next(
                        (
                            line.strip().lstrip("#").strip()
                            for line in text.splitlines()
                            if line.strip().lstrip("#").strip()
                        ),
                        PurePosixPath(source).name,
                    )[:500]
                    entry = Document(
                        document_id=str(uuid4()),
                        original_path=source,
                        current_path=destination,
                        title=title,
                        category=parts[1] if len(parts) > 2 else "uncategorized",
                        content_hash=content_hash,
                        indexing_status="not_indexed",
                        note="Пустой файл: непустых выдержек для индексации нет."
                        if not text.strip()
                        else "",
                    )
                    documents.append(entry)
                else:
                    if entry.content_hash != content_hash:
                        raise FilesystemError(
                            "catalog_hash_mismatch",
                            "Source file content differs from its catalog hash.",
                        )
                    metadata = entry.model_dump()
                    metadata["current_path"] = destination
                    if entry.indexing_status in {"indexed", "pending_sync"}:
                        metadata["indexing_status"] = "pending_sync"
                        metadata["note"] = "Path synchronization with Elasticsearch is pending."
                    updated = Document.model_validate(metadata)
                    documents = [
                        updated if item.document_id == entry.document_id else item
                        for item in documents
                    ]
                    entry = updated
            except ValidationError:
                raise FilesystemError(
                    "invalid_move", "Move metadata does not satisfy the document catalog contract."
                ) from None
            self._serialize(documents)  # Check uniqueness and size before changing the filesystem.
            return documents, entry

    def commit_move(self, documents: list[Document]) -> None:
        """Persist the complete validated plan immediately after the physical move."""
        with self._files.locked_io():
            self._save(documents)

    def mark(
        self,
        payload: dict[str, Any],
        status: Literal["indexed", "error", "pending_sync"],
        note: str = "",
    ) -> None:
        with self._files.locked_io():
            documents = self._read()
            entry = self._find(documents, payload)
            entry.indexing_status = status
            entry.note = note[:1000]
            self._save(documents)

    def begin_path_sync(self, document_id: str, current_path: str) -> dict[str, Any]:
        """Record a verified local move before trying the remote path update.

        The catalog may still contain the old path. Identity, original path,
        title, category and hash come from that record and are never regenerated.
        """
        with self._files.locked_io():
            documents = self._read()
            entry = next((item for item in documents if item.document_id == document_id), None)
            if entry is None:
                raise FilesystemError(
                    "catalog_entry_missing", "Save this document in catalog.json first."
                )
            if any(
                item.document_id != document_id and item.current_path == current_path
                for item in documents
            ):
                raise FilesystemError(
                    "catalog_path_conflict", "Another catalog document already uses the new path."
                )
            content_hash = hashlib.sha256(
                self._files.read_text(current_path).encode("utf-8")
            ).hexdigest()
            if entry.content_hash != content_hash:
                raise FilesystemError(
                    "catalog_hash_mismatch", "Moved file content differs from its catalog hash."
                )
            entry.current_path = current_path
            entry.indexing_status = "pending_sync"
            entry.note = "Path synchronization with Elasticsearch is pending."
            try:
                self._save(documents)
            except FilesystemError as exc:
                raise FilesystemError(
                    "catalog_update_failed", f"Catalog path could not be saved before MCP: {exc}"
                ) from None
            return entry.model_dump()

    def _save(self, documents: list[Document]) -> None:
        self._files.write_text("catalog.json", self._serialize(documents), "overwrite")

    def _serialize(self, documents: list[Document]) -> str:
        if len({item.document_id for item in documents}) != len(documents) or len(
            {item.current_path for item in documents}
        ) != len(documents):
            raise FilesystemError("invalid_catalog", "Duplicate document IDs or paths in catalog.")
        content = (
            json.dumps(
                [document.model_dump() for document in documents], ensure_ascii=False, indent=2
            )
            + "\n"
        )
        if len(content.encode("utf-8")) > self._files.max_file_bytes:
            raise FilesystemError(
                "catalog_too_large", "Updated catalog exceeds the file size limit."
            )
        return content

    def _read(self) -> list[Document]:
        try:
            documents = TypeAdapter(list[Document]).validate_json(
                self._files.read_text("catalog.json")
            )
        except ValidationError:
            raise FilesystemError(
                "invalid_catalog", "catalog.json must be a valid document list."
            ) from None
        if len({item.document_id for item in documents}) != len(documents) or len(
            {item.current_path for item in documents}
        ) != len(documents):
            raise FilesystemError("invalid_catalog", "Duplicate document IDs or paths in catalog.")
        return documents

    def _find(self, documents: list[Document], payload: dict[str, Any]) -> Document:
        entry = next(
            (item for item in documents if item.document_id == payload["document_id"]), None
        )
        if entry is None:
            raise FilesystemError(
                "catalog_entry_missing", "Save this document in catalog.json first."
            )
        if entry.current_path != payload["current_path"]:
            raise FilesystemError(
                "catalog_path_mismatch", "Catalog path differs from indexing path."
            )
        if entry.content_hash != payload["content_hash"]:
            raise FilesystemError(
                "catalog_hash_mismatch", "Catalog hash differs from the prepared file."
            )
        for field in ("title", "category"):
            expected = getattr(entry, field)
            actual = payload[field]
            if actual != expected:
                raise FilesystemError(
                    "catalog_metadata_mismatch",
                    f"Catalog {field} is {expected!r}; indexing metadata was {actual!r}. "
                    "Read the current catalog and use its title/category without changing them.",
                )
        return entry

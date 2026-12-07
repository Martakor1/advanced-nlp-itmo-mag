"""Explicit agent tools with local checks followed by known MCP operations."""

import json
from typing import Annotated, Any, Literal
from uuid import UUID

from langchain.tools import tool
from pydantic import Field, ValidationError
from pydantic.v1 import ValidationError as ValidationErrorV1

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import ElasticsearchMCPAdapter
from file_organizer.adapter.tool.elastic_backend.excerpt_backend import ExcerptBackend
from file_organizer.adapter.tool.elastic_backend.upsert_excerpts_document import (
    UpsertExcerptsDocument,
)
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_backend.json_catalog_backend import JsonCatalogBackend
from file_organizer.core.filesystem_error import FilesystemError
from file_organizer.core.tool_result import ToolResult


class ElasticTools:
    """Own the three fixed tools shown to the model, independently of discovery schemas."""

    @staticmethod
    def handle_tool_validation_error(error: ValidationError | ValidationErrorV1) -> str:
        errors = (
            error.errors(include_input=False, include_url=False)
            if isinstance(error, ValidationError)
            else error.errors()
        )
        details = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in errors)
        return json.dumps(
            ToolResult.failure("invalid_arguments", details).to_dict(), ensure_ascii=False
        )

    def __init__(
        self,
        client: ElasticsearchMCPAdapter,
        files: FilesystemBackend,
        excerpts: ExcerptBackend | None = None,
    ) -> None:
        self._client = client
        self._files = files
        self._catalog = JsonCatalogBackend(files)
        self._excerpts = excerpts if excerpts is not None else ExcerptBackend(files)
        self.tools = [
            tool(method, parse_docstring=True)
            for method in (
                self.elastic_upsert_excerpts,
                self.elastic_search_excerpts,
                self.elastic_sync_document_path,
            )
        ]
        for registered in self.tools:
            registered.handle_validation_error = ElasticTools.handle_tool_validation_error

    # TODO get  code of jsoncatalog  out of there
    async def elastic_upsert_excerpts(self, document: UpsertExcerptsDocument) -> dict[str, Any]:
        """Verify a real data/ file and store its exact excerpts through Elasticsearch MCP.

        Keep the catalog UUID. Call make_excerpt for every selected range first.
        Pass metadata and those ranges; Python supplies exact text and content_hash.
        Put all prepared ranges in one request, as each upsert replaces the excerpt set.
        No model-generated text or hashes are accepted.
        Successful MCP acknowledgement updates catalog.json to indexed before returning.
        Never defer catalog updates to the end of a collection run.

        Args:
            document: Document metadata and prepared ranges with optional summaries.
        """
        try:
            payload = self._excerpts.prepare(document)
            self._catalog.verify(payload)
        except FilesystemError as exc:
            return ToolResult.failure(exc.code, str(exc)).to_dict()
        result = await self._client.call("upsert_excerpts", {"document": payload})
        confirmed = result.get("ok") is True and self._confirmed_upsert(result, payload)
        status: Literal["indexed", "error"] = "indexed" if confirmed else "error"
        note = (
            ""
            if confirmed
            else str(result.get("error") or "MCP did not confirm the expected write.")
        )
        try:
            self._catalog.mark(payload, status, note)
        except FilesystemError as exc:
            failure = ToolResult.failure(
                "catalog_update_failed", f"Catalog update failed: {exc}"
            ).to_dict()
            failure["data"] = {
                "index_written": confirmed,
                "catalog_updated": False,
                "mcp_result": result,
            }
            return failure
        if result.get("ok") and not confirmed:
            failure = ToolResult.failure(
                "indexing_unconfirmed",
                "MCP did not acknowledge the expected document and excerpt count.",
            ).to_dict()
            failure["data"] = {
                "catalog_updated": True,
                "catalog_status": "error",
                "mcp_result": result,
            }
            return failure
        result.setdefault("data", {})
        if result["data"] is None:
            result["data"] = {}
        result["data"].update(catalog_updated=True, catalog_status=status)
        return result

    def _confirmed_upsert(self, result: dict[str, Any], payload: dict[str, Any]) -> bool:
        response = self._response_body(result)
        return (
            isinstance(response, dict)
            and response.get("document_id") == payload["document_id"]
            and type(response.get("count")) is int
            and response["count"] == len(payload["excerpts"])
            and response.get("current_path", payload["current_path"]) == payload["current_path"]
        )

    @staticmethod
    def _response_body(result: dict[str, Any]) -> dict[str, Any] | None:
        data = result.get("data") or {}
        if result.get("ok") is not True or data.get("truncated"):
            return None
        response = data.get("result")
        if isinstance(response, list):
            texts = [item.get("text", "") for item in response if isinstance(item, dict)]
            response = "\n".join(texts)
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except ValueError:
                return None
        return response if isinstance(response, dict) else None

    async def elastic_search_excerpts(
        self,
        query: Annotated[str, Field(strict=True, min_length=1, max_length=1000)],
        limit: Annotated[int, Field(strict=True, ge=1, le=10)] = 3,
    ) -> dict[str, Any]:
        """Search indexed excerpts via MCP; return text and source path/line/UUID metadata.

        Args:
            query: Nonempty lexical query, up to 1000 characters.
            limit: Maximum number of hits, from 1 to 10.
        """
        if not query.strip():
            return ToolResult.failure("invalid_arguments", "Query cannot be blank.").to_dict()
        return await self._client.call("search_excerpts", {"query": query, "limit": limit})

    async def elastic_sync_document_path(
        self,
        document_id: Annotated[str, Field(strict=True, min_length=1, max_length=36)],
        current_path: Annotated[str, Field(strict=True, min_length=1, max_length=1024)],
    ) -> dict[str, Any]:
        """Update excerpt paths via MCP after moving the original file within data/.

        Preserve document_id; this operation does not move or rewrite local files.
        Verify the moved file hash against catalog.json, save its new path and
        pending_sync before MCP, then mark indexed immediately after confirmation.
        On failure or matched=0 retain pending_sync with the error reason.
        No manual catalog write is needed after this tool returns success.

        Args:
            document_id: Stable UUID from the catalog.
            current_path: New existing file path relative to workspace, inside data/.
        """
        try:
            if str(UUID(document_id)) != document_id:
                raise ValueError("Noncanonical UUID")
            with self._files.locked_io():
                normalized = self._verify_upserted_data_path(current_path)
                if not self._files.is_file(normalized):
                    raise FilesystemError("not_file", "Expected an existing data/ file.")
                payload = self._catalog.begin_path_sync(document_id, normalized)
        except FilesystemError as exc:
            failure = ToolResult.failure(exc.code, str(exc)).to_dict()
            if exc.code == "catalog_update_failed":
                failure["data"] = {"index_updated": False, "catalog_updated": False}
            return failure
        except ValueError:
            return ToolResult.failure("invalid_arguments", "Expected a canonical UUID.").to_dict()
        result = await self._client.call(
            "sync_document_path",
            {
                "document_id": document_id,
                "current_path": normalized,
            },
        )
        response = self._response_body(result)
        confirmed = (
            response is not None
            and response.get("document_id") == document_id
            and response.get("current_path") == normalized
            and type(response.get("matched")) is int
            and response["matched"] > 0
        )
        status: Literal["indexed", "pending_sync"] = "indexed" if confirmed else "pending_sync"
        note = (
            ""
            if confirmed
            else str(
                result.get("error")
                or "MCP did not confirm matching excerpts at the requested document path."
            )
        )
        try:
            self._catalog.mark(payload, status, note)
        except FilesystemError as exc:
            failure = ToolResult.failure(
                "catalog_update_failed", f"Catalog state could not be saved after MCP: {exc}"
            ).to_dict()
            failure["data"] = {
                "index_updated": confirmed,
                "catalog_updated": False,
                "catalog_status": "pending_sync",
                "mcp_result": result,
            }
            return failure
        if result.get("ok") and not confirmed:
            failure = ToolResult.failure("sync_unconfirmed", note).to_dict()
            failure["data"] = {
                "index_updated": False,
                "catalog_updated": True,
                "catalog_status": "pending_sync",
                "mcp_result": result,
            }
            return failure
        result.setdefault("data", {})
        if result["data"] is None:
            result["data"] = {}
        result["data"].update(index_updated=confirmed, catalog_updated=True, catalog_status=status)
        return result

    def _verify_upserted_data_path(self, path: str) -> str:
        normalized = self._files.normalize_path(path)
        if not normalized.startswith("data/"):
            raise FilesystemError(
                "outside_data", "Only organized documents in data/ are supported."
            )
        if path != normalized:
            raise FilesystemError("invalid_path", "Use a canonical relative data/... file path.")
        return normalized

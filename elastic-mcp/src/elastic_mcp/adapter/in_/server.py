"""Composition root and typed MCP tools; stdout is reserved for stdio protocol."""

import asyncio

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from elastic_mcp.adapter.out.config import Settings
from elastic_mcp.adapter.out.elastic_repository import ElasticRepository
from elastic_mcp.core.storage_error import StorageError
from elastic_mcp.core.upsert_excerpts_request import UpsertExcerptsRequest
from elastic_mcp.usecase.exerpts_usecase import ExcerptsUseCase


def create_server(service: ExcerptsUseCase, host: str = "127.0.0.1", port: int = 8000) -> FastMCP:
    server = FastMCP(
        "excerpt-elasticsearch", host=host, port=port, stateless_http=True, json_response=True
    )

    @server.tool()
    async def upsert_excerpts(document: UpsertExcerptsRequest) -> dict:
        """Store exact full-line excerpts, replacing this document's previous excerpt set.

        UUID must come from the persistent local catalog, not the current path.
        Include the source file's SHA-256 as content_hash and selected excerpts.
        Lines are 1-based inclusive, text must retain original newline characters.
        The client must verify the hash, line bounds and exact text against the file.
        This server validates metadata and range structure without reading the source.
        Retry the SAME payload after failure; stable excerpt IDs prevent duplicates.
        Only nonempty excerpt sets can be indexed. No filesystem reads occur here.
        """
        try:
            return await service.upsert(document.to_model())
        except StorageError as exc:
            raise ValueError(str(exc)) from None

    @server.tool()
    async def search_excerpts(query: str, limit: int = 3) -> dict:
        """Lexically search excerpts; return original text, path, inclusive lines and UUID.

        Query must be nonempty and <=1000 characters; limit is 1..10.
        Results may be bounded with truncated=true. Open current_path with local cat.
        """
        try:
            return await service.search(query, limit)
        except StorageError as exc:
            raise ValueError(str(exc)) from None

    @server.tool()
    async def sync_document_path(document_id: str, current_path: str) -> dict:
        """Update ALL excerpts after a local move without changing UUID, text or IDs.

        Retry after partial failure. matched=0 means no indexed excerpts were found,
        not that an expected indexed document was successfully synchronized.
        """
        try:
            return await service.sync_path(document_id, current_path)
        except StorageError as exc:
            raise ValueError(str(exc)) from None

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        # Process liveness only; tool calls separately report ES availability.
        return JSONResponse({"status": "ok"})

    return server


async def _run(settings: Settings) -> None:
    repository = ElasticRepository(
        settings.url, settings.index, authorization=settings.authorization, timeout=settings.timeout
    )
    try:
        server = create_server(ExcerptsUseCase(repository), settings.host, settings.port)
        if settings.transport == "stdio":
            await server.run_stdio_async()
        else:
            app = server.streamable_http_app()
            await uvicorn.Server(
                uvicorn.Config(
                    app,
                    host=settings.host,
                    port=settings.port,
                )
            ).serve()
    finally:
        await repository.close()


def main() -> None:
    asyncio.run(_run(Settings.from_env()))


if __name__ == "__main__":
    main()

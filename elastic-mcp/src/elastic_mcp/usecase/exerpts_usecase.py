import asyncio

from elastic_mcp.adapter.out.elastic_repository import ElasticRepository
from elastic_mcp.core.excerpt import Excerpt


class ExcerptsUseCase:
    """Serialize mutations in this single-process service to avoid interleaved snapshots."""

    def __init__(self, repository: ElasticRepository) -> None:
        self._repository = repository
        self._lock = asyncio.Lock()

    async def upsert(self, excerpts: list[Excerpt]) -> dict:
        async with self._lock:
            return await self._repository.upsert(excerpts)

    async def sync_path(self, document_id: str, current_path: str) -> dict:
        Excerpt.valid_id(document_id)
        Excerpt.valid_path(current_path)
        async with self._lock:
            return await self._repository.sync_path(document_id, current_path)

    async def search(self, query: str, limit: int) -> dict:
        if not query.strip() or len(query) > 1000 or not 1 <= limit <= 10:
            raise ValueError("Expected a nonempty query <=1000 characters and limit 1..10")
        return await self._repository.search(query, limit)

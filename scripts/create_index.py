"""Explicit operator command: create the teaching index with its packaged mapping."""

import argparse
import asyncio
import json
from importlib.resources import files

from elastic_mcp.adapter.out.config import Settings
from elasticsearch import AsyncElasticsearch


async def run(index: str | None) -> None:
    settings = Settings.from_env()
    name = index or settings.index
    # Reuse the server's validation; no wildcard or destructive reset operation.
    if not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in name):
        raise ValueError("Expected one explicit lowercase index name")
    schema = json.loads(
        files("elastic_mcp.adapter.out.index_schema").joinpath("v1.json").read_text()
    )
    async with AsyncElasticsearch(
        settings.url,
        headers={"Authorization": settings.authorization} if settings.authorization else {},
        request_timeout=settings.timeout,
        max_retries=0,
    ) as client:
        if await client.indices.exists(index=name):
            print(f"Index already exists: {name}; nothing changed.")
            return
        await client.indices.create(index=name, **schema)
        print(f"Created index: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", help="Default: ES_INDEX from elastic-mcp/.env")
    asyncio.run(run(parser.parse_args().index))

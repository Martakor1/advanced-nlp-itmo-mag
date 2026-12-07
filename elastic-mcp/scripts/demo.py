"""Real MCP + ES smoke test with three synthetic, repeatable document versions."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def run() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    async with streamablehttp_client(os.getenv("MCP_URL", "http://127.0.0.1:8000/mcp")) as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert names == {"upsert_excerpts", "search_excerpts", "sync_document_path"}

            async def call(name: str, arguments: dict) -> dict:
                result = await session.call_tool(name, arguments)
                if result.isError:
                    raise RuntimeError(f"MCP {name} failed: {result.content}")
                return result.structuredContent or json.loads(result.content[0].text)

            payloads = []
            for name, text in {
                "course": "Инвертированный индекс хранит термы.\nBM25 ранжирует документы.\n",
                "project": "Проект поиска: индекс Elasticsearch.\nПланируем релиз индексатора.\n",
                "meeting": "Встреча команды поиска.\nОбсудили индекс и качество BM25.\n",
            }.items():
                payload = {
                    "document_id": str(uuid5(NAMESPACE_URL, "elastic-mcp-demo/" + name)),
                    "current_path": f"data/demo/{name}.md",
                    "title": name,
                    "category": "demo",
                    "content_hash": hashlib.sha256(text.encode()).hexdigest(),
                    "excerpts": [{"start_line": 1, "end_line": 2, "text": text}],
                }
                payloads.append(payload)
                first = await call("upsert_excerpts", {"document": payload})
                repeat = await call("upsert_excerpts", {"document": payload})
                assert first["excerpt_ids"] == repeat["excerpt_ids"]
                assert repeat["count"] == 1
            search = await call("search_excerpts", {"query": "индекс BM25", "limit": 10})
            ids = {p["document_id"] for p in payloads}
            hits = [h for h in search["hits"] if h["document_id"] in ids]
            assert len(hits) == 3 and {h["document_id"] for h in hits} == ids
            moved = await call(
                "sync_document_path",
                {
                    "document_id": payloads[0]["document_id"],
                    "current_path": "data/demo/moved/course.md",
                },
            )
            assert moved["matched"] == 1
            result = await call("search_excerpts", {"query": "BM25", "limit": 10})
            found = next(
                h for h in result["hits"] if h["document_id"] == payloads[0]["document_id"]
            )
            assert found["current_path"] == "data/demo/moved/course.md"
            assert found["text"] == payloads[0]["excerpts"][0]["text"]
            assert (
                found["excerpt_id"]
                == hits[
                    next(i for i, h in enumerate(hits) if h["document_id"] == found["document_id"])
                ]["excerpt_id"]
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("PASS: three documents, idempotent writes, lexical search, path synchronization")


if __name__ == "__main__":
    asyncio.run(run())

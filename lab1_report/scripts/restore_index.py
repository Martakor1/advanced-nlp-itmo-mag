"""Restore a saved excerpt export into a fresh teaching index through real MCP.

Run the report_fixture.py source/hash verification first. This script validates
the exported records and stable IDs, but does not read their original files.
It never deletes or overwrites an existing destination index and makes no LLM calls.
"""

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from elastic_mcp.adapter.out.config import Settings as ElasticSettings
from elastic_mcp.core.excerpt import Excerpt
from elastic_mcp.core.upsert_excerpts_request import UpsertExcerptsRequest
from elasticsearch import AsyncElasticsearch

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import ElasticsearchMCPAdapter

LAB = Path(__file__).resolve().parents[2]


def load_requests(path: Path) -> tuple[list[UpsertExcerptsRequest], dict[str, Excerpt]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw or len(raw) > 10_000:
        raise ValueError("Expected a nonempty array of at most 10000 exported _source records")
    records = [Excerpt.model_validate_json(json.dumps(item)) for item in raw]
    identifiers = {item.excerpt_id for item in records}
    if len(identifiers) != len(records):
        raise ValueError("Duplicate excerpt_id in the export")
    grouped = defaultdict(list)
    for item in records:
        grouped[item.document_id, item.content_hash].append(item)
    if len({key[0] for key in grouped}) != len(grouped):
        raise ValueError("Expected one content_hash version per document in the export")
    requests = []
    for (document_id, content_hash), selected in sorted(grouped.items()):
        first = selected[0]
        if any(
            (item.current_path, item.title, item.category)
            != (first.current_path, first.title, first.category)
            for item in selected
        ):
            raise ValueError("Excerpts of a document must share path, title and category")
        request = UpsertExcerptsRequest.model_validate(
            {
                "document_id": document_id,
                "content_hash": content_hash,
                "current_path": first.current_path,
                "title": first.title,
                "category": first.category,
                "excerpts": [
                    {
                        "start_line": item.start_line,
                        "end_line": item.end_line,
                        "text": item.text,
                        "summary": item.summary,
                    }
                    for item in sorted(selected, key=lambda item: (item.start_line, item.end_line))
                ],
            }
        )
        calculated = {item.excerpt_id for item in request.to_model()}
        if calculated != {item.excerpt_id for item in selected}:
            raise ValueError("Exported excerpt_id does not match document/hash/range stable key")
        requests.append(request)
    return requests, {item.excerpt_id: item for item in records}


def body(result):
    if result.get("ok") is not True or (result.get("data") or {}).get("truncated"):
        raise RuntimeError(f"MCP write failed or was truncated: {result.get('error')}")
    value = result["data"]["result"]
    if isinstance(value, list):
        value = "\n".join(block.get("text", "") for block in value)
    value = json.loads(value) if isinstance(value, str) else value
    if not isinstance(value, dict):
        raise RuntimeError("MCP did not return a structured write confirmation")
    return value


async def restore(args):
    requests, expected = load_requests(args.excerpts)
    index = args.index or f"lab1-report-restore-{uuid4().hex}"
    # No Agent.Settings.from_env here. The MCP and agent use different transport
    # spellings; isolate the server's environment while reading its own settings.
    with patch.dict(os.environ, {"ES_INDEX": index, "MCP_TRANSPORT": "stdio"}):
        settings = ElasticSettings.from_env()
    connection = {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "elastic_mcp.adapter.in_.server"],
        "env": {
            "ES_URL": settings.url,
            "ES_INDEX": index,
            "ES_AUTHORIZATION": settings.authorization,
            "ES_TIMEOUT_SECONDS": str(settings.timeout),
            "MCP_TRANSPORT": "stdio",
            "NO_PROXY": "localhost,127.0.0.1",
        },
    }
    mcp = ElasticsearchMCPAdapter(connection, discovery_timeout_seconds=30, tool_timeout_seconds=30)
    schema = json.loads(
        files("elastic_mcp").joinpath("adapter/out/index_schema/v1.json").read_text()
    )
    async with AsyncElasticsearch(
        settings.url,
        headers={"Authorization": settings.authorization} if settings.authorization else {},
        request_timeout=settings.timeout,
        max_retries=0,
    ) as es:
        if await es.indices.exists(index=index):
            raise ValueError("Destination index already exists; choose a fresh --index")
        await es.indices.create(index=index, **schema)
        await mcp.discover_tools()
        for request in requests:
            response = body(
                await mcp.call("upsert_excerpts", {"document": request.model_dump(mode="json")})
            )
            identifiers = {item.excerpt_id for item in request.to_model()}
            if (
                response.get("document_id") != request.document_id
                or response.get("current_path") != request.current_path
                or response.get("count") != len(identifiers)
                or set(response.get("excerpt_ids", [])) != identifiers
            ):
                raise RuntimeError(
                    "MCP did not confirm the expected document, path and excerpt IDs"
                )
        count = (await es.count(index=index))["count"]
        restored = (await es.search(index=index, size=len(expected), query={"match_all": {}}))[
            "hits"
        ]["hits"]
        if count != len(expected) or {item["_id"] for item in restored} != set(expected):
            raise RuntimeError("Restored index count or stable IDs differ from the export")
        for hit in restored:
            actual = hit["_source"]
            original = expected[hit["_id"]].model_dump(mode="json")
            # indexed_at is assigned again by the real MCP server during restore.
            if any(
                actual.get(key) != value for key, value in original.items() if key != "indexed_at"
            ):
                raise RuntimeError("Restored excerpt differs from the exported source fields")
    result = {
        "kind": "Real MCP restore of a validated excerpt export; no LLM calls",
        "restored_at": datetime.now(UTC).isoformat(),
        "destination_index": index,
        "source_file": args.excerpts.name,
        "documents": len(requests),
        "excerpts": len(expected),
        "stable_ids_verified": True,
        "source_fields_verified": True,
        "indexed_at_reassigned_by_server": True,
        "passed": True,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--excerpts", type=Path, default=LAB / "lab1_report/demo-final/excerpts.json"
    )
    parser.add_argument(
        "--index", help="Fresh destination index; a UUID name is generated by default"
    )
    parser.add_argument(
        "--output", type=Path, default=LAB / "lab1_report/checks/index-restore.json"
    )
    asyncio.run(restore(parser.parse_args()))

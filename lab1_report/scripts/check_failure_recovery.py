"""Exercise path-sync failure and retry against real MCP subprocesses and Elasticsearch.

This is a deterministic integration check of production tools, not an LLM trace.
It uses a fresh index and a fresh ignored workspace; user data is never touched.
Run from lab1 while the Compose Elasticsearch service is available.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values
from elasticsearch import AsyncElasticsearch

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import (
    ElasticsearchMCPAdapter,
)
from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.core.config import Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent

LAB = Path(__file__).resolve().parents[2]


def mcp_client(index: str, url: str, authorization: str, timeout: str):
    # Explicit child environment prevents an agent MCP_TRANSPORT or .env from
    # selecting HTTP here. Credentials are only passed to the child, never logged.
    connection = {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "elastic_mcp.adapter.in_.server"],
        "env": {
            "ES_URL": url,
            "ES_INDEX": index,
            "ES_AUTHORIZATION": authorization,
            "ES_TIMEOUT_SECONDS": timeout,
            "MCP_TRANSPORT": "stdio",
            "NO_PROXY": "localhost,127.0.0.1",
        },
    }
    return ElasticsearchMCPAdapter(
        connection, discovery_timeout_seconds=20, tool_timeout_seconds=20
    )


def result_body(result: dict) -> dict:
    value = result["data"]["result"]
    if isinstance(value, list):
        value = "\n".join(block.get("text", "") for block in value)
    return json.loads(value) if isinstance(value, str) else value


async def run(output: Path) -> None:
    run_id = uuid4().hex
    workspace = LAB / ".tmp-report-failure" / run_id
    index = f"lab1-report-recovery-{run_id}"
    es_values = dotenv_values(LAB / "elastic-mcp/.env", interpolate=False)
    es_url = os.getenv("ES_URL") or es_values.get("ES_URL") or "http://127.0.0.1:9200"
    authorization = os.getenv("ES_AUTHORIZATION") or es_values.get("ES_AUTHORIZATION") or ""
    source = b"Recovery exercise: inverted index and retry.\nStable IDs survive a move.\n"
    original_path = "input/recovery.md"
    old_path = "data/courses/recovery.md"
    new_path = "data/courses/archive/recovery.md"
    workspace.joinpath("input").mkdir(parents=True)
    workspace.joinpath(original_path).write_bytes(source)
    observations = []

    async def invoke(toolkit, name, arguments):
        registered = next(tool for tool in toolkit if tool.name == name)
        result = await registered.ainvoke(arguments)
        observations.append(
            {
                "sequence": len(observations) + 1,
                "at": datetime.now(UTC).isoformat(),
                "tool": name,
                "arguments": arguments,
                "result": result,
            }
        )
        return result

    def require_success(result):
        if result.get("ok") is not True:
            raise AssertionError(f"Expected success: {result.get('error')}")
        return result

    agent = FileOrganizerAgent(Settings(workspace_root=workspace, elasticsearch_enabled=False))
    await agent.initialize(with_conversation=False)
    good = mcp_client(index, es_url, authorization, "10")
    unavailable = mcp_client(index, "http://127.0.0.1:9", "", "0.5")
    async with AsyncElasticsearch(
        es_url,
        headers={"Authorization": authorization} if authorization else {},
        request_timeout=15,
        max_retries=0,
    ) as es:
        schema = json.loads(
            files("elastic_mcp").joinpath("adapter/out/index_schema/v1.json").read_text()
        )
        await es.indices.create(index=index, **schema)
        await good.discover_tools()
        await unavailable.discover_tools()  # MCP is alive; its ES backend is unavailable.
        elastic = ElasticTools(good, agent.file_system_backend, agent.excerpt_backend)
        broken_elastic = ElasticTools(unavailable, agent.file_system_backend, agent.excerpt_backend)
        moved = require_success(
            await invoke(
                agent.local_tools, "move", {"source": original_path, "destination": old_path}
            )
        )
        document = moved["data"]["document"]
        identifier = document["document_id"]
        require_success(
            await invoke(
                agent.local_tools,
                "make_excerpt",
                {"path": old_path, "start_line": 1, "end_line": 2},
            )
        )
        require_success(
            await invoke(
                elastic.tools,
                "elastic_upsert_excerpts",
                {
                    "document": {
                        key: document[key]
                        for key in ("document_id", "current_path", "title", "category")
                    }
                    | {"excerpts": [{"start_line": 1, "end_line": 2}]}
                },
            )
        )
        catalog = json.loads(workspace.joinpath("catalog.json").read_text(encoding="utf-8"))
        assert catalog[0]["indexing_status"] == "indexed"
        before = (await es.search(index=index, size=10, query={"match_all": {}}))["hits"]["hits"]
        assert len(before) == 1
        before_record = before[0]["_source"]

        require_success(
            await invoke(agent.local_tools, "move", {"source": old_path, "destination": new_path})
        )
        assert not workspace.joinpath(old_path).exists()
        assert workspace.joinpath(new_path).read_bytes() == source
        catalog_after_move = json.loads(
            workspace.joinpath("catalog.json").read_text(encoding="utf-8")
        )
        assert catalog_after_move[0]["current_path"] == new_path
        assert catalog_after_move[0]["indexing_status"] == "pending_sync"
        failed = await invoke(
            broken_elastic.tools,
            "elastic_sync_document_path",
            {"document_id": identifier, "current_path": new_path},
        )
        assert failed["ok"] is False
        after_failure_catalog = json.loads(
            workspace.joinpath("catalog.json").read_text(encoding="utf-8")
        )
        assert after_failure_catalog[0]["indexing_status"] == "pending_sync"
        assert after_failure_catalog[0]["current_path"] == new_path
        assert after_failure_catalog[0]["note"]
        after_failure = (await es.search(index=index, query={"match_all": {}}))["hits"]["hits"]
        assert after_failure[0]["_source"]["current_path"] == old_path
        require_success(
            await invoke(
                agent.local_tools,
                "write",
                {
                    "path": "recovery-note.md",
                    "content": "Local work continues.\n",
                    "mode": "overwrite",
                },
            )
        )
        require_success(await invoke(agent.local_tools, "ls", {"path": "data/courses/archive"}))

        retried = require_success(
            await invoke(
                elastic.tools,
                "elastic_sync_document_path",
                {"document_id": identifier, "current_path": new_path},
            )
        )
        assert result_body(retried)["matched"] == 1
        final_catalog = json.loads(workspace.joinpath("catalog.json").read_text(encoding="utf-8"))
        assert final_catalog[0]["indexing_status"] == "indexed"
        assert final_catalog[0]["current_path"] == new_path
        search = require_success(
            await invoke(elastic.tools, "elastic_search_excerpts", {"query": "inverted index"})
        )
        assert result_body(search)["hits"][0]["current_path"] == new_path
        after = (await es.search(index=index, query={"match_all": {}}))["hits"]["hits"]
        after_record = after[0]["_source"]
        assert len(after) == len(before)
        assert after[0]["_id"] == before[0]["_id"]
        for field in (
            "excerpt_id",
            "document_id",
            "text",
            "content_hash",
            "start_line",
            "end_line",
        ):
            assert before_record[field] == after_record[field]
        assert workspace.joinpath(new_path).read_bytes() == source
        payload = {
            "kind": "Deterministic production-tool integration check; no LLM calls",
            "run_id": run_id,
            "checked_at": datetime.now(UTC).isoformat(),
            "index": index,
            "workspace": workspace.relative_to(LAB).as_posix(),
            "passed": True,
            "checks": {
                "move_auto_registers_native_uuid_without_catalog_write": True,
                "indexed_move_auto_saves_path_and_pending_before_sync": True,
                "initial_upsert_auto_marks_indexed": True,
                "move_removes_old_path_preserves_bytes_and_document_id": True,
                "unavailable_elasticsearch_returns_error_observation": True,
                "sync_auto_saves_new_path_and_pending_before_failed_mcp": True,
                "old_index_path_remains_until_success": True,
                "local_file_tools_work_after_backend_failure": True,
                "retry_confirms_matched_and_auto_marks_catalog_indexed": True,
                "retry_preserves_excerpt_ids_text_ranges_and_hash": True,
                "search_returns_new_path": True,
            },
            "before_excerpt": before_record,
            "after_excerpt": after_record,
            "catalog_after_move": catalog_after_move,
            "catalog_after_failure": after_failure_catalog,
            "final_catalog": final_catalog,
            "observations": observations,
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    await agent.close()
    print(json.dumps({"passed": True, "output": str(output), "observations": len(observations)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=LAB / "lab1_report/checks/failure_recovery.json"
    )
    asyncio.run(run(parser.parse_args().output))

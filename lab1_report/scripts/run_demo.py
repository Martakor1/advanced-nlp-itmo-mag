"""Run the real interactive CLI, model, tools and stdio MCP on isolated fixtures.

Console input is scripted; no model answers or tool responses are substituted.
Uses the configured paid LLM. Creates a fresh workspace and a NEW teaching index.
"""

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from threading import Lock
from unittest.mock import patch
from uuid import uuid4

from elastic_mcp.adapter.out.config import Settings as ElasticSettings
from elasticsearch import AsyncElasticsearch
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    messages_to_dict,
)

from file_organizer.adapter.cli import main as cli
from file_organizer.core.config import Settings
from file_organizer.core.conversation_error import ConversationError
from file_organizer.core.file_organizer_agent import FileOrganizerAgent

REPORT = Path(__file__).resolve().parents[1]


def save(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )


class Events(BaseCallbackHandler):
    """Record public execution IDs and graph transitions without provider headers."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = Lock()

    def emit(self, event: str, run_id, parent_run_id=None, **data) -> None:
        row = dict(
            time=datetime.now(UTC).isoformat(),
            event=event,
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            **data,
        )
        with self.lock, self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
        meta = kwargs.get("metadata", {})
        self.emit(
            "chain_start",
            run_id,
            parent_run_id,
            name=kwargs.get("name"),
            node=meta.get("langgraph_node"),
            step=meta.get("langgraph_step"),
        )

    def on_chain_end(self, outputs, *, run_id, parent_run_id=None, **kwargs):
        self.emit("chain_end", run_id, parent_run_id)

    def on_chain_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        self.emit("chain_error", run_id, parent_run_id, error_type=type(error).__name__)

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        self.emit("model_start", run_id, parent_run_id)

    def on_llm_end(self, response, *, run_id, parent_run_id=None, **kwargs):
        self.emit("model_end", run_id, parent_run_id)

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kwargs):
        self.emit("tool_start", run_id, parent_run_id, name=(serialized or {}).get("name"))

    def on_tool_end(self, output, *, run_id, parent_run_id=None, **kwargs):
        self.emit("tool_end", run_id, parent_run_id)

    def on_tool_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        self.emit("tool_error", run_id, parent_run_id, error_type=type(error).__name__)


async def run(output: Path) -> int:
    from report_fixture import arrive, prepare  # Adjacent stdlib fixture helper.

    if output.exists():
        raise ValueError("Output must be a new directory; previous evidence is never overwritten.")
    output.mkdir(parents=True)
    workspace = output / "workspace"
    prepare(workspace)
    # Each application has its own .env; their MCP_TRANSPORT values use distinct
    # spellings. Loading both into the same environment would cross-contaminate them.
    with patch.dict(os.environ, {}):
        elastic_settings = ElasticSettings.from_env()
    settings = Settings.from_env()
    settings.require_llm_key()
    index = "lab1-report-" + uuid4().hex[:12]
    async with AsyncElasticsearch(
        elastic_settings.url,
        headers={"Authorization": elastic_settings.authorization}
        if elastic_settings.authorization
        else {},
        request_timeout=20,
        max_retries=0,
    ) as es:
        schema = json.loads(
            files("elastic_mcp.adapter.out.index_schema").joinpath("v1.json").read_text()
        )
        await es.indices.create(index=index, **schema)
        # Stdio launches the independent real server; it uses the NEW report index.
        settings = settings.model_copy(
            update={
                "workspace_root": workspace.resolve(),
                "elasticsearch_enabled": True,
                "elasticsearch_index": index,
                "mcp_transport": "stdio",
                "mcp_server_command": sys.executable,
                "mcp_server_args": ["-m", "elastic_mcp.adapter.in_.server"],
                "mcp_server_env": {
                    "ES_URL": elastic_settings.url,
                    "ES_INDEX": index,
                    "ES_AUTHORIZATION": elastic_settings.authorization,
                    "MCP_TRANSPORT": "stdio",
                    "NO_PROXY": "localhost,127.0.0.1",
                },
                "llm_max_tokens": 8192,
                "llm_timeout_seconds": 180,
            }
        )
        turns, histories, sessions, exports = [], [], [], []
        recorder = Events(output / "events.jsonl")

        async def export_index(label: str) -> list[dict]:
            response = await es.search(
                index=index, size=1000, query={"match_all": {}}, sort=[{"excerpt_id": "asc"}]
            )
            records = [hit["_source"] for hit in response["hits"]["hits"]]
            save(output / f"index-{label}.json", records)
            return records

        class ObservedAgent(FileOrganizerAgent):
            async def initialize(self, **kwargs):
                await super().initialize(**kwargs)
                assert self.conversation is not None
                callbacks = [recorder]
                if self.tracing is not None and self.tracing.callback is not None:
                    callbacks.append(self.tracing.callback)
                self.conversation.graph = self.conversation.graph.with_config(
                    {"callbacks": callbacks}
                )

            async def ask(self, text: str) -> str:
                try:
                    answer = await super().ask(text)
                except ConversationError as exc:
                    save(
                        output / "failure.json",
                        {
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                            "completed_turns": len(turns),
                        },
                    )
                    # The normal CLI resets an interrupted thread. A scenario
                    # must not blindly send the next dependent request then.
                    raise RuntimeError(
                        "Demonstration turn interrupted; inspect failure.json"
                    ) from exc
                assert self.session is not None and self.conversation is not None
                state = await self.conversation.graph.aget_state(
                    {"configurable": {"thread_id": self.session.session_id}}
                )
                messages = state.values.get("messages", [])
                offset = len(histories[-1]) if histories else 0
                histories.append(list(messages))
                sessions.append(self.session.session_id)
                records = await export_index(f"turn-{len(turns) + 1:02}")
                exports.append(records)
                catalog_path = workspace / "catalog.json"
                catalog = (
                    json.loads(catalog_path.read_text(encoding="utf-8"))
                    if catalog_path.exists()
                    else []
                )
                turn = dict(
                    number=len(turns) + 1,
                    request=text,
                    answer=answer,
                    session_id=self.session.session_id,
                    messages=messages_to_dict(messages[offset:]),
                    catalog=catalog,
                )
                turns.append(turn)
                save(output / "dialogue.json", turns)
                save(output / "messages.json", messages_to_dict(messages))
                with (output / "dialogue.md").open("a", encoding="utf-8") as stream:
                    stream.write(
                        f"\n## Реплика {len(turns)}\n\nПользователь: {text}\n\nПомощник: {answer}\n"
                    )
                print(f"REPORT: saved turn {len(turns)}, {len(records)} excerpts", flush=True)
                return answer

        prompts = demo_prompts()

        def console_input(prompt: str) -> str:
            text = next(prompts)
            if text.startswith("Я добавил файлы"):
                arrive(workspace)
                recorder.emit("user_added_files", "manual-arrival", files=2)
            print(prompt + text, flush=True)
            return text

        save(
            output / "run.json",
            dict(
                started_at=datetime.now(UTC).isoformat(),
                model=settings.llm_model,
                index=index,
                mcp_transport="stdio",
                recursion_limit=settings.recursion_limit,
                turn_timeout_seconds=settings.turn_timeout_seconds,
                llm_max_tokens=settings.llm_max_tokens,
                llm_timeout_seconds=settings.llm_timeout_seconds,
                real_llm=True,
                real_mcp=True,
                scripted_console_input=True,
                langfuse_enabled=settings.langfuse_enabled,
            ),
        )
        with (
            patch.object(cli.Settings, "from_env", return_value=settings),
            patch.object(cli, "FileOrganizerAgent", ObservedAgent),
            patch("builtins.input", console_input),
        ):
            result = await cli.run(
                argparse.Namespace(env_file=None, check=False, without_elastic=False)
            )
        save(output / "excerpts.json", await export_index("final"))
        checks = validate(histories, sessions, turns, exports)
        save(output / "checks.json", checks)
        print(json.dumps(checks, ensure_ascii=False, indent=2), flush=True)
        # A plausible final answer and successful tool calls do not prove that
        # every catalog record was saved. Check actual files and every turn too.
        from report_fixture import verify as verify_fixture
        from verify_demo import verify as verify_dialogue

        acceptance = verify_dialogue(output)
        save(output / "acceptance.json", acceptance)
        fixture_status = verify_fixture(
            argparse.Namespace(
                workspace=workspace,
                excerpts=output / "excerpts.json",
                before=None,
                expect_same_excerpts=False,
                snapshot=output / "fixture-checks.json",
            )
        )
        return result if all(checks.values()) and acceptance["ok"] and fixture_status == 0 else 1


def demo_prompts():
    # Kept explicit in the report so the demonstration can also be replayed manually.
    return iter(
        [
            "Посмотри input, включая вложенные папки: прочитай каждый документ, предложи структуру "
            "по содержимому. Пока ничего не переноси. Отметь пустой и неоднозначный документы.",
            "Подтверждаю структуру: input/courses/* и recipe.txt в data/courses; "
            "input/projects/* в data/projects; input/instructions/* в data/instructions; "
            "team_meeting.md в data/team. ambiguous.md и empty.txt в data/review, пустой с "
            "пояснением. Имена-дубликаты сохрани оба, без перезаписи. "
            "Обнови каталог всех 12 файлов. "
            "Выполни всё без дополнительных вопросов; пока ничего не индексируй.",
            "Что сейчас лежит в data/projects? Покажи актуальное содержимое и прочитай "
            "search_project.md. Пока ничего не перемещай.",
            "Перенеси эту заметку search_project.md из data/projects в data/courses. "
            "Сохрани имя, UUID, hash и смысловую категорию projects, обнови каталог и "
            "перепроверь перенос. Документ ещё не индексирован: никаких Elastic-операций.",
            "Выбери полезные выдержки ровно из трёх документов: data/courses/search.md, "
            "data/instructions/backups.md и data/courses/search_project.md. "
            "UUID, title и category возьми точно из каталога; "
            "категория не определяется новым путём. "
            "Запиши их в Elasticsearch "
            "через MCP. Выбирай по смыслу, с summary; подготовь через make_excerpt. "
            "Выполни для всех трёх и сообщи результат.",
            "Найди в Elasticsearch, что есть про инвертированный индекс и BM25. Покажи текст, "
            "путь, строки и UUID полезного совпадения, затем открой его исходный файл.",
            "Повторно сохрани в Elastic те же выдержки тех же трёх документов с ровно теми же "
            "диапазонами строк. Это проверка идемпотентности: набор выдержек менять не нужно.",
            "Перенеси индексированный конспект курса поиска в data/reference, сохрани имя. "
            "Обнови пути через elastic_sync_document_path и каталог, не создавая новых выдержек. "
            "Проверь поиском Elasticsearch, что путь стал новым, и открой исходник.",
            "Я добавил файлы, разбери новые. Используй прежние темы и обнови каталог. "
            "Не перемещай старые документы повторно и не индексируй новые без просьбы. "
            "Сохрани все 12 прежних записей каталога и добавь две новые; проверь итог.",
            "/exit",
        ]
    )


def validate(histories, sessions, turns, exports) -> dict[str, bool]:
    messages = histories[-1]
    calls = [c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls]
    results = [m for m in messages if isinstance(m, ToolMessage)]
    pending = {}
    ordered = True
    for msg in messages:
        if isinstance(msg, AIMessage):
            pending.update({c["id"]: c["name"] for c in msg.tool_calls})
        elif isinstance(msg, ToolMessage):
            ordered &= pending.pop(msg.tool_call_id, None) == msg.name
    ids = [m.id for m in messages]
    final_calls = [
        c
        for m in histories[-1][len(histories[-2]) :]
        if isinstance(m, AIMessage)
        for c in m.tool_calls
    ]
    move_calls = [c for c in final_calls if c["name"] == "move"]
    indexed_before = {r["excerpt_id"] for r in exports[4]}
    indexed_repeat = {r["excerpt_id"] for r in exports[6]}
    indexed_after_move = {r["excerpt_id"] for r in exports[7]}
    return {
        "cli_completed_9_turns": len(turns) == 9,
        "one_session": len(set(sessions)) == 1,
        "one_user_message_per_turn": sum(isinstance(m, HumanMessage) for m in messages)
        == len(turns),
        "message_ids_unique": len(ids) == len(set(ids)),
        "tool_calls_and_results_complete_unique_ordered": ordered
        and not pending
        and len({c["id"] for c in calls}) == len(calls)
        and Counter(c["id"] for c in calls) == Counter(m.tool_call_id for m in results),
        "history_preserved_without_readding": all(
            [m.id for m in histories[i]][: len(histories[i - 1])]
            == [m.id for m in histories[i - 1]]
            for i in range(1, len(histories))
        ),
        "at_least_3_indexed_documents": len({r["document_id"] for r in exports[4]}) >= 3,
        "repeat_same_excerpt_keys_count": bool(indexed_before) and indexed_before == indexed_repeat,
        "move_preserves_excerpt_keys": bool(indexed_repeat)
        and indexed_repeat == indexed_after_move,
        "move_updates_an_indexed_path": any(
            r["current_path"].startswith("data/reference/") for r in exports[7]
        ),
        "only_2_new_files_moved": len(move_calls) == 2
        and all(c["args"]["source"].startswith("input/") for c in move_calls),
        "fresh_input_listing_after_arrival": any(
            c["name"] == "ls" and c["args"].get("path") == "input" for c in final_calls
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPORT / "demo-final")
    try:
        raise SystemExit(asyncio.run(run(parser.parse_args().output.resolve())))
    except Exception as exc:
        # Provider exception text can include request details; store only its class.
        print(
            f"Demo interrupted: {type(exc).__name__}. Check existing evidence and service logs.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None

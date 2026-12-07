"""Opt-in live CLI acceptance check; uses the configured LLM and an isolated workspace.

Run with: uv run python scripts/check_scenarios.py
Only console input and the workspace setting are substituted. The CLI, agent,
memory, model and filesystem tools are real. No Elasticsearch is required.
"""

import argparse
import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from file_organizer.adapter.cli import main as cli
from file_organizer.core.config import LAB_DIR, Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): digest(path.read_bytes())
        for folder in ("input", "data")
        for path in sorted((root / folder).rglob("*"))
        if path.is_file()
    }


def catalog_entries(value: object) -> list[dict]:
    """Accept common catalog envelopes without imposing an absent app schema."""
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, dict)]
    if isinstance(value, dict):
        if any(key in value for key in ("path", "current_path", "file_path")):
            return [value]
        return [entry for child in value.values() for entry in catalog_entries(child)]
    return []


def current_path(entry: dict) -> str | None:
    return entry.get("current_path", entry.get("path", entry.get("file_path")))


async def run() -> int:
    settings = Settings.from_env()
    settings.require_llm_key()
    root = LAB_DIR / ".tmp-scenarios" / uuid4().hex
    (root / "input/left").mkdir(parents=True)
    (root / "input/right").mkdir()
    (root / "data").mkdir()
    staging = root.parent / (root.name + "-incoming")
    staging.mkdir()
    documents = {
        "a01.txt": (
            "courses",
            "Курс информационного поиска. Лекция: инвертированный индекс и BM25.",
        ),
        "a02.md": ("courses", "Семинар курса NLP: токенизация, стемминг и оценка поиска по nDCG."),
        "a03.txt": (
            "courses",
            "Учебное задание: сравнить precision и recall на поисковом корпусе.",
        ),
        "left/notes.md": (
            "courses",
            "Конспект лекции по алгоритмам: бинарный поиск, сложность O(log n).",
        ),
        "a04.txt": (
            "projects",
            "Проект Atlas: разработать HTTP API, ответственный Антон, релиз 15 мая.",
        ),
        "a05.md": (
            "projects",
            "Проект навигационного поиска: индексатор Elasticsearch, этапы MVP и релиза.",
        ),
        "a06.txt": (
            "projects",
            "Разработка магазина: исправить корзину, добавить оплату, развернуть staging.",
        ),
        "right/notes.md": (
            "projects",
            "Проект мониторинга: сервис метрик, дашборд, интеграция Prometheus.",
        ),
        "a07.txt": (
            "meetings",
            "Протокол встречи отдела. Решили перенести планёрку на вторник, секретарь Ольга.",
        ),
        "a08.md": (
            "meetings",
            "Итоги встречи с заказчиком: согласовали бюджет, следующий созвон в пятницу.",
        ),
        "empty.txt": ("review", ""),
        "mixed.md": (
            "review",
            "На лекции обсуждали индекс. Возможно, пригодится проекту Atlas; уточнить на встрече.",
        ),
    }
    for path, (_, content) in documents.items():
        (root / "input" / path).write_bytes(content.encode("utf-8"))
    incoming = {
        "new-course.md": "Учебный курс: лабораторная работа по ранжированию документов.",
        "new-meeting.txt": (
            "Протокол встречи: согласован план на июнь, следующая встреча через неделю."
        ),
    }
    for path, content in incoming.items():
        (staging / path).write_bytes(content.encode("utf-8"))
    settings = settings.model_copy(update={"workspace_root": root})
    initial = inventory(root)
    turns: list[dict] = []
    histories: list[list] = []
    session_ids: list[str] = []
    checks: dict[str, bool] = {}

    class ObservedAgent(FileOrganizerAgent):
        async def ask(self, text: str) -> str:
            error = None
            try:
                answer = await super().ask(text)
            except Exception as exc:
                answer = ""
                error = f"{type(exc).__name__}: {exc}"
            assert self.conversation is not None and self.session is not None
            session_ids.append(self.session.session_id)
            state = await self.conversation.graph.aget_state(
                {"configurable": {"thread_id": self.session.session_id}}
            )
            messages = state.values.get("messages", [])
            histories.append(messages)
            catalog = None
            catalog_error = None
            try:
                catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                catalog_error = type(exc).__name__
            turns.append(
                {
                    "request": text,
                    "answer": answer,
                    "error": error,
                    "files": inventory(root),
                    "catalog": catalog,
                    "catalog_error": catalog_error,
                    "messages": messages_to_dict(messages),
                }
            )
            (root / "report.json").write_text(
                json.dumps({"turns": turns}, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if error:
                print(f"CHECK: {error}", flush=True)
            return answer or error or ""

    prompts = iter(
        [
            "Посмотри input и прочитай каждый файл, включая вложенные папки. Разложи все файлы "
            "по содержимому: учебные материалы в data/courses, проекты в data/projects, "
            "протоколы встреч в data/meetings, пустые и неоднозначные в data/review. "
            "При совпадении имён сохрани оба документа. Создай актуальный catalog.json. "
            "Выполни организацию без дополнительных вопросов.",
            "Что сейчас лежит в папке проектов? Также найди в коллекции a01.txt и покажи его путь.",
            "Перенеси эту заметку a01.txt в папку проектов. Сохрани document_id и обнови каталог.",
            "Я добавил файлы, разбери новые. "
            "Используй прежние тематические папки и обнови каталог.",
            "/exit",
        ]
    )

    def console_input(prompt: str) -> str:
        text = next(prompts)
        if len(turns) == 3 and text != "/exit":
            for path in incoming:
                (staging / path).rename(root / "input" / path)
        print(prompt + text, flush=True)
        return text

    print(f"Live model: {settings.llm_model}; isolated workspace: {root}", flush=True)
    with (
        patch.object(cli.Settings, "from_env", return_value=settings),
        patch.object(cli, "FileOrganizerAgent", ObservedAgent),
        patch("builtins.input", console_input),
    ):
        await cli.run(argparse.Namespace(env_file=None, check=False, without_elastic=True))

    def calls(index: int) -> list[dict]:
        messages = histories[index]
        offset = len(histories[index - 1]) if index else 0
        return [
            call
            for msg in messages[offset:]
            if isinstance(msg, AIMessage)
            for call in msg.tool_calls
        ]

    def catalog_matches(index: int) -> bool:
        if turns[index]["catalog_error"] or not turns[index]["catalog"]:
            return False
        entries = catalog_entries(turns[index]["catalog"])
        paths = [current_path(entry) for entry in entries]
        expected = [path for path in turns[index]["files"] if path.startswith("data/")]
        return Counter(paths) == Counter(expected)

    first = turns[0]["files"]
    checks["initial.all_12_files_read"] = {"input/" + path for path in documents} <= {
        c["args"].get("path") for c in calls(0) if c["name"] == "cat"
    }
    checks["initial.no_loss_or_content_changes"] = Counter(initial.values()) == Counter(
        first.values()
    )
    checks["initial.input_empty"] = not any(p.startswith("input/") for p in first)
    checks["initial.themes_correct"] = all(
        any(
            path.startswith(f"data/{topic}/") and sha == initial["input/" + original]
            for path, sha in first.items()
        )
        for original, (topic, _) in documents.items()
        if topic != "review"
    )
    checks["initial.catalog_matches_disk"] = catalog_matches(0)
    checks["dialogue.same_session"] = len(set(session_ids)) == 1
    checks["dialogue.fresh_listing"] = any(c["name"] == "ls" for c in calls(1))
    # A content grep with the filename is not evidence that a file is absent.
    target_path = next((p for p, sha in first.items() if sha == initial["input/a01.txt"]), "")
    verified_location = False
    for message in histories[1][len(histories[0]) :]:
        if not isinstance(message, ToolMessage):
            continue
        observation = json.loads(str(message.content))
        data = observation.get("data") or {}
        if not observation.get("ok"):
            continue
        if message.name == "ls":
            verified_location |= any(
                f"{data.get('path', '').rstrip('/')}/{entry['name']}" == target_path
                for entry in data.get("entries", [])
            )
        elif message.name in {"cat", "head", "tail"}:
            verified_location |= data.get("path") == target_path
        elif message.name == "grep" and data.get("path") == "catalog.json":
            verified_location |= any(
                target_path in entry.get("text", "") for entry in data.get("matches", [])
            )
    checks["dialogue.existing_file_location_verified"] = bool(target_path) and verified_location
    checks["dialogue.history_prefix_preserved"] = all(
        [m.id for m in histories[i]][: len(histories[i - 1])] == [m.id for m in histories[i - 1]]
        for i in range(1, len(histories))
    )
    messages = histories[-1]
    call_ids = [c["id"] for msg in messages if isinstance(msg, AIMessage) for c in msg.tool_calls]
    result_ids = [msg.tool_call_id for msg in messages if isinstance(msg, ToolMessage)]
    pending: dict[str, str] = {}
    ordered = True
    for message in messages:
        if isinstance(message, AIMessage):
            pending.update({c["id"]: c["name"] for c in message.tool_calls})
        elif isinstance(message, ToolMessage):
            ordered &= pending.pop(message.tool_call_id, None) == message.name
    ids = [m.id for m in messages]
    checks["dialogue.tool_pairs_unique_complete_ordered"] = (
        len(call_ids) == len(set(call_ids))
        and Counter(call_ids) == Counter(result_ids)
        and ordered
        and not pending
    )
    checks["dialogue.no_duplicate_messages"] = (
        len(ids) == len(set(ids)) and sum(isinstance(m, HumanMessage) for m in messages) == 4
    )
    sha = initial["input/a01.txt"]
    old = next((p for p, h in first.items() if h == sha), None)
    moved = turns[2]["files"]
    checks["move.old_absent_new_present_same_content"] = (
        old is not None and old not in moved and moved.get("data/projects/a01.txt") == sha
    )
    before = next((e for e in catalog_entries(turns[0]["catalog"]) if current_path(e) == old), {})
    after = next(
        (
            e
            for e in catalog_entries(turns[2]["catalog"])
            if current_path(e) == "data/projects/a01.txt"
        ),
        {},
    )
    checks["move.document_id_preserved"] = bool(before.get("document_id")) and (
        before.get("document_id") == after.get("document_id")
    )
    checks["move.catalog_matches_disk"] = catalog_matches(2)
    final = turns[3]["files"]
    checks["new.fresh_input_listing"] = any(
        c["name"] == "ls" and c["args"].get("path", "").rstrip("/") == "input" for c in calls(3)
    )
    checks["new.only_new_documents_moved"] = len(
        [c for c in calls(3) if c["name"] == "move"]
    ) == 2 and all(
        c["args"].get("source") in {"input/" + p for p in incoming}
        for c in calls(3)
        if c["name"] == "move"
    )
    checks["new.old_files_unchanged"] = all(final.get(p) == h for p, h in moved.items())
    checks["new.all_14_files_preserved_and_input_empty"] = Counter(final.values()) == Counter(
        [*initial.values(), *[digest(content.encode()) for content in incoming.values()]]
    ) and all(p.startswith("data/") for p in final)
    checks["new.catalog_matches_disk"] = catalog_matches(3)
    checks["all_turns_completed"] = all(t["error"] is None for t in turns)
    report = {
        "model": settings.llm_model,
        "recursion_limit": settings.recursion_limit,
        "turn_timeout_seconds": settings.turn_timeout_seconds,
        "checks": checks,
        "turns": turns,
    }
    (root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for name, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'} {name}")
    print(f"Report: {root / 'report.json'}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))

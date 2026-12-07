"""Interactive CLI adapter; its prompt loop is not a ReAct agent loop."""

import argparse
import asyncio
from pathlib import Path

from pydantic import ValidationError

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import MCPConnectionError
from file_organizer.core.config import Settings
from file_organizer.core.conversation_error import ConversationError
from file_organizer.core.file_organizer_agent import FileOrganizerAgent


async def run(args: argparse.Namespace) -> int:
    settings = Settings.from_env(args.env_file)
    without_elastic = (
        not settings.elasticsearch_enabled if args.without_elastic is None else args.without_elastic
    )
    agent = FileOrganizerAgent(settings, without_elastic=without_elastic)
    try:
        await agent.initialize(with_conversation=not args.check)
        print(f"Workspace: {settings.workspace_root}")
        print("Tools: " + ", ".join(tool.name for tool in agent.tools))
        if without_elastic:
            print(
                "Elasticsearch отключён. Включение: --with-elastic или ELASTICSEARCH_ENABLED=true."
            )
        elif agent.mcp_error:
            print("MCP недоступен: " + agent.mcp_error)
            print("Файловая организация доступна. Для повторного подключения: /reconnect.")
        if args.check:
            print("Конфигурация и обнаружение tools проверены. Запросов к LLM не было.")
            return 0

        if agent.tracing is not None and agent.tracing.callback is not None:
            print("Langfuse: трассировка включена.")
        print(f"Модель: {settings.llm_model}. Команды: /help, /tools, /reset, /exit.")
        while True:
            try:
                text = input("\nВы> ").strip()
            except EOFError:
                break
            if not text:
                continue
            if text in {"/exit", "/quit"}:
                break
            if text == "/help":
                print(
                    "Напишите просьбу об осмотре или организации файлов. "
                    "Новые файлы добавляйте в input и сообщайте об этом в следующей реплике.\n"
                    "/tools — список tools; /reset — сбросить контекст; "
                    "/reconnect — повторить подключение MCP; /exit — завершить."
                )
                continue
            if text == "/tools":
                for tool in agent.tools:
                    print(f"{tool.name}: {tool.description}")
                continue
            if text == "/reset":
                await agent.reset()
                print("Контекст очищен.")
                continue
            if text == "/reconnect":
                try:
                    await agent.reconnect_elastic()
                    print("MCP подключён; tools обновлены, история сохранена.")
                except MCPConnectionError as exc:
                    print("MCP недоступен: " + str(exc))
                continue
            try:
                print("Помощник> " + await agent.ask(text))
            except ConversationError as exc:
                print(f"Ошибка: {exc}")
                print(
                    "Контекст сброшен после прерванного запроса. Уже выполненные перемещения "
                    "и MCP-операции сохраняются; попросите заново проверить состояние."
                )
        return 0
    finally:
        await agent.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Организация файлов через готового ReAct-агента.")
    parser.add_argument(
        "--env-file", type=Path, help="Путь к .env (по умолчанию lab1/file_organizer/.env)."
    )
    elastic_flags = parser.add_mutually_exclusive_group()
    elastic_flags.add_argument(
        "--without-elastic",
        action="store_true",
        default=None,
        help="Явно запустить только локальные tools без Elasticsearch.",
    )
    elastic_flags.add_argument(
        "--with-elastic",
        dest="without_elastic",
        action="store_false",
        help="Явно подключить Elasticsearch через MCP (по умолчанию включён).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Проверить сборку tools и MCP без ключа и запросов LLM.",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nСессия завершена.")
        return 130
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_url=False):
            print(f"Ошибка настройки {'.'.join(map(str, error['loc']))}: {error['msg']}")
        return 2
    except (ValueError, MCPConnectionError) as exc:
        print(f"Ошибка запуска: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Exercise the real library agent graph without network calls or API keys."""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from pydantic import Field, PrivateAttr

from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.conversation_error import ConversationError
from file_organizer.core.lang_graph_agent_conversation import LangGraphAgentConversation
from file_organizer.usecase.chat import ChatSession


class ScriptedChatModel(BaseChatModel):
    responses: list[AIMessage]
    delays: list[float] = Field(default_factory=list)
    repeat_last: bool = False
    _seen: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-offline-test-model"

    @property
    def calls(self) -> list[list[BaseMessage]]:
        return self._seen

    def bind_tools(self, tools: Sequence[BaseTool], **kwargs: Any) -> "ScriptedChatModel":
        # The real create_agent factory still binds tools and runs its own graph.
        return self

    def _respond(self, call_index: int) -> ChatResult:
        if call_index >= len(self.responses):
            if not self.repeat_last:
                raise AssertionError("Agent made an unexpected extra model call.")
            response = self.responses[-1]
        else:
            response = self.responses[call_index]
        return ChatResult(generations=[ChatGeneration(message=response.model_copy(deep=True))])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._seen.append(list(messages))
        return self._respond(len(self._seen) - 1)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        call_index = len(self._seen)
        self._seen.append(list(messages))
        if call_index < len(self.delays):
            await asyncio.sleep(self.delays[call_index])
        return self._respond(call_index)


def call(name: str, arguments: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": call_id}])


def observations(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    return [json.loads(message.content) for message in messages if isinstance(message, ToolMessage)]


def workspace(tmp_path: Path) -> FilesystemBackend:
    root = tmp_path / "workspace"
    (root / "input").mkdir(parents=True)
    (root / "data").mkdir()
    return FilesystemBackend(root)


@pytest.mark.asyncio
async def test_real_graph_moves_bytes_remembers_turn_and_sees_new_files(tmp_path: Path) -> None:
    files = workspace(tmp_path)
    original_bytes = "# Поиск\r\nИндекс хранит выдержки.\n".encode()
    original = files.root / "input/search.md"
    original.write_bytes(original_bytes)
    model = ScriptedChatModel(
        responses=[
            call("ls", {"path": "input"}, "list-initial"),
            call("cat", {"path": "input/search.md"}, "read-original"),
            call(
                "move",
                {"source": "input/search.md", "destination": "data/courses/search.md"},
                "move-original",
            ),
            AIMessage(content="Документ перенесён в курсы."),
            call("ls", {"path": "input"}, "list-new"),
            AIMessage(content="В input появился meeting.txt."),
        ]
    )
    toolkit = FilesystemTools(files, WebFetcherTool())
    conversation = LangGraphAgentConversation(model, toolkit.tools, elastic_enabled=False)
    session = ChatSession(conversation)
    session_id = session.session_id

    assert await session.ask("Прочитай input и перенеси заметку в курсы.") == (
        "Документ перенесён в курсы."
    )
    assert not original.exists()
    assert (files.root / "data/courses/search.md").read_bytes() == original_bytes
    read_observation = observations(model.calls[2])[-1]
    assert read_observation["ok"] is True
    assert read_observation["data"]["text"] == original_bytes.decode()

    # Simulate the user dropping another file into an already-open CLI session.
    (files.root / "input/meeting.txt").write_text("Встреча по проекту", encoding="utf-8")
    assert await session.ask("Я добавил файлы, посмотри новые.") == (
        "В input появился meeting.txt."
    )
    assert session.session_id == session_id
    human_messages = [
        message.content for message in model.calls[4] if isinstance(message, HumanMessage)
    ]
    assert human_messages == [
        "Прочитай input и перенеси заметку в курсы.",
        "Я добавил файлы, посмотри новые.",
    ]
    assert any(
        isinstance(message, AIMessage) and message.content == "Документ перенесён в курсы."
        for message in model.calls[4]
    )
    fresh_listing = observations(model.calls[5])[-1]
    assert [entry["name"] for entry in fresh_listing["data"]["entries"]] == ["meeting.txt"]
    assert len(model.calls) == 6


@pytest.mark.asyncio
async def test_turn_timeout_resets_memory_without_repeating_completed_move(tmp_path: Path) -> None:
    files = workspace(tmp_path)
    original_bytes = b"original\r\nbytes\n"
    source = files.root / "input/source.txt"
    source.write_bytes(original_bytes)
    model = ScriptedChatModel(
        responses=[
            call(
                "move",
                {"source": "input/source.txt", "destination": "data/source.txt"},
                "move-before-timeout",
            ),
            AIMessage(content="This response is cancelled by the timeout."),
            AIMessage(content="Новый запрос выполнен."),
        ],
        delays=[0, 1, 0],
    )
    toolkit = FilesystemTools(files, WebFetcherTool())
    conversation = LangGraphAgentConversation(
        model,
        toolkit.tools,
        elastic_enabled=False,
        turn_timeout_seconds=0.15,
    )
    session = ChatSession(conversation)
    failed_thread = session.session_id

    with pytest.raises(ConversationError, match="таймаут"):
        await session.ask("Перенеси файл.")

    assert len(model.calls) == 2  # No automatic retry of the interrupted turn.
    assert session.session_id != failed_thread
    assert not source.exists()
    assert (files.root / "data/source.txt").read_bytes() == original_bytes
    failed_state = await conversation.graph.aget_state(
        {"configurable": {"thread_id": failed_thread}}
    )
    assert failed_state.values == {}
    assert await session.ask("Начни новый разговор.") == "Новый запрос выполнен."
    assert [
        message.content for message in model.calls[-1] if isinstance(message, HumanMessage)
    ] == ["Начни новый разговор."]
    assert not any(isinstance(message, ToolMessage) for message in model.calls[-1])


@pytest.mark.asyncio
async def test_recursion_limit_stops_tool_loop_and_resets_failed_session(tmp_path: Path) -> None:
    files = workspace(tmp_path)
    model = ScriptedChatModel(
        responses=[call("ls", {"path": "input"}, "loop-list")],
        repeat_last=True,
    )
    toolkit = FilesystemTools(files, WebFetcherTool())
    conversation = LangGraphAgentConversation(
        model, toolkit.tools, elastic_enabled=False, recursion_limit=4
    )
    session = ChatSession(conversation)
    failed_thread = session.session_id

    with pytest.raises(ConversationError, match="лимит шагов"):
        await session.ask("Продолжай вызывать ls.")

    assert 1 <= len(model.calls) <= 4
    assert session.session_id != failed_thread
    failed_state = await conversation.graph.aget_state(
        {"configurable": {"thread_id": failed_thread}}
    )
    assert failed_state.values == {}
    # Only an explicit subsequent request runs the model again, on a fresh thread.
    calls_before_next_turn = len(model.calls)
    model.responses.extend(
        AIMessage(content="Готово.")
        for _ in range(calls_before_next_turn - len(model.responses) + 1)
    )
    assert await session.ask("Ответь без tools.") == "Готово."
    assert len(model.calls) == calls_before_next_turn + 1
    assert [
        message.content for message in model.calls[-1] if isinstance(message, HumanMessage)
    ] == ["Ответь без tools."]


async def test_rebinding_tools_keeps_history_and_thread(tmp_path: Path):
    model = ScriptedChatModel(responses=[AIMessage(content="Первый"), AIMessage(content="Второй")])
    toolkit = FilesystemTools(workspace(tmp_path), WebFetcherTool())
    conversation = LangGraphAgentConversation(model, toolkit.tools, elastic_enabled=False)
    session = ChatSession(conversation)
    thread = session.session_id
    await session.ask("До подключения")
    conversation.configure_tools(toolkit.tools, elastic_enabled=True)
    await session.ask("После подключения")
    assert session.session_id == thread
    assert [m.content for m in model.calls[-1] if isinstance(m, HumanMessage)] == [
        "До подключения",
        "После подключения",
    ]

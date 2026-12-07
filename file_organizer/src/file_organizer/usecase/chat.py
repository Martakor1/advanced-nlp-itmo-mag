"""One interactive conversation, with session lifetime owned by the application."""

from uuid import uuid4

from file_organizer.core.conversation_error import ConversationError
from file_organizer.core.lang_graph_agent_conversation import LangGraphAgentConversation


class ChatSession:
    def __init__(self, conversation: LangGraphAgentConversation) -> None:
        self._conversation = conversation
        self.session_id = uuid4().hex

    async def ask(self, text: str) -> str:
        if not text.strip():
            raise ValueError("Сообщение не должно быть пустым.")
        try:
            return await self._conversation.reply(text, self.session_id)
        except ConversationError:
            # A cancelled turn may have an unfinished tool-call checkpoint.
            # Start a clean thread; never automatically repeat file/MCP mutations.
            await self.reset()
            raise

    async def reset(self) -> None:
        await self._conversation.forget(self.session_id)
        self.session_id = uuid4().hex

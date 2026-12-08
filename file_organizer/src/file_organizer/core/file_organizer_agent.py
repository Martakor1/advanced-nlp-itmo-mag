"""Application composition and explicit lifecycle of a file organizer agent."""

import asyncio
from typing import Annotated, Any
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, tool
from pydantic import Field

from file_organizer.adapter.llm.openai_model_adapter import OpenAIModelAdapter
from file_organizer.adapter.observability.langfuse_tracing import LangfuseTracing
from file_organizer.adapter.tool.elastic_backend.elastic_mcp import (
    ElasticsearchMCPAdapter,
    MCPConnectionError,
)
from file_organizer.adapter.tool.elastic_backend.excerpt_backend import ExcerptBackend
from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.adapter.tool.filesystem_backend.filesystem_backend import FilesystemBackend
from file_organizer.adapter.tool.filesystem_backend.json_catalog_backend import JsonCatalogBackend
from file_organizer.adapter.tool.filesystem_tools import FilesystemTools
from file_organizer.adapter.tool.skill_tools import SkillTools
from file_organizer.adapter.tool.web_fetcher_tool import WebFetcherTool
from file_organizer.core.config import Settings
from file_organizer.core.excerpt_limits import MAX_EXCERPT_CHARS
from file_organizer.core.filesystem_error import FilesystemError
from file_organizer.core.lang_graph_agent_conversation import LangGraphAgentConversation
from file_organizer.core.tool_result import ToolResult
from file_organizer.usecase.chat import ChatSession


class FileOrganizerAgent:
    """Own adapters, tools and conversation for one application instance.

    Construction only records configuration. Call ``initialize`` explicitly
    before using the agent; MCP discovery needs an asynchronous startup phase.
    This class owns concrete adapters; LangGraphConversation receives initialized
    model and tools without constructing infrastructure itself.
    """

    def __init__(self, settings: Settings, *, without_elastic: bool | None = None) -> None:
        self.settings = settings
        self.elastic_enabled = (
            settings.elasticsearch_enabled if without_elastic is None else not without_elastic
        )
        self.file_system_backend: FilesystemBackend | None = None
        self.catalog_backend: JsonCatalogBackend | None = None
        self.toolkit: FilesystemTools | None = None
        self.skill_toolkit: SkillTools | None = None
        self.web: WebFetcherTool | None = None
        self.elastic: ElasticsearchMCPAdapter | None = None
        self.elastic_toolkit: ElasticTools | None = None
        self.excerpt_backend: ExcerptBackend | None = None
        self.mcp_error: str | None = None
        self.local_tools: list[BaseTool] = []
        self.elastic_tools: list[BaseTool] = []
        self.tools: list[BaseTool] = []
        self.llm: BaseChatModel | None = None
        self.conversation: LangGraphAgentConversation | None = None
        self.session: ChatSession | None = None
        self.tracing: LangfuseTracing | None = None
        self._tools_initialized = False

    async def initialize(self, *, with_conversation: bool = True) -> None:
        """Initialize owned components once; optionally check tools without an LLM.

        ``with_conversation=False`` supports CLI ``--check`` without an API key.
        A later ordinary call adds the model and conversation, reusing the tools.
        A missing key is reported before filesystem setup or MCP discovery.
        """
        if with_conversation:
            self.settings.require_llm_key()
            self.settings.require_langfuse_keys()
        if not self._tools_initialized:
            self._initialize_local_tools()
            if self.elastic_enabled:
                self.elastic = ElasticsearchMCPAdapter(
                    self.settings.mcp_connection(),
                    discovery_timeout_seconds=self.settings.mcp_discovery_timeout_seconds,
                    tool_timeout_seconds=self.settings.mcp_tool_timeout_seconds,
                    max_output_chars=self.settings.max_output_chars,
                )
                assert self.file_system_backend is not None
                assert self.excerpt_backend is not None
                self.elastic_toolkit = ElasticTools(
                    self.elastic, self.file_system_backend, self.excerpt_backend
                )
                try:
                    await self.elastic.discover_tools()
                    self.elastic_tools = self.elastic_toolkit.tools
                except MCPConnectionError as exc:
                    if not with_conversation:
                        raise
                    self.mcp_error = str(exc)
            self.tools = [*self.local_tools, *self.elastic_tools]
            self._tools_initialized = True
        if with_conversation and self.session is None:
            assert self.skill_toolkit is not None
            self.llm = OpenAIModelAdapter(self.settings).create_model()
            self.tracing = LangfuseTracing(self.settings)
            self.tracing.initialize()
            self.conversation = LangGraphAgentConversation(
                self.llm,
                self.tools,
                index_name=self.settings.elasticsearch_index,
                elastic_enabled=bool(self.elastic_tools),
                skills=self.skill_toolkit.catalog,
                callbacks=[self.tracing.callback] if self.tracing.callback is not None else [],
                recursion_limit=self.settings.recursion_limit,
                turn_timeout_seconds=self.settings.turn_timeout_seconds,
            )
            self.session = ChatSession(self.conversation)

    async def reconnect_elastic(self) -> None:
        """Retry MCP discovery and rebind tools without clearing conversation history."""
        if not self.elastic_enabled or self.elastic is None:
            raise MCPConnectionError("Elasticsearch отключён; запустите CLI с --with-elastic.")
        try:
            await self.elastic.discover_tools()
        except MCPConnectionError as exc:
            self.mcp_error = str(exc)
            raise
        assert self.elastic_toolkit is not None
        self.elastic_tools = self.elastic_toolkit.tools
        self.tools = [*self.local_tools, *self.elastic_tools]
        self.mcp_error = None
        if self.conversation is not None:
            self.conversation.configure_tools(self.tools, elastic_enabled=True)

    def _initialize_local_tools(self) -> None:
        self.file_system_backend = FilesystemBackend(
            self.settings.workspace_root,
            max_file_bytes=self.settings.max_file_bytes,
        )
        for folder in ("input", "data"):
            try:
                self.file_system_backend.ensure_directory(folder)
            except FilesystemError as exc:
                raise ValueError(f"workspace/{folder}: {exc}") from None
        self.web = WebFetcherTool(
            timeout_seconds=self.settings.web_timeout_seconds,
            max_bytes=self.settings.web_max_bytes,
            max_output_chars=self.settings.max_output_chars,
        )
        self.catalog_backend = JsonCatalogBackend(self.file_system_backend)
        self.toolkit = FilesystemTools(
            self.file_system_backend,
            max_output_chars=self.settings.max_output_chars,
            max_list_entries=self.settings.max_list_entries,
            catalog_backend=self.catalog_backend,
        )
        self.skill_toolkit = SkillTools()
        self.excerpt_backend = ExcerptBackend(self.file_system_backend)
        make_excerpt_tool = tool(self.make_excerpt, parse_docstring=True)
        make_excerpt_tool.description += f" Maximum excerpt length: {MAX_EXCERPT_CHARS} characters."
        make_excerpt_tool.handle_validation_error = ElasticTools.handle_tool_validation_error
        self.local_tools = [
            *self.toolkit.tools,
            self.web.tool,
            tool(self.generate_document_id_tool),
            make_excerpt_tool,
            *self.skill_toolkit.tools,
        ]

    # TODO force agent to choose excerpt lines by semantic value, not first N lines
    # TODO проверить покрытие выдержками и поиск по выдержкам синонимичный (полагаемся на elastic)
    def make_excerpt(
        self,
        path: str,
        start_line: Annotated[int, Field(strict=True, ge=1)],
        end_line: Annotated[int, Field(strict=True, ge=1)],
    ) -> dict[str, Any]:
        """Prepare an exact excerpt within the shared character limit for subsequent indexing.

        Python slices source lines, retains CRLF/LF and computes the content hash.
        Use the returned path and range in elastic_upsert_excerpts; do not copy text/hash.
        Select a meaningful section after reading the file; do not mechanically chunk
        from its beginning. suggested_end_line is a technical ceiling, not a semantic
        recommendation. Reselect useful complete sections if a range is too large.
        This tool prepares data but does not index it.

        Args:
            path: Existing canonical workspace-relative data/... file path.
            start_line: First source line, 1-based inclusive.
            end_line: Last source line, 1-based inclusive.
        """
        if self.excerpt_backend is None:
            return ToolResult.failure("not_initialized", "Initialize the agent first.").to_dict()
        try:
            return ToolResult.success(
                **self.excerpt_backend.make(path, start_line, end_line)
            ).to_dict()
        except FilesystemError as exc:
            return ToolResult.failure(exc.code, str(exc)).to_dict()

    def generate_document_id_tool(self) -> dict[str, Any]:
        """Generate a UUID4 document_id for a new catalog entry, independently of its filename.

        Normal move already assigns and saves IDs in Python; use its returned document.
        Use this only for an explicitly requested manual record without an existing ID.
        Preserve existing IDs when moving or indexing documents. No confirmation is needed.
        This tool returns an ID; use write to save the complete updated catalog afterward.
        """
        return ToolResult.success(document_id=str(uuid4())).to_dict()

    async def ask(self, text: str) -> str:
        """Process a message through the initialized conversation and its session."""
        return await self._require_session().ask(text)

    async def reset(self) -> None:
        """Forget the current conversation, retaining adapters and tools."""
        await self._require_session().reset()
        if self.excerpt_backend is not None:
            self.excerpt_backend.clear()

    async def close(self) -> None:
        """Clear session memory and drain tracing events when this agent is closed."""
        try:
            if self.session is not None:
                await self.reset()
                self.session = None
        finally:
            if self.tracing is not None:
                await asyncio.to_thread(self.tracing.shutdown)

    def _require_session(self) -> ChatSession:
        if self.session is None:
            raise RuntimeError("Call await agent.initialize() before starting a conversation.")
        return self.session

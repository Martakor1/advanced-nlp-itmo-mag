"""OpenAI / OpenAI-compatible provider with tool calling."""

from langchain_openai import ChatOpenAI

from file_organizer.core.config import Settings


class OpenAIModelAdapter:
    """Own provider configuration and lazily construct one reusable chat model."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model: ChatOpenAI | None = None

    def create_model(self) -> ChatOpenAI:
        """Initialize the model once; construction sends no LLM requests."""
        if self.model is None:
            self.settings.require_llm_key()
            self.model = ChatOpenAI(
                model=self.settings.llm_model,
                api_key=self.settings.openai_api_key,
                base_url=self.settings.openai_base_url,
                temperature=self.settings.llm_temperature,
                timeout=self.settings.llm_timeout_seconds,
                max_tokens=self.settings.llm_max_tokens,
                max_retries=0,
                model_kwargs={"parallel_tool_calls": False},
            )
        return self.model

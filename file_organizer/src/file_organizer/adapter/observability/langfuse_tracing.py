"""Own one optional Langfuse client and one callback for the entire graph."""

import logging
from typing import TYPE_CHECKING

from langchain_core.callbacks import BaseCallbackHandler

from file_organizer.core.config import Settings

if TYPE_CHECKING:
    from langfuse import Langfuse

logger = logging.getLogger(__name__)


class LangfuseTracing:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Langfuse | None = None
        self._closed = False
        self.callback: BaseCallbackHandler | None = None

    def initialize(self) -> None:
        """Create the SDK client lazily; disabled tracing never initializes Langfuse."""
        if not self._settings.langfuse_enabled or self.callback is not None:
            return
        self._settings.require_langfuse_keys()

        from langfuse import Langfuse

        from file_organizer.adapter.observability.tool_result_callback_handler import (
            ToolResultCallbackHandler,
        )

        assert self._settings.langfuse_public_key is not None
        assert self._settings.langfuse_secret_key is not None
        public_key = self._settings.langfuse_public_key.get_secret_value()
        self._client = Langfuse(
            public_key=public_key,
            secret_key=self._settings.langfuse_secret_key.get_secret_value(),
            base_url=self._settings.langfuse_base_url,
            timeout=self._settings.langfuse_timeout_seconds,
            tracing_enabled=True,
        )
        self.callback = ToolResultCallbackHandler(public_key=public_key)

    def shutdown(self) -> None:
        """Drain queued events once; telemetry failures must not break CLI shutdown."""
        if self._client is None or self._closed:
            return
        self._closed = True
        try:
            self._client.shutdown()
        except Exception as exc:
            logger.warning("Langfuse shutdown failed (%s).", type(exc).__name__)

"""Shared application settings and environment configuration."""

from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

if TYPE_CHECKING:
    from langchain_mcp_adapters.sessions import Connection

AGENT_DIR = Path(__file__).resolve().parents[3]
LAB_DIR = AGENT_DIR.parent


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace_root: Path = LAB_DIR / "workspace"
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    llm_model: str = Field(default="gpt-4.1-mini", min_length=1)
    llm_temperature: float = Field(default=0, ge=0, le=2)
    llm_timeout_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    llm_max_tokens: int = Field(default=4096, gt=0)
    turn_timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)
    recursion_limit: int = Field(default=300, ge=2)
    max_file_bytes: int = Field(default=20_480, gt=0)
    max_output_chars: int = Field(default=12_000, gt=0)
    max_list_entries: int = Field(default=200, gt=0)
    web_timeout_seconds: float = Field(default=15, gt=0, allow_inf_nan=False)
    web_max_bytes: int = Field(default=65_536, gt=0)
    langfuse_enabled: bool = False
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "http://localhost:3000"
    langfuse_timeout_seconds: int = Field(default=5, gt=0)
    elasticsearch_enabled: bool = True
    mcp_transport: Literal["streamable_http", "stdio"] = "streamable_http"
    mcp_url: str = "http://localhost:8000/mcp"
    mcp_authorization: SecretStr | None = None
    mcp_server_command: str | None = None
    mcp_server_args: list[str] = Field(default_factory=list)
    mcp_server_env: dict[str, str] = Field(default_factory=dict, repr=False)
    mcp_discovery_timeout_seconds: float = Field(default=15, gt=0, allow_inf_nan=False)
    mcp_tool_timeout_seconds: float = Field(default=20, gt=0, allow_inf_nan=False)
    elasticsearch_index: str = "lab1-excerpts"

    @field_validator("workspace_root", mode="after")
    @classmethod
    def resolve_workspace(cls, path: Path) -> Path:
        return (LAB_DIR / path).resolve()

    @field_validator("openai_base_url", "mcp_url", "langfuse_base_url")
    @classmethod
    def validate_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Expected an HTTP(S) URL without embedded credentials.")
        _ = parsed.port
        return value

    @field_validator("elasticsearch_index")
    @classmethod
    def validate_index(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,254}", value):
            raise ValueError("Use one explicit lowercase teaching index name without wildcards.")
        return value

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> Settings:
        # A shell variable always takes precedence over .env; no secret is printed.
        load_dotenv(env_file or AGENT_DIR / ".env", override=False)
        aliases = {
            "workspace_root": "WORKSPACE_ROOT",
            "openai_api_key": "OPENAI_API_KEY",
            "openai_base_url": "OPENAI_BASE_URL",
            "llm_model": "LLM_MODEL",
            "llm_temperature": "LLM_TEMPERATURE",
            "llm_timeout_seconds": "LLM_TIMEOUT_SECONDS",
            "llm_max_tokens": "LLM_MAX_TOKENS",
            "turn_timeout_seconds": "TURN_TIMEOUT_SECONDS",
            "recursion_limit": "AGENT_RECURSION_LIMIT",
            "max_file_bytes": "MAX_FILE_BYTES",
            "max_output_chars": "MAX_OUTPUT_CHARS",
            "max_list_entries": "MAX_LIST_ENTRIES",
            "web_timeout_seconds": "WEB_TIMEOUT_SECONDS",
            "web_max_bytes": "WEB_MAX_BYTES",
            "langfuse_enabled": "LANGFUSE_ENABLED",
            "langfuse_public_key": "LANGFUSE_PUBLIC_KEY",
            "langfuse_secret_key": "LANGFUSE_SECRET_KEY",
            "langfuse_base_url": "LANGFUSE_BASE_URL",
            "langfuse_timeout_seconds": "LANGFUSE_TIMEOUT_SECONDS",
            "elasticsearch_enabled": "ELASTICSEARCH_ENABLED",
            "mcp_transport": "MCP_TRANSPORT",
            "mcp_url": "MCP_URL",
            "mcp_authorization": "MCP_AUTHORIZATION",
            "mcp_server_command": "MCP_SERVER_COMMAND",
            "mcp_discovery_timeout_seconds": "MCP_DISCOVERY_TIMEOUT_SECONDS",
            "mcp_tool_timeout_seconds": "MCP_TOOL_TIMEOUT_SECONDS",
            "elasticsearch_index": "ELASTICSEARCH_INDEX",
        }
        values: dict[str, Any] = {
            name: os.environ[variable]
            for name, variable in aliases.items()
            if os.environ.get(variable, "").strip()
        }
        for field, variable in (
            ("mcp_server_args", "MCP_SERVER_ARGS"),
            ("mcp_server_env", "MCP_SERVER_ENV"),
        ):
            if os.environ.get(variable):
                try:
                    values[field] = json.loads(os.environ[variable])
                except json.JSONDecodeError:
                    raise ValueError(f"{variable} must contain valid JSON.") from None
        return cls.model_validate(values)

    def require_llm_key(self) -> None:
        if self.openai_api_key is None or not self.openai_api_key.get_secret_value().strip():
            raise ValueError("Задайте OPENAI_API_KEY в lab1/file_organizer/.env или окружении.")

    def require_langfuse_keys(self) -> None:
        """Reject enabled tracing without credentials, without exposing their values."""
        if self.langfuse_enabled and any(
            key is None or not key.get_secret_value().strip()
            for key in (self.langfuse_public_key, self.langfuse_secret_key)
        ):
            raise ValueError(
                "Для LANGFUSE_ENABLED=true задайте LANGFUSE_PUBLIC_KEY и LANGFUSE_SECRET_KEY."
            )

    def mcp_connection(self) -> Connection:
        if self.mcp_transport == "stdio":
            if not self.mcp_server_command:
                raise ValueError("Для MCP_TRANSPORT=stdio задайте MCP_SERVER_COMMAND.")
            return {
                "transport": "stdio",
                "command": self.mcp_server_command,
                "args": self.mcp_server_args,
                "env": self.mcp_server_env,
            }
        headers = {}
        if self.mcp_authorization is not None:
            headers["Authorization"] = self.mcp_authorization.get_secret_value()
        return {
            "transport": "streamable_http",
            "url": self.mcp_url,
            "headers": headers,
            "timeout": timedelta(seconds=self.mcp_tool_timeout_seconds),
            "sse_read_timeout": timedelta(seconds=self.mcp_tool_timeout_seconds),
        }

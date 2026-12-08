"""Standalone LangChain tool for bounded HTTP reads."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from langchain.tools import tool
from pydantic import Field

from file_organizer.adapter.tool.validation_error import handle_pydantic_validation_error
from file_organizer.core.tool_result import ToolResult


class WebFetcherTool:
    def __init__(
        self,
        timeout_seconds: float = 15,
        max_bytes: int = 65_536,
        *,
        max_output_chars: int = 12_000,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0 or max_bytes <= 0:
            raise ValueError("HTTP timeout and output limits must be positive.")
        if type(max_output_chars) is not int or max_output_chars <= 0:
            raise ValueError("Tool output limit must be a positive integer.")
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self._max_output_chars = max_output_chars
        self._transport = transport
        self.tool = tool(self.web_fetch, parse_docstring=True)
        self.tool.handle_validation_error = handle_pydantic_validation_error

    def web_fetch(
        self, url: Annotated[str, Field(strict=True, min_length=1, max_length=8192)]
    ) -> dict[str, Any]:
        """Fetch a known text/HTML URL with timeout and size limits; return URLs, status and text.

        Args:
            url: Absolute HTTP(S) page URL without embedded credentials.
        """
        observation = self.fetch(url).to_dict()
        data = observation["data"]
        if data is not None and isinstance(data.get("text"), str):
            text = data["text"]
            data["text"] = text[: self._max_output_chars]
            data["truncated"] = data.get("truncated", False) or len(text) > self._max_output_chars
        return observation

    @staticmethod
    def _invalid_url(url: str) -> str | None:
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return "Only absolute HTTP(S) URLs are allowed."
            if parsed.username is not None or parsed.password is not None:
                return "URLs with embedded credentials are not allowed."
            # Validate an invalid or out-of-range explicit port before networking.
            _ = parsed.port
        except (TypeError, ValueError):
            return "Invalid HTTP(S) URL."
        return None

    @staticmethod
    def _failure(code: str, message: str, metadata: dict) -> ToolResult:
        return replace(
            ToolResult.failure(code, message),
            data={**metadata, "text": "", "truncated": False},
        )

    def fetch(self, url: str) -> ToolResult:
        invalid_url = self._invalid_url(url)
        if invalid_url:
            return ToolResult.failure("invalid_url", invalid_url)

        started = time.monotonic()
        metadata = {"url": url, "final_url": url, "status": None}
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.timeout_seconds),
                follow_redirects=False,
                transport=self._transport,
                trust_env=False,
            ) as client:
                current_url = url
                redirect_count = 0
                while True:
                    remaining_seconds = self.timeout_seconds - (time.monotonic() - started)
                    if remaining_seconds <= 0:
                        raise httpx.ReadTimeout("Page fetch exceeded total timeout.")
                    with client.stream(
                        "GET",
                        current_url,
                        headers={"Accept": "text/*, application/xhtml+xml"},
                        timeout=remaining_seconds,
                    ) as response:
                        metadata = {
                            "url": url,
                            "final_url": str(response.url),
                            "status": response.status_code,
                        }
                        if response.has_redirect_location:
                            if redirect_count == 5:
                                return self._failure(
                                    "too_many_redirects",
                                    "At most 5 redirects are allowed.",
                                    metadata,
                                )
                            next_url = str(response.url.join(response.headers["location"]))
                            invalid_redirect = self._invalid_url(next_url)
                            if invalid_redirect:
                                return self._failure("invalid_url", invalid_redirect, metadata)
                            current_url = next_url
                            redirect_count += 1
                            continue
                        if not response.is_success:
                            return self._failure(
                                "http_error", f"HTTP {response.status_code}.", metadata
                            )
                        mime = (
                            response.headers.get("content-type", "")
                            .split(";", 1)[0]
                            .strip()
                            .lower()
                        )
                        if not (mime.startswith("text/") or mime == "application/xhtml+xml"):
                            return self._failure(
                                "unsupported_content_type",
                                "The URL must return text or HTML.",
                                {**metadata, "content_type": mime},
                            )
                        body = bytearray()
                        truncated = False
                        for chunk in response.iter_bytes(chunk_size=4096):
                            if time.monotonic() - started > self.timeout_seconds:
                                raise httpx.ReadTimeout("Page fetch exceeded total timeout.")
                            remaining = self.max_bytes + 1 - len(body)
                            body.extend(chunk[:remaining])
                            if len(body) > self.max_bytes:
                                truncated = True
                                break
                        if time.monotonic() - started > self.timeout_seconds:
                            raise httpx.ReadTimeout("Page fetch exceeded total timeout.")
                        encoding = response.encoding or "utf-8"
                        try:
                            text = bytes(body[: self.max_bytes]).decode(encoding, errors="replace")
                        except LookupError:
                            text = bytes(body[: self.max_bytes]).decode("utf-8", errors="replace")
                        return ToolResult.success(
                            **metadata,
                            text=text,
                            truncated=truncated,
                        )
        except httpx.TimeoutException:
            return self._failure(
                "timeout", f"HTTP request exceeded {self.timeout_seconds:g} seconds.", metadata
            )
        except (httpx.RequestError, httpx.InvalidURL):
            return self._failure(
                "http_request_error",
                "HTTP request failed (connection, redirect or URL error).",
                metadata,
            )

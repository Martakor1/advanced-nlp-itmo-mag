import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    url: str
    index: str
    authorization: str = field(repr=False)
    timeout: float
    host: str
    port: int
    transport: str

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(Path(__file__).resolve().parents[4] / ".env")
        value = cls(
            url=os.getenv("ES_URL", "http://127.0.0.1:9200").rstrip("/"),
            index=os.getenv("ES_INDEX", "lab1-excerpts"),
            authorization=os.getenv("ES_AUTHORIZATION", ""),
            timeout=float(os.getenv("ES_TIMEOUT_SECONDS", "10")),
            host=os.getenv("MCP_HOST", "127.0.0.1"),
            port=int(os.getenv("MCP_PORT", "8000")),
            transport=os.getenv("MCP_TRANSPORT", "streamable-http"),
        )
        parsed = urlsplit(value.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            raise ValueError("ES_URL must be HTTP(S), without embedded credentials")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,100}", value.index):
            raise ValueError("ES_INDEX must be one explicit index name")
        if not 0 < value.timeout <= 60 or not 1 <= value.port <= 65535:
            raise ValueError("Invalid timeout or port")
        if value.transport not in {"stdio", "streamable-http"}:
            raise ValueError("Unsupported MCP transport")
        return value

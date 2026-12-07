"""Application ports; concrete implementations live in adapters."""

from .filesystem import FileSystemPort
from .web_fetch import WebFetchPort

__all__ = ["FileSystemPort", "WebFetchPort"]

"""Explicit context manager for serialized filesystem access and safe errors."""

from contextlib import AbstractContextManager
from types import TracebackType
from typing import Literal

from file_organizer.core.filesystem_error import FilesystemError


class FilesystemOperation(AbstractContextManager[None]):
    def __init__(self, lock: AbstractContextManager[object]) -> None:
        self._lock = lock

    def __enter__(self) -> None:
        self._lock.__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        try:
            match exc:
                case None | FilesystemError():
                    return False
                case FileNotFoundError():
                    code, message = "not_found", "File or directory does not exist."
                case FileExistsError():
                    code, message = "conflict", "Destination already exists; choose another name."
                case NotADirectoryError():
                    code, message = "not_directory", "An expected directory is a file."
                case IsADirectoryError():
                    code, message = "not_file", "Expected a regular file, received a directory."
                case UnicodeDecodeError():
                    code, message = "invalid_utf8", "File is not valid UTF-8 text."
                case PermissionError():
                    code, message = "permission_denied", "Filesystem access was denied."
                case OSError() | RuntimeError() | ValueError():
                    code = "filesystem_error"
                    message = f"Filesystem operation failed ({type(exc).__name__})."
                case _:
                    return False
            raise FilesystemError(code, message) from None
        finally:
            self._lock.__exit__(exc_type, exc, traceback)

"""Confined filesystem backend: I/O, path safety, locking and mutation protection."""

import os
from contextlib import AbstractContextManager
from pathlib import Path
from threading import RLock
from typing import Any

from file_organizer.adapter.tool.filesystem_backend.filesystem_operation import FilesystemOperation
from file_organizer.core.filesystem_error import FilesystemError


class FilesystemBackend:
    def __init__(self, root: Path, max_file_bytes: int = 20_480) -> None:
        if type(max_file_bytes) is not int or max_file_bytes <= 0:
            raise ValueError("File size limit must be a positive integer.")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise ValueError("Workspace must be a directory.")
        self.max_file_bytes = max_file_bytes
        self._lock = RLock()

    def locked_io(self) -> AbstractContextManager[None]:
        """Serialize I/O and translate OS failures without exposing host paths."""
        return FilesystemOperation(self._lock)

    def normalize_path(self, path: str) -> str:
        with self.locked_io():
            return self._relative(self._resolve(path))

    def ensure_directory(self, path: str) -> None:
        """Create a confined directory for application setup."""
        with self.locked_io():
            self._resolve(path).mkdir(parents=True, exist_ok=True)

    def read_text(self, path: str) -> str:
        with self.locked_io():
            return self._read(self._resolve(path))

    def is_file(self, path: str) -> bool:
        with self.locked_io():
            target = self._resolve(path)
            if not target.exists():
                raise FileNotFoundError
            return target.is_file()

    def _resolve(self, path: str) -> Path:
        if not isinstance(path, str) or not path or "\x00" in path:
            raise FilesystemError(
                "invalid_path", "Path must be a non-empty string without NUL characters."
            )
        candidate = Path(path)
        # Drive-relative paths and NTFS alternate data streams are ambiguous.
        if (candidate.drive and not candidate.is_absolute()) or any(
            ":" in part for part in candidate.parts[1 if candidate.anchor else 0 :]
        ):
            raise FilesystemError(
                "invalid_path", "Drive-relative paths and alternate data streams are not allowed."
            )
        resolved = (self.root / candidate).resolve()
        if not resolved.is_relative_to(self.root):
            raise FilesystemError("outside_workspace", "Path resolves outside the workspace.")
        return resolved

    def _relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() or "."

    def _read(self, path: Path) -> str:
        if not path.is_file():
            if not path.exists():
                raise FileNotFoundError
            raise IsADirectoryError
        if path.stat().st_size > self.max_file_bytes:
            raise FilesystemError(
                "file_too_large", f"File exceeds the {self.max_file_bytes}-byte limit."
            )
        with path.open("rb") as stream:
            content = stream.read(self.max_file_bytes + 1)
        if len(content) > self.max_file_bytes:
            raise FilesystemError(
                "file_too_large", f"File exceeds the {self.max_file_bytes}-byte limit."
            )
        return content.decode("utf-8")

    @staticmethod
    def _move_without_overwrite(source: Path, destination: Path) -> None:
        if os.name == "nt":
            # Windows rename is atomic within a volume and refuses existing targets.
            os.rename(source, destination)
            return
        # POSIX rename replaces targets. Link/unlink preserves the same inode and
        # bytes while exclusive link creation provides the required no-clobber move.
        os.link(source, destination, follow_symlinks=False)
        try:
            source.unlink()
        except OSError:
            destination.unlink()
            raise

    def list_entries(self, path: str) -> list[dict[str, Any]]:
        with self.locked_io():
            directory = self._resolve(path)
            if not directory.is_dir():
                if not directory.exists():
                    raise FileNotFoundError
                raise NotADirectoryError
            children = directory.iterdir()
            entries: list[dict[str, Any]] = []
            for child in children:
                # Never stat a symlink/junction target simply to list its name.
                if child.is_symlink() or child.is_junction():
                    entries.append({"name": child.name, "type": "symlink", "size": None})
                    continue
                safe_child = self._resolve(str(child))
                is_file = safe_child.is_file()
                entries.append(
                    {
                        "name": child.name,
                        "type": "file"
                        if is_file
                        else "directory"
                        if safe_child.is_dir()
                        else "other",
                        "size": safe_child.stat().st_size if is_file else None,
                    }
                )
            return entries

    def write_text(self, path: str, content: str, mode: str) -> int:
        with self.locked_io():
            if mode not in {"overwrite", "append"}:
                raise FilesystemError("invalid_argument", "mode must be overwrite or append.")
            if not isinstance(content, str):
                raise FilesystemError("invalid_argument", "content must be a string.")
            target = self._resolve(path)
            parts = target.relative_to(self.root).parts
            if not parts or parts[0].casefold() == "input":
                raise FilesystemError(
                    "protected_document",
                    "write cannot modify input documents or the workspace root.",
                )
            if parts[0].casefold() == "data" and target.exists():
                raise FilesystemError(
                    "protected_document",
                    "Existing data documents are immutable; use move to organize them.",
                )
            encoded = content.encode("utf-8")
            existing_size = target.stat().st_size if mode == "append" and target.exists() else 0
            if existing_size + len(encoded) > self.max_file_bytes:
                raise FilesystemError(
                    "file_too_large", f"Result exceeds the {self.max_file_bytes}-byte limit."
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target = self._resolve(str(target))
            # Use exclusive creation in data so an externally-created file is not clobbered.
            open_mode = (
                "xb" if parts[0].casefold() == "data" else "ab" if mode == "append" else "wb"
            )
            with target.open(open_mode) as stream:
                stream.write(encoded)
            return len(encoded)

    def move(self, source: str, destination: str) -> tuple[str, str]:
        with self.locked_io():
            origin = self._resolve(source)
            raw_source = self.root / source
            if raw_source.is_symlink() or raw_source.is_junction():
                raise FilesystemError(
                    "invalid_path", "Moving a symbolic link itself is not supported."
                )
            target = self._resolve(destination)
            source_parts = origin.relative_to(self.root).parts
            destination_parts = target.relative_to(self.root).parts
            if (
                len(source_parts) < 2
                or source_parts[0].casefold() not in {"input", "data"}
                or len(destination_parts) < 2
                or destination_parts[0].casefold() != "data"
            ):
                raise FilesystemError(
                    "invalid_move", "Move is allowed only from input/data into data."
                )
            if not origin.is_file():
                if not origin.exists():
                    raise FileNotFoundError
                raise IsADirectoryError
            if target.exists() or (self.root / destination).is_symlink():
                raise FileExistsError
            target.parent.mkdir(parents=True, exist_ok=True)
            origin = self._resolve(str(origin))
            target = self._resolve(str(target))
            self._move_without_overwrite(origin, target)
            return self._relative(origin), self._relative(target)

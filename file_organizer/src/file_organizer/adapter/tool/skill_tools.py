"""Expose bundled skill metadata and load one complete procedure on demand."""

import json
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any

from langchain_core.tools import BaseTool, tool

from file_organizer.core.excerpt_limits import MAX_EXCERPT_CHARS
from file_organizer.core.skill_metadata import SkillMetadata
from file_organizer.core.tool_result import ToolResult


class SkillTools:
    """Keep trusted application instructions separate from workspace documents.

    Only the two packaged skills are readable. Startup reads their single-line
    name/description frontmatter; the Markdown procedures are loaded by a tool call.
    """

    SKILL_NAMES = ("organize-files", "index-excerpts")
    MAX_SKILL_CHARS = 12_000

    def __init__(self) -> None:
        self.catalog = tuple(self._read_metadata(name) for name in self.SKILL_NAMES)
        loader = tool(self.load_skill, parse_docstring=True)
        loader.handle_validation_error = json.dumps(
            ToolResult.failure(
                "invalid_arguments", "Expected name: organize-files or index-excerpts."
            ).to_dict()
        )
        self.tools: list[BaseTool] = [loader]

    def load_skill(self, name: str) -> dict[str, Any]:
        """Load the full instructions for one skill listed in the system prompt.

        Args:
            name: Exact skill name: organize-files or index-excerpts.
        """
        if name not in self.SKILL_NAMES:
            return ToolResult.failure("unknown_skill", "Unknown skill name.").to_dict()
        try:
            content = self._skill_file(name).read_text(encoding="utf-8")
            content = content.replace("{{MAX_EXCERPT_CHARS}}", str(MAX_EXCERPT_CHARS))
        except (OSError, UnicodeError):
            return ToolResult.failure(
                "skill_unavailable", f"Cannot read the packaged skill {name}."
            ).to_dict()
        if len(content) > self.MAX_SKILL_CHARS:
            return ToolResult.failure(
                "skill_too_large", "Skill exceeds the tool output limit; it was not truncated."
            ).to_dict()
        return ToolResult.success(name=name, content=content).to_dict()

    def _skill_file(self, name: str) -> Traversable:
        if name not in self.SKILL_NAMES:
            raise ValueError("Unknown skill name")
        return files("file_organizer").joinpath("skills", name, "SKILL.md")

    def _read_metadata(self, name: str) -> SkillMetadata:
        # Bundled frontmatter has exactly two unquoted, single-line string fields.
        metadata: dict[str, str] = {}
        with self._skill_file(name).open("r", encoding="utf-8") as source:
            if source.readline().strip() != "---":
                raise ValueError(f"Skill {name} has no frontmatter")
            for _ in range(8):
                line = source.readline()
                if line.strip() == "---":
                    break
                key, separator, value = line.partition(":")
                if not separator or key not in {"name", "description"} or key in metadata:
                    raise ValueError(f"Skill {name} has invalid frontmatter")
                metadata[key] = value.strip()
            else:
                raise ValueError(f"Skill {name} has unclosed frontmatter")
        if metadata.get("name") != name or not metadata.get("description"):
            raise ValueError(f"Skill {name} must declare its name and description")
        return SkillMetadata(name=name, description=metadata["description"])

"""The small part of a skill exposed before its procedure is requested."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    name: str
    description: str

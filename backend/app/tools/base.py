from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.models.tool import ToolContext, ToolDefinition, ToolResult


class ToolValidationError(ValueError):
    pass


class Tool(ABC):
    definition: ToolDefinition

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def description(self) -> str:
        return self.definition.description

    @property
    def mutates_workspace(self) -> bool:
        return self.definition.mutates_workspace

    @property
    def is_read_only(self) -> bool:
        return self.definition.is_read_only

    @property
    def is_destructive(self) -> bool:
        return self.definition.is_destructive

    @property
    def is_concurrency_safe(self) -> bool:
        return self.definition.is_concurrency_safe

    def validate_input(self, tool_input: dict[str, Any]) -> None:
        from app.tools.schema_validation import validate_json_schema

        validate_json_schema(tool_input, self.definition.input_schema)

    def execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        self.validate_input(tool_input)
        return self._execute(tool_input, context)

    @abstractmethod
    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        raise NotImplementedError


def resolve_workspace_path(workspace_root: str, value: str | None = None) -> Path:
    root = Path(workspace_root).expanduser().resolve()
    relative = value or "."
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise ToolValidationError("path is outside the workspace")
    return candidate


def json_schema(
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
    additional_properties: bool = False,
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": additional_properties,
    }

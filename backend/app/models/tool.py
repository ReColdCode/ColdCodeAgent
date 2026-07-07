from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ToolSource = Literal["builtin", "mcp", "runtime", "web"]
ToolPermission = Literal["read", "workspace_write", "shell", "task", "network", "danger"]
RequiredPermission = Literal["read-only", "workspace-write", "danger-full-access", "passthrough"]


class ToolParameterSchema(BaseModel):
    type: str = "object"
    properties: dict[str, Any] = Field(default_factory=dict)
    required: list[str] = Field(default_factory=list)
    additionalProperties: bool = False


class ToolDefinition(BaseModel):
    name: str
    description: str
    input_schema: ToolParameterSchema = Field(default_factory=ToolParameterSchema)
    source: ToolSource = "builtin"
    permission: ToolPermission = "read"
    required_permission: RequiredPermission = "read-only"
    mutates_workspace: bool = False
    is_read_only: bool = True
    is_destructive: bool = False
    is_concurrency_safe: bool = True
    is_mcp: bool = False
    should_defer: bool = False
    max_result_size_chars: int | None = 100_000
    search_hint: str | None = None
    path_parameters: list[str] = Field(default_factory=list)
    risk_hints: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)


class ToolContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    workspace_root: str
    run_id: str | None = None
    session_id: str | None = None
    tool_use_id: str | None = None
    db_session: Any | None = Field(default=None, exclude=True)


class ToolResult(BaseModel):
    success: bool
    content: str
    display_content: str | None = None
    raw_content: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None

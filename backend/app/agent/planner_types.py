from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.agent.state import PlannerActionKind


def new_tool_call_id() -> str:
    return f"toolu-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    input: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, name: str, tool_input: dict[str, Any] | None = None) -> ToolCallRequest:
        return cls(id=new_tool_call_id(), name=name, input=tool_input or {})


@dataclass(frozen=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    tool_input: dict[str, Any]
    success: bool
    content: str


@dataclass(frozen=True)
class PlannerStep:
    kind: PlannerActionKind
    content: str
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    plan: list[str] = field(default_factory=list)

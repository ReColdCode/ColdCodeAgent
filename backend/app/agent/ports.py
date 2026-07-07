from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.agent.adapters import AgentContext, PolicyResult, ToolResult, ToolResultBudgetReport
from app.agent.messages import AgentMessage
from app.models.tool import ToolContext


class ContextPort(Protocol):
    def build(self, messages: list[AgentMessage]) -> AgentContext:
        raise NotImplementedError

    def build_for_run(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None = None,
        prompt: str = "",
    ) -> AgentContext:
        raise NotImplementedError


class PolicyPort(Protocol):
    def evaluate(self, tool_name: str, tool_input: dict[str, Any]) -> PolicyResult:
        raise NotImplementedError


class ToolPort(Protocol):
    @property
    def workspace_root(self) -> Path:
        raise NotImplementedError

    def list_tools(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def execute(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        context: ToolContext,
    ) -> ToolResult:
        raise NotImplementedError

    def apply_message_budget_report(
        self,
        results: list[tuple[str, ToolResult, ToolContext]],
        *,
        max_chars: int = 200_000,
    ) -> ToolResultBudgetReport:
        raise NotImplementedError

    def has_tool(self, tool_name: str) -> bool:
        raise NotImplementedError

    def get(self, tool_name: str) -> Any:
        raise NotImplementedError


class AgentPorts:
    def __init__(
        self,
        *,
        context: ContextPort,
        policy: PolicyPort,
        tools: ToolPort,
    ) -> None:
        self.context = context
        self.policy = policy
        self.tools = tools

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent.state import PolicyDecision
from app.core.compat import StrEnum


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    DANGER = "danger"


class ToolAction(StrEnum):
    FILE_READ = "file_read"
    FILE_WRITE = "file_write"
    SHELL_EXECUTE = "shell_execute"
    NETWORK_ACCESS = "network_access"
    GIT_OPERATION = "git_operation"
    MCP_CALL = "mcp_call"
    AGENT_DELEGATION = "agent_delegation"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ToolMetadata:
    action: ToolAction
    mutates_workspace: bool = False
    description: str | None = None
    permission: str | None = None
    required_permission: str | None = None
    risk_hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class PolicyRule:
    action: ToolAction | None
    decision: PolicyDecision
    reason: str
    path_prefix: str | None = None
    command_prefix: str | None = None
    risk_level: RiskLevel = RiskLevel.MEDIUM


@dataclass(frozen=True)
class PolicyDecisionResult:
    decision: PolicyDecision
    risk_level: RiskLevel
    reason: str
    tool_action: ToolAction
    metadata: dict[str, Any] = field(default_factory=dict)
